"""Build ``core/constants/lesson_positions.json`` for the endgame lessons.

    python -m scripts.generate_lesson_positions --tables FOLDER --games FOLDER --cache FOLDER

``--tables`` holds Syzygy files (win/draw/loss and distance) for the endings of the
lessons and everything they can turn into, from
https://tablebase.lichess.ovh/tables/standard/. ``--games`` holds monthly files of
tournament games, ``lichess_db_broadcast_*.pgn.zst`` from
https://database.lichess.org/broadcast/ (licence: CC BY-SA 4.0). Reading them needs
``pip install zstandard``. What was found in each month is kept in ``--cache``.

Three things are made:

* ``questions``: positions that came up in those games where at most two moves in
  five keep the result. Each has every move that keeps it, and the best answer to
  every other move.
* ``games``: the tournament game named in ``lessons.json``, with the decisions to ask.
* ``checked``: every board in ``lessons.json``. The script stops at the first claim
  that is not true.

``seen`` says in how many of the games a lesson's task came up, and in how many of
them the result was thrown away.
"""

from __future__ import annotations

import argparse
import io
import json
import random
import re
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any, Iterator

import chess
import chess.pgn
import chess.syzygy

from core import lessons
from core.lessons import ASKS, MATERIAL, about, asks, board_of, same_board

CONSTANTS = Path(__file__).resolve().parents[1] / "core" / "constants"
OUT = CONSTANTS / "lesson_positions.json"
QUESTIONS = 60
#: A question is one where most moves are wrong.
MOST_RIGHT = 0.4
#: At most this many come from a game where the player got it wrong.
MISSED = QUESTIONS // 2
#: Decisions asked in a tournament game.
GAME_ASKS = 5
#: Engines play in these broadcasts too.
STRONGEST_PERSON = 2900
WORDS = {1: "win", 0: "draw", -1: "loss"}

_tables: Any = None


def open_tables(folder: str) -> None:
    global _tables
    _tables = chess.syzygy.open_tablebase(folder)


def result(board: chess.Board) -> int:
    """1, 0 or -1 for the side to move. A win the fifty-move rule stops is a draw."""

    if board.is_checkmate():
        return -1
    if board.is_stalemate() or board.is_insufficient_material():
        return 0
    return {2: 1, -2: -1}.get(_tables.probe_wdl(board), 0)


def keeping(board: chess.Board) -> tuple[int, list[chess.Move]]:
    """The result, and every move that keeps it."""

    now, kept = result(board), []
    for move in board.legal_moves:
        board.push(move)
        if -result(board) >= now:
            kept.append(move)
        board.pop()
    return now, kept


def quickest(board: chess.Board, moves: list[chess.Move]) -> chess.Move:
    """Of moves with the same result, the one the tables call fastest (or slowest to lose)."""

    def distance(move: chess.Move) -> tuple[int, str]:
        board.push(move)
        try:
            if board.is_checkmate():
                return -1000, move.uci()
            return -_tables.probe_dtz(board) if result(board) > 0 else abs(_tables.probe_dtz(board)), move.uci()
        finally:
            board.pop()

    return min(moves, key=distance)


# --------------------------------------------------------------------------- #
# The tournament games                                                         #
# --------------------------------------------------------------------------- #


def _texts(path: Path) -> Iterator[str]:
    import zstandard

    with path.open("rb") as raw:
        lines = io.TextIOWrapper(zstandard.ZstdDecompressor().stream_reader(raw), encoding="utf-8")
        some: list[str] = []
        moves = False
        for line in lines:
            if line.startswith("[Event ") and moves:
                yield "".join(some)
                some, moves = [], False
            if not line.startswith("["):
                line = re.sub(r"\{[^}]*\}", "", line)
                moves = moves or bool(line.strip())
            some.append(line)
        if moves:
            yield "".join(some)


def _person(headers: chess.pgn.Headers) -> bool:
    ratings = [int(headers[k]) for k in ("WhiteElo", "BlackElo") if headers.get(k, "").isdigit()]
    titles = (headers.get("WhiteTitle"), headers.get("BlackTitle"))
    where = headers.get("Event", "") + headers.get("Site", "") + headers.get("GameURL", "")
    return max(ratings, default=0) <= STRONGEST_PERSON and "BOT" not in titles and not re.search(
        "tcec|ccrl|engine|computer", where, re.I
    )


