"""Middlegame plans: the pawn structures a player gets, and masters playing them.

``core/structures.py`` knows the structures and their plans. This adds which of
them the player's own games led to, and a master game for each to guess along
with. The games were graded when the file was made
(``scripts/generate_structure_games.py``), so no engine is needed here.
"""

from __future__ import annotations

import io
import json
import logging
import sqlite3
from collections import defaultdict
from functools import cache
from pathlib import Path
from typing import Any

import chess
import chess.pgn

from core import structures
from core.grading import GOOD_MAX, INACCURACY_MAX

logger = logging.getLogger("server.plans")

_GAMES = Path(__file__).resolve().parents[1] / "core" / "constants" / "structure_games.json"

#: The plies in which a game's structure is looked for: out of the opening, and
#: before the pawns are mostly gone. The generator looks at the same stretch.
FIRST_PLY, LAST_PLY = 16, 64
#: Games of the player's looked at, newest first.
OWN_GAMES = 300
#: Raise this when ``structures.json`` changes, and stored games are read again.
VERSION = 1


@cache
def master_games() -> dict[str, dict[str, Any]]:
    if not _GAMES.exists():
        return {}
    data = json.loads(_GAMES.read_text(encoding="utf-8"))
    return {g["id"]: g for g in data["games"]}


@cache
def _by_side() -> dict[tuple[str, str], list[dict[str, Any]]]:
    out: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for game in master_games().values():
        out[game["structure"], game["side"]].append(game)
    return dict(out)


# --------------------------------------------------------------------------- #
# The player's own games                                                       #
# --------------------------------------------------------------------------- #


def _structure_of(pgn: str) -> tuple[structures.Found, int] | None:
    """The structure of a game, and the ply at which it first stood."""

    game = chess.pgn.read_game(io.StringIO(pgn))
    if game is None:
        return None
    board, boards = game.board(), []
    for ply, move in enumerate(game.mainline_moves(), 1):
        board.push(move)
        if ply > LAST_PLY:
            break
        if ply >= FIRST_PLY:
            boards.append((ply, board.copy(stack=False)))
    found = structures.main_structure(b for _, b in boards)
    if found is None:
        return None
    return found, next(ply for ply, b in boards if structures.find(b) == found)


def read_own_games(connection: sqlite3.Connection, user_id: int) -> None:
    """Note the structure of every recent reviewed game that has none noted."""

    rows = connection.execute(
        "SELECT g.game_id, g.pgn FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "LEFT JOIN game_structures s ON s.game_id = g.game_id "
        "WHERE r.user_id = ? AND COALESCE(s.version, 0) != ? ORDER BY g.played_at DESC LIMIT ?",
        (user_id, VERSION, OWN_GAMES),
    ).fetchall()
    noted = []
    for row in rows:
        try:
            found = _structure_of(row["pgn"])
        except ValueError:
            logger.warning("no structure read from %s", row["game_id"], exc_info=True)
            found = None
        what, ply = found or (None, None)
        noted.append((
            row["game_id"], what.id if what else None,
            None if what is None else ("white" if what.owner else "black"), ply, VERSION,
        ))
    with connection:
        connection.executemany(
            "INSERT OR REPLACE INTO game_structures (game_id, structure, owner, ply, version) "
            "VALUES (?, ?, ?, ?, ?)", noted,
        )


