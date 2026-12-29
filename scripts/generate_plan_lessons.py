"""Build ``core/constants/plan_positions.json``: the boards of the pawn structure lessons.

    python -m scripts.scan_broadcasts --games FOLDER --out SCAN
    python -m scripts.generate_plan_lessons --scan SCAN --cache FOLDER

For each side of each structure, from tournament games of players rated 2200 or more:

* ``examples``: one stretch of a real game for every plan in ``structures.json``.
  Stockfish agrees with every move the side makes in it.
* ``questions``: boards where such a player played a move of a plan, it was right, and
  at most ``MOST_RIGHT`` of the moves were. Every move is judged, so the page needs
  no engine.
* ``careful``: a board where a move of the plan is a mistake, and what punishes it.
* ``play``: a level board to play on from.

``openings`` says how often each named opening led to each structure in those games.
Searches are kept in ``--cache``, so the script can be stopped and run again.
"""

from __future__ import annotations

import argparse
import json
import random
import sqlite3
import threading
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Iterator

import chess

from core import structures
from core.evaluation import win_prob_cp
from core.grading import GOOD_MAX
from server.engine import DEFAULT_ENGINE_COMMAND, StockfishAnalyzer

CONSTANTS = Path(__file__).resolve().parents[1] / "core" / "constants"
OUT = CONSTANTS / "plan_positions.json"
QUESTIONS = 18
MOST_RIGHT = 0.25
DEPTH, GLANCE = 13, 8
#: Nobody is winning yet, in winning chances for the side to move.
LEVEL = (0.25, 0.85)
PLAY_FROM = (0.42, 0.66)
#: A move of a plan that costs this much teaches when not to play it.
A_MISTAKE = (12.0, 60.0)
FIRST = 18
#: Plies shown of a plan in a real game.
STRETCH = 9
#: And at least so many after the first.
SHOWN = 4
#: An opening is listed from this many games, and a structure in it from this share.
OPENING_GAMES, OPENING_SHARE = 80, 0.04

Side = tuple[str, str]


class Searches:
    """Stockfish answers by position, kept on disk."""

    def __init__(self, path: Path, workers: int) -> None:
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS s (key TEXT PRIMARY KEY, answer TEXT)")
        self._lock, self._own = threading.Lock(), threading.local()
        self._open: list[StockfishAnalyzer] = []
        self.pool = ThreadPoolExecutor(workers)

    def __call__(self, fen: str, depth: int, share: float = 1.0) -> list[tuple[str, float, list[str]]]:
        """``(move, winning chance 0-1 for the side to move, line)``, best first; a ``share`` of the moves."""

        legal = chess.Board(fen).legal_moves.count()
        lines = min(legal, int(share * legal) + 1)
        key = f"{depth}{'a' if lines == legal else 'b' if lines == 1 else lines} {fen}"
        with self._lock:
            row = self._db.execute("SELECT answer FROM s WHERE key = ?", (key,)).fetchone()
        if row:
            return json.loads(row[0])
        if not hasattr(self._own, "engine"):
            self._own.engine = StockfishAnalyzer(DEFAULT_ENGINE_COMMAND).__enter__()
            self._open.append(self._own.engine)
        top = self._own.engine.analyze(fen, depth=depth, multipv=lines)["top_moves"]
        answer = [(m["move"], round(win_prob_cp(m["eval"]), 4), m["pv"]) for m in top]
        with self._lock, self._db:
            self._db.execute("INSERT OR REPLACE INTO s VALUES (?, ?)", (key, json.dumps(answer)))
        return answer

    def close(self) -> None:
        self.pool.shutdown()
        for engine in self._open:
            engine.__exit__(None, None, None)
        self._db.close()


def games_of(scan: Path) -> tuple[dict[Side, list[dict[str, Any]]], list[dict[str, Any]]]:
    every = [json.loads(line) for p in sorted(scan.glob("*.jsonl")) for line in p.open(encoding="utf-8")]
    by_side: dict[Side, list[dict[str, Any]]] = defaultdict(list)
    for game in every:
        if game["structure"]:
            for side in structures.SIDES:
                by_side[game["structure"], side].append(game)
    return by_side, every


def plan_moves(game: dict[str, Any], side: str) -> Iterator[tuple[int, chess.Board, chess.Move, int | None]]:
    """``(ply, board before, move, plan)`` for the side's moves while the structure stood."""

    found = structures.Found(game["structure"], game["owner"] == "white")
    me, stood = found.color_of(side), set(game["plies"])  # type: ignore[arg-type]
    board = chess.Board()
    for ply, uci in enumerate(game["moves"].split()):
        move = chess.Move.from_uci(uci)
        if board.turn == me and ply in stood and ply >= FIRST:
            yield ply, board, move, structures.plan_of(found, side, board, move)  # type: ignore[arg-type]
        board.push(move)