def _ending(text: str) -> dict[str, Any] | None:
    # Five men are left after 27 captures, a few of which a report may leave out.
    if text.count("x") < 25:
        return None
    game = chess.pgn.read_game(io.StringIO(text))
    if game is None or game.errors or "FEN" in game.headers or not _person(game.headers):
        return None
    if game.headers.get("Variant", "Standard") != "Standard":
        return None
    board, plies, moves = game.board(), [], []
    for move in game.mainline_moves():
        if plies or lessons.ending(board):
            moves.append(move.uci())
            if lessons.ending(board):
                now, kept = keeping(board)
                plies.append({
                    "at": len(moves) - 1, "fen": board.fen(), "result": now, "played": move.uci(),
                    "keeps": [m.uci() for m in kept], "legal": board.legal_moves.count(),
                })
        board.push(move)
    if not plies:
        return None
    h = game.headers
    return {
        "white": h["White"], "black": h["Black"], "white_elo": h.get("WhiteElo"), "black_elo": h.get("BlackElo"),
        "event": h["Event"], "date": h.get("UTCDate") or h.get("Date", ""), "result": h["Result"],
        "url": h.get("GameURL") or h.get("Site", ""), "moves": moves, "plies": plies,
    }


def _month(job: tuple[str, str, str]) -> None:
    source, target, tables = job
    if _tables is None:
        open_tables(tables)
    found = []
    for text in _texts(Path(source)):
        try:
            one = _ending(text)
        except (ValueError, KeyError) as exc:
            print(f"skipped a game in {Path(source).name}: {exc}")
            continue
        if one:
            found.append(one)
    Path(target).write_text("".join(json.dumps(g) + "\n" for g in found), encoding="utf-8")


def endings(games: Path, cache: Path, tables: str, workers: int) -> list[dict[str, Any]]:
    cache.mkdir(parents=True, exist_ok=True)
    jobs = []
    files = sorted(games.glob("*.pgn.zst"))
    for path in files:
        target = cache / f"{path.name.split('.')[0]}.jsonl"
        if not target.exists():
            jobs.append((str(path), str(target), tables))
    if jobs:
        with ProcessPoolExecutor(workers) as pool:
            list(pool.map(_month, jobs))
    return [
        json.loads(line) for path in files
        for line in (cache / f"{path.name.split('.')[0]}.jsonl").read_text(encoding="utf-8").splitlines()
    ]


# --------------------------------------------------------------------------- #
# What is made of them                                                         #
# --------------------------------------------------------------------------- #


def _worth_asking(ply: dict[str, Any]) -> bool:
    if ply["legal"] < 3 or len(ply["keeps"]) > max(1, MOST_RIGHT * ply["legal"]):
        return False
    board = chess.Board(ply["fen"])
    # Taking something or queening is seen at once.
    return not any(
        board.is_capture(m) or m.promotion for m in map(chess.Move.from_uci, ply["keeps"])
    )


def question(ply: dict[str, Any]) -> dict[str, Any]:
    board = chess.Board(ply["fen"])
    kept = [chess.Move.from_uci(m) for m in ply["keeps"]]
    played = chess.Move.from_uci(ply["played"])
    best = played if played in kept else quickest(board, kept)
    replies = {}
    for move in board.legal_moves:
        if move not in kept:
            board.push(move)
            # Stalemate is a mistake with no answer.
            if not board.is_game_over():
                replies[move.uci()] = quickest(board, keeping(board)[1]).uci()
            board.pop()
    return {
        "fen": " ".join(ply["fen"].split()[:4]) + " 0 1", "result": WORDS[ply["result"]],
        "keeps": [m.uci() for m in kept], "best": best.uci(), "replies": replies,
    }


def pools(found: list[dict[str, Any]], used: set[str]) -> tuple[dict[str, Any], dict[str, Any]]:
    rng = random.Random(1)
    seen = {key: {"games": 0, "spoiled": 0} for key in MATERIAL}
    right: dict[str, list[dict[str, Any]]] = defaultdict(list)
    missed: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for game in found:
        mine: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for ply in game["plies"]:
            board = chess.Board(ply["fen"])
            for key in about(board):
                if asks(key, board, WORDS[ply["result"]]):
                    mine[key].append(ply)
        for key, plies in mine.items():
            wrong = [p for p in plies if p["played"] not in p["keeps"]]
            seen[key]["games"] += 1
            seen[key]["spoiled"] += bool(wrong)
            good = [p for p in plies if _worth_asking(p)]
            bad = [p for p in good if p in wrong]
            if good:
                # One from each game, so that no two are nearly the same.
                (missed if bad else right)[key].append(rng.choice(bad or good))
    out = {}
    for key in lessons.lessons():
        boards, chosen = set(used), []
        rng.shuffle(missed[key])
        rng.shuffle(right[key])
        for most, some in ((MISSED, missed[key]), (QUESTIONS, right[key])):
            for ply in some:
                if len(chosen) >= most:
                    break
                name = same_board(ply["fen"])
                if name not in boards:
                    boards.add(name)
                    chosen.append(question(ply))
        rng.shuffle(chosen)
        out[key] = chosen
    return out, seen