def own_structures(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """How often each structure came up, for which side, and how those games ended."""

    read_own_games(connection, user_id)
    rows = connection.execute(
        "SELECT s.*, r.user_color, g.result, g.white_name, g.black_name, g.played_at "
        "FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "JOIN game_structures s ON s.game_id = r.game_id "
        "WHERE r.user_id = ? ORDER BY g.played_at DESC LIMIT ?", (user_id, OWN_GAMES),
    ).fetchall()
    out: dict[tuple[str, str], dict[str, Any]] = {}
    for row in rows:
        if row["structure"] not in structures.structures():
            continue
        side = "with" if row["owner"] == row["user_color"] else "against"
        entry = out.setdefault((row["structure"], side), {
            "games": 0, "won": 0, "drawn": 0, "lost": 0, "colors": defaultdict(int), "examples": [],
        })
        entry["games"] += 1
        entry["colors"][row["user_color"]] += 1
        if row["result"] == "1/2-1/2":
            entry["drawn"] += 1
        elif row["result"] in ("1-0", "0-1"):
            won = (row["result"] == "1-0") == (row["user_color"] == "white")
            entry["won" if won else "lost"] += 1
        if len(entry["examples"]) < 3:
            entry["examples"].append({
                "game_id": row["game_id"], "ply": row["ply"], "played_at": row["played_at"],
                "opponent": row["black_name" if row["user_color"] == "white" else "white_name"],
            })
    return {"looked_at": len(rows), "found": out}


# --------------------------------------------------------------------------- #
# The page                                                                     #
# --------------------------------------------------------------------------- #


def overview(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """Every structure with a master game, the player's own first."""

    own = own_structures(connection, user_id)
    finished = _finished(connection, user_id)
    out = []
    for key, games in _by_side().items():
        mine = own["found"].get(key)
        color = max(mine["colors"], key=mine["colors"].get) if mine else None
        game = next_game(connection, user_id, *key, color=color)
        out.append({
            **_worded(game),
            "fen": _boards(game)[game["questions"][0]["ply"]].fen(), "color": game["color"],
            "pawns": structures.pawns(game["structure"], game["owner"] == "white"),
            "master_games": len(games), "finished": sum(g["id"] in finished for g in games),
            "own": None if mine is None else {k: v for k, v in mine.items() if k != "colors"},
        })
    order = {k: i for i, k in enumerate(structures.structures())}
    out.sort(key=lambda s: (-(s["own"] or {}).get("games", 0), order[s["id"]], s["side"] != "with"))
    return {"structures": out, "looked_at": own["looked_at"]}


def _worded(game: dict[str, Any]) -> dict[str, Any]:
    return structures.describe(game["structure"], game["side"], game["owner"] == "white")


def _finished(connection: sqlite3.Connection, user_id: int) -> dict[str, str]:
    """Master games guessed to the end, and when last."""

    return {
        r["game_id"]: r["at"] for r in connection.execute(
            "SELECT game_id, MAX(answered_at) AS at, COUNT(DISTINCT number) AS n "
            "FROM plan_answers WHERE user_id = ? GROUP BY game_id", (user_id,),
        ) if r["game_id"] in master_games() and r["n"] >= len(master_games()[r["game_id"]]["questions"])
    }


def next_game(
    connection: sqlite3.Connection, user_id: int, structure: str, side: str,
    color: str | None = None,
) -> dict[str, Any]:
    """A game not finished yet, in the player's usual colour if there is one;
    otherwise the one finished longest ago. ``KeyError`` for an unknown structure."""

    finished = _finished(connection, user_id)
    return min(
        _by_side()[structure, side],
        key=lambda g: (g["id"] in finished, finished.get(g["id"], ""), g["color"] != color),
    )


@cache
def _boards_of(game_id: str) -> list[chess.Board]:
    board, out = chess.Board(), []
    for uci in master_games()[game_id]["moves"].split():
        out.append(board.copy(stack=False))
        board.push_uci(uci)
    return [*out, board]


def _boards(game: dict[str, Any]) -> list[chess.Board]:
    return _boards_of(game["id"])


def opened(game: dict[str, Any]) -> dict[str, Any]:
    """A master game, up to the first decision and no further."""

    first = game["questions"][0]["ply"]
    # A few moves of run-up, so the position does not come from nowhere.
    start = max(0, first - 4)
    return {
        "game_id": game["id"], "color": game["color"], "white": game["white"], "black": game["black"],
        "event": game["event"], "year": game["year"], "questions": len(game["questions"]),
        "structure": _worded(game),
        "fen": _boards(game)[start].fen(), "moves": game["moves"].split()[start:first],
    }


def guess(
    connection: sqlite3.Connection, user_id: int, game: dict[str, Any], number: int, move: str
) -> dict[str, Any]:
    """Judge one guess. ``IndexError`` past the end, ``ValueError`` for an illegal move."""

    question = game["questions"][number]
    ply, moves = question["ply"], game["moves"].split()
    board = _boards(game)[ply]
    tried = board.parse_uci(move)
    losses = {m: int(n) for m, n in (pair.split(":") for pair in question["losses"].split())}
    played = moves[ply]
    loss = losses.get(tried.uci())
    same = tried.uci() == played
    verdict = (
        "same" if same else None if loss is None else "good" if loss <= GOOD_MAX
        else "slack" if loss <= INACCURACY_MAX else "bad"
    )
    with connection:
        connection.execute(
            "INSERT INTO plan_answers (user_id, game_id, number, move, loss, good) VALUES (?, ?, ?, ?, ?, ?)",
            (user_id, game["id"], number, tried.uci(), loss, int(verdict in ("same", "good"))),
        )
    found = structures.Found(game["structure"], game["owner"] == "white")
    plans = _worded(game)["plans"]
    tried_plan = structures.plan_of(found, game["side"], board, tried)
    following = game["questions"][number + 1]["ply"] if number + 1 < len(game["questions"]) else None
    return {
        "verdict": verdict, "loss": loss, "tried_san": board.san(tried),
        "played_uci": played, "played_san": board.san(chess.Move.from_uci(played)),
        "plan": question["plan"], "says": None if question["plan"] is None else plans[question["plan"]],
        "same_plan": not same and tried_plan is not None and tried_plan == question["plan"],
        "moves": moves[ply + 1:following] if following is not None else [],
        "result": None if following is not None else _result(connection, user_id, game),
    }


def _result(connection: sqlite3.Connection, user_id: int, game: dict[str, Any]) -> dict[str, Any]:
    """The last pass through the game: how many guesses were good."""

    n = len(game["questions"])
    last = connection.execute(
        "SELECT good, move, number FROM plan_answers WHERE id IN ("
        " SELECT MAX(id) FROM plan_answers WHERE user_id = ? AND game_id = ? GROUP BY number)",
        (user_id, game["id"]),
    ).fetchall()
    moves = game["moves"].split()
    return {
        "asked": n, "good": sum(r["good"] for r in last),
        "same": sum(r["move"] == moves[game["questions"][r["number"]]["ply"]] for r in last),
        "winner": game["white"] if game["result"] == "1-0" else game["black"],
        "fen": _boards(game)[-1].fen(),
    }


__all__ = [
    "guess", "master_games", "next_game", "opened", "overview", "own_structures", "read_own_games",
]