def source(game: dict[str, Any]) -> dict[str, Any]:
    return {k: game[k] for k in ("white", "black", "event", "date", "url")} | {"owner": game["owner"]}


# --------------------------------------------------------------------------- #
# Questions                                                                    #
# --------------------------------------------------------------------------- #


def _wanted(game: dict[str, Any], side: str) -> dict[str, Any] | None:
    """One board of the game where a move of a plan was played, chosen by chance."""

    some, last = [], None
    for ply, board, move, plan in plan_moves(game, side):
        last = board.peek() if board.move_stack else None
        taken_back = last is not None and board.is_capture(move) and last.to_square == move.to_square
        if plan is not None and not board.is_check() and not taken_back and board.legal_moves.count() >= 15:
            some.append({"ply": ply, "fen": board.fen(), "played": move.uci(), "plan": plan})
    return {**random.Random(game["url"]).choice(some), "game": game} if some else None


def judged(search: Searches, one: dict[str, Any]) -> dict[str, Any] | None:
    """The question on this board, or ``None`` when it does not make one."""

    legal = chess.Board(one["fen"]).legal_moves.count()
    # A few of the moves first: that is enough to see that too many are right.
    for depth, slack in ((GLANCE, 1.3), (DEPTH, 1.0)):
        answer = search(one["fen"], depth, share=1.0 if depth == DEPTH else MOST_RIGHT * slack)
        best = answer[0][1]
        loss = {move: 100 * (best - chance) for move, chance, _ in answer}
        keeps = [m for m, x in loss.items() if x <= GOOD_MAX]
        if not LEVEL[0] <= best <= LEVEL[1] or len(keeps) > MOST_RIGHT * slack * legal:
            return None
        if depth == DEPTH and one["played"] not in keeps:
            return None
    lines = {move: pv for move, _, pv in answer}
    return {
        **one, "keeps": keeps, "chance": best, "loss": loss, "lines": lines,
    }


def careful(found: structures.Found, side: str, q: dict[str, Any]) -> dict[str, Any] | None:
    """A move of a plan that is a mistake on this board."""

    board = chess.Board(q["fen"])
    for uci, loss in q["loss"].items():
        move = chess.Move.from_uci(uci)
        plan = structures.plan_of(found, side, board, move)  # type: ignore[arg-type]
        if plan is not None and A_MISTAKE[0] <= loss <= A_MISTAKE[1] and len(q["lines"][uci]) >= 2:
            return {
                "fen": q["fen"], "wrong": uci, "line": q["lines"][uci][:4], "loss": round(loss),
                "best": q["played"], "owner": q["game"]["owner"],
            }
    return None


# --------------------------------------------------------------------------- #
# Plans in real games                                                          #
# --------------------------------------------------------------------------- #


def stretches(games: list[dict[str, Any]], side: str, plan: int) -> list[tuple[float, dict[str, Any], int, int]]:
    """Where a plan was carried out, the most of it by the strongest players first."""

    out = []
    for game in games:
        mine = [(ply, p, move.uci()) for ply, _, move, p in plan_moves(game, side)]
        owner_won = {"1-0": "white", "0-1": "black"}.get(game["result"])
        me = game["owner"] if side == "with" else ("black" if game["owner"] == "white" else "white")
        if owner_won not in (None, me):
            continue
        best = None
        for ply, p, _ in mine:
            if p != plan:
                continue
            inside = [(q, u) for q, r, u in mine if ply <= q < ply + STRETCH and r == plan]
            # Different moves: a rook going to and fro is no plan.
            score = len({u[2:] for _, u in inside})
            if best is None or score > best[0]:
                best = (score, ply, inside[-1][0])
        if best:
            strength = sum(game["elos"]) / 2
            out.append((best[0] + (strength - 2400) / 200 + (0.7 if owner_won else 0), game, best[1], best[2]))
    out.sort(key=lambda x: (-x[0], x[1]["url"]))
    return out


def example(search: Searches, games: list[dict[str, Any]], side: str, plan: int) -> dict[str, Any] | None:
    short = None
    for _, game, first, last in stretches(games, side, plan)[:40]:
        moves, board = game["moves"].split(), chess.Board()
        for uci in moves[:first]:
            board.push_uci(uci)
        start, sound = board.fen(), first
        # One move alone shows no plan: the game goes on for a little.
        for ply in range(first, min(max(last, first + SHOWN), len(moves) - 1) + 1):
            if (ply - first) % 2 == 0:
                before = search(board.fen(), DEPTH, share=0)[0]
                board.push_uci(moves[ply])
                if board.is_game_over():
                    break
                after = 1 - search(board.fen(), DEPTH, share=0)[0][1]
                if 100 * (before[1] - after) > GOOD_MAX or before[1] > 0.9:
                    break
                sound = ply + 1
            else:
                board.push_uci(moves[ply])
        if sound > last:
            found = {"plan": plan, "fen": start, "moves": moves[first:sound], **source(game)}
            if sound - first > SHOWN:
                return found
            short = short or found
    return short