def shown_game(key: str, found: list[dict[str, Any]]) -> dict[str, Any]:
    wanted = lessons.lessons()[key]["game"]
    game = next(g for g in found if g["url"].endswith(wanted["url"]))
    strong = ASKS[key][0]
    hard = []
    for ply in game["plies"]:
        board = chess.Board(ply["fen"])
        end = lessons.ending(board)
        assert end is not None
        named = board.san(chess.Move.from_uci(ply["played"])) in wanted.get("ask", [])
        if end.strong_to_move == strong and (named or (not wanted.get("ask") and _worth_asking(ply))):
            hard.append(ply)
        if end.strong_to_move == strong and ply["played"] not in ply["keeps"]:
            raise SystemExit(f"{key}: the game shown has a mistake at {ply['fen']}")
    chosen = hard[:GAME_ASKS]
    first = game["plies"][0]
    end = min(len(game["moves"]), chosen[-1]["at"] + 4)
    return {
        **{k: game[k] for k in ("white", "black", "white_elo", "black_elo", "event", "date", "result", "url")},
        "color": "white" if chess.Board(chosen[0]["fen"]).turn else "black",
        "fen": first["fen"], "moves": game["moves"][:end],
        "asks": [{"at": p["at"], "keeps": p["keeps"]} for p in chosen],
    }


# --------------------------------------------------------------------------- #
# The texts                                                                    #
# --------------------------------------------------------------------------- #


def check_texts() -> tuple[dict[str, Any], set[str]]:
    """Every claim of ``lessons.json``, or ``SystemExit`` at the first that is wrong."""

    checked: dict[str, Any] = {}
    used: set[str] = set()

    def must(true: bool, what: str) -> None:
        if not true:
            raise SystemExit(f"Not true: {what}")

    for key, lesson in lessons.lessons().items():
        for number, step in enumerate(lesson["steps"], 1):
            where = f"{key}, step {number}"
            board = chess.Board(step["fen"])
            must(board.is_valid(), f"{where}: a possible position")
            now, kept = keeping(board)
            must(WORDS[now] == step["result"], f"{where} is a {step['result']} ({WORDS[now]})")
            used.add(same_board(step["fen"]))
            # Two steps can show one board, and only one of them ask.
            checked[board_of(step["fen"])] = {
                **checked.get(board_of(step["fen"]), {}), "result": WORDS[now], **({"keeps": [m.uci() for m in kept]} if "ask" in step else {}),
            }
            if step.get("only"):
                must(len(kept) == 1, f"{where}: only one move ({len(kept)})")
            if "best" in step:
                must(board.parse_san(step["best"]) in kept, f"{where}: {step['best']} is right")
            if "wrong" in step:
                must(board.parse_san(step["wrong"]) not in kept, f"{where}: {step['wrong']} is wrong")
            if "stalemate" in step:
                after = board.copy()
                after.push_san(step["stalemate"])
                must(after.is_stalemate(), f"{where}: {step['stalemate']} is stalemate")
            for san in step.get("moves", "").split():
                move = board.parse_san(san)
                must(move in keeping(board)[1], f"{where}: {san} keeps the result")
                board.push(move)
        drill = chess.Board(lesson["drill"]["fen"])
        want = "draw" if lesson["drill"]["goal"] == "hold" else "win"
        must(WORDS[result(drill)] == want, f"{key}, the exercise is a {want}")
        checked.setdefault(board_of(drill.fen()), {"result": want})
        used.add(same_board(drill.fen()))
    return checked, used


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--tables", required=True)
    parser.add_argument("--games", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    open_tables(args.tables)
    checked, used = check_texts()
    print(f"{len(checked)} boards in the texts are as they say")
    found = endings(args.games, args.cache, args.tables, args.workers)
    shown = {key: shown_game(key, found) for key in lessons.lessons()}
    for game in shown.values():
        board = chess.Board(game["fen"])
        used.add(same_board(board.fen()))
        for uci in game["moves"]:
            board.push_uci(uci)
            used.add(same_board(board.fen()))
    questions, seen = pools(found, used)
    OUT.write_text(json.dumps({
        "_comment": "Made by scripts/generate_lesson_positions.py; not edited by hand. Every result is from the "
        "endgame tables. Games and positions come from the Lichess broadcast database, CC BY-SA 4.0 "
        "(https://database.lichess.org/).",
        "games_read": len(found), "seen": seen, "checked": checked, "games": shown, "questions": questions,
    }, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")
    for key, some in questions.items():
        print(f"{key:12} {len(some):3} questions, {seen[key]}, game with {len(shown[key]['asks'])} decisions")


if __name__ == "__main__":
    main()