# --------------------------------------------------------------------------- #


def side_of(search: Searches, key: str, side: str, games: list[dict[str, Any]]) -> dict[str, Any]:
    rng = random.Random(f"{key}:{side}")
    order = sorted(games, key=lambda g: g["url"])
    rng.shuffle(order)
    candidates = [one for g in order[:900] if (one := _wanted(g, side))]
    seen, fresh = set(), []
    for one in candidates:
        board = " ".join(one["fen"].split()[:2])
        if board not in seen:
            seen.add(board)
            fresh.append(one)
    # The whole lesson is told from the colour that has the structure most often.
    owner = Counter(g["owner"] for g in games).most_common(1)[0][0]
    questions, warnings = [], []
    # A few more than needed: one is the exercise, one is asked in the lesson.
    for at in range(0, len(fresh), 16):
        for q in search.pool.map(lambda one: judged(search, one), fresh[at:at + 16]):
            if q is None:
                continue
            found = structures.Found(key, q["game"]["owner"] == "white")
            if q["game"]["owner"] == owner:
                warnings.append(careful(found, side, q))
            questions.append(q)
        if len(questions) >= QUESTIONS + 2 and any(warnings):
            break
    plans = len(structures.structures()[key][side]["plans"])
    same = [g for g in order if g["owner"] == owner][:3000]
    examples = list(search.pool.map(lambda n: example(search, same, side, n), range(plans)))
    level = [q for q in questions if q["game"]["owner"] == owner and PLAY_FROM[0] <= q["chance"] <= PLAY_FROM[1] and q["ply"] <= 40]
    play = min(level, key=lambda q: abs(q["chance"] - 0.52), default=None)
    mine = [q for q in questions if q is not play and q["game"]["owner"] == owner]
    asked = min(mine, key=lambda q: len(q["keeps"]) / len(q["loss"]), default=None)
    rest = [q for q in questions if q is not play and q is not asked][:QUESTIONS]
    print(f"{key} {side}: {len(games)} games, {len(rest)} questions, plans shown "
          f"{[bool(e) for e in examples]}, careful {sum(map(bool, warnings))}, play {bool(play)}", flush=True)
    return {
        "games": len(games), "owner": owner, "examples": [e for e in examples if e],
        "careful": next((w for w in warnings if w), None),
        "ask": stored(asked) if asked else None,
        "play": {"fen": play["fen"], "owner": play["game"]["owner"]} if play else None,
        "questions": [stored(q) for q in rest],
    }


def stored(q: dict[str, Any]) -> dict[str, Any]:
    wrong = " ".join(
        f"{m}:{max(1, round(x))}:{q['lines'][m][1] if len(q['lines'][m]) > 1 else ''}"
        for m, x in q["loss"].items() if m not in q["keeps"]
    )
    return {
        "fen": " ".join(q["fen"].split()[:4]) + " 0 1", "best": q["played"], "keeps": q["keeps"],
        "wrong": wrong, "plan": q["plan"], "owner": q["game"]["owner"],
    }


def openings_of(every: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]]:
    total: Counter[str] = Counter()
    by_name: dict[str, Counter[tuple[str, str]]] = defaultdict(Counter)
    lead: dict[str, Counter[str]] = defaultdict(Counter)
    for game in every:
        family, _, rest = game["opening"].partition(":")
        names = {family, f"{family}: {rest.split(',')[0].strip()}" if rest else family}
        for name in names:
            total[name] += 1
            if game["structure"]:
                by_name[name][game["structure"], game["owner"]] += 1
        if game["structure"]:
            lead[game["structure"]][family] += 1
    openings = {
        name: {"games": n, "to": [
            [key, owner, round(count / n, 3)] for (key, owner), count in by_name[name].most_common()
            if count / n >= OPENING_SHARE
        ]} for name, n in total.most_common() if n >= OPENING_GAMES
    }
    return openings, {
        key: [[name, round(n / sum(some.values()), 3)] for name, n in some.most_common(4)] for key, some in lead.items()
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scan", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--only", nargs="*", help="structures to make, for a look; nothing is written")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    search = Searches(args.cache / "searches.db", args.workers)
    by_side, every = games_of(args.scan)
    sides = {
        f"{key}:{side}": side_of(search, key, side, by_side[key, side])
        for key in structures.structures() for side in structures.SIDES if not args.only or key in args.only
    }
    search.close()
    if args.only:
        print(json.dumps(sides, ensure_ascii=False)[:6000])
        return
    openings, lead = openings_of(every)
    OUT.write_text(json.dumps({
        "_comment": "Made by scripts/generate_plan_lessons.py; not edited by hand. Positions and games come from "
        "the Lichess broadcast database, CC BY-SA 4.0 (https://database.lichess.org/), judged by Stockfish. "
        "wrong: move:points lost:reply.",
        "games_read": len(every), "sides": sides, "openings": openings, "from": lead,
    }, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
