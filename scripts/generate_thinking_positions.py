"""Build ``twin_positions.json`` and ``thinking_positions.json`` in ``core/constants``.

    python -m scripts.generate_thinking_positions --puzzles lichess_db_puzzle.csv.zst --scan SCAN --cache FOLDER

* Twins (``core/twins.py``): a Lichess puzzle holds the board before the opponent's
  mistake. Another sensible move there, and the same tempting move is wrong.
* Boards for "Show Your Thinking" (``core/thinking.py``), a third of each kind, so
  that nobody can count on there being something to find: ``found`` has a tactic,
  ``allowed`` a tempting move that fails, ``quiet`` neither. Every move and the best
  answers to it are judged here, so the page needs no engine.

Puzzles: https://database.lichess.org/#puzzles, CC0. Quiet boards: Lichess's broadcast
database, CC BY-SA 4.0, from ``scripts/scan_broadcasts.py``.
"""

from __future__ import annotations

import argparse
import json
import random
from collections import Counter
from pathlib import Path
from typing import Any

import chess

from core import thinking
from core.grading import GOOD_MAX
from core.twins import Twin, tempting, twin_of
from scripts.generate_attack_lessons import CONSTANTS, OUT as ATTACKS, Row, rows
from scripts.generate_plan_lessons import DEPTH, LEVEL, Searches

TWINS, BOARDS = CONSTANTS / "twin_positions.json", CONSTANTS / "thinking_positions.json"
#: Pairs, and boards of each kind.
PAIRS, EACH = 360, 130
#: Puzzles read from the file, by chance, and how a rating is grouped.
SAMPLE, BAND = 9_000, 200
#: The opponent's other moves that are looked at.
SENSIBLE = 5
#: Right moves on one board. More, and listing a few would find one by luck.
MOST_RIGHT = 4
REPLY_DEPTH = 12


def sample(path: Path, cache: Path) -> list[Row]:
    target = cache / "sample.json"
    if target.exists():
        return [tuple(r) for r in json.loads(target.read_text())]
    used = {q["id"] for x in json.loads(ATTACKS.read_text(encoding="utf-8"))["lessons"].values() for q in x["questions"]}
    rng, kept = random.Random(11), list[Row]()
    seen = 0
    for row in rows(path):
        if row[0] in used:
            continue
        seen += 1
        if len(kept) < SAMPLE:
            kept.append(row)
        elif (at := rng.randrange(seen)) < SAMPLE:
            kept[at] = row
    rng.shuffle(kept)
    target.write_text(json.dumps(kept))
    return kept


def lines(search: Searches, fen: str, most: int, depth: int = DEPTH) -> list[Any]:
    legal = chess.Board(fen).legal_moves.count()
    return search(fen, depth, share=(most - 0.5) / legal if most < legal else 1.0)


def twin(search: Searches, row: Row) -> Twin | None:
    last, *line = row[2].split()
    board = chess.Board(row[1])
    # Cheap things first: most puzzles do not begin with a capture or a check.
    reached = board.copy(stack=False)
    reached.push_uci(last)
    if reached.is_check() or not tempting(reached, chess.Move.from_uci(line[0]), chess.Move.from_uci(last)):
        return None
    top = lines(search, row[1], SENSIBLE)
    others = [m for m, chance, _ in top if 100 * (top[0][1] - chance) <= GOOD_MAX]
    return twin_of(row[1], last, line, others, lambda fen, most: lines(search, fen, most))


def spread(some: list[Any], most: int, rating: Any) -> list[Any]:
    """As many of every rating as there are."""

    count: Counter[int] = Counter()
    order = []
    for one in some:
        band = rating(one) // BAND
        order.append((count[band], len(order), one))
        count[band] += 1
    return [one for _, _, one in sorted(order, key=lambda x: x[:2])[:most]]


def judge(search: Searches, fen: str) -> dict[str, Any] | None:
    """Every move with what it costs and the answers that hold, or ``None`` when too many are right."""

    board = chess.Board(fen)
    if board.is_check() or board.legal_moves.count() < 12:
        return None
    every = search(fen, DEPTH)
    best = every[0][1]
    loss = {m: 100 * (best - chance) for m, chance, _ in every}
    keeps = [m for m in loss if loss[m] <= GOOD_MAX]
    if len(keeps) > MOST_RIGHT:
        return None
    judged = {}
    for uci in loss:
        after = chess.Board(fen)
        after.push_uci(uci)
        good: list[str] = []
        if not after.is_game_over():
            top = lines(search, after.fen(), thinking.MOST_REPLIES + 1, REPLY_DEPTH)
            good = [m for m, chance, _ in top if 100 * (top[0][1] - chance) <= GOOD_MAX]
            good = good if len(good) <= thinking.MOST_REPLIES else [good[0], "*"]
        judged[uci] = f"{0 if uci in keeps else max(1, round(loss[uci]))}:{','.join(good)}"
    return {"keeps": keeps, "moves": " ".join(f"{m}:{x}" for m, x in judged.items()), "line": every[0][2][:6]}


def quiet_ones(scan: Path, rng: random.Random) -> list[tuple[str, str, str]]:
    """``(fen, last move, move played)``: a level middlegame board from each of many games."""

    out = []
    files = sorted(scan.glob("*.jsonl"))
    games = [json.loads(x) for x in rng.choice(files).open(encoding="utf-8")]
    for game in rng.sample(games, min(len(games), 2500)):
        moves = game["moves"].split()
        if len(moves) < 50:
            continue
        ply, board = rng.randrange(20, min(len(moves) - 1, 60)), chess.Board()
        for uci in moves[:ply]:
            board.push_uci(uci)
        move = chess.Move.from_uci(moves[ply])
        # The answer is neither a capture nor a check, and not a move away from a check.
        if not (board.is_check() or board.is_capture(move) or board.gives_check(move)):
            out.append((board.fen(), moves[ply - 1], moves[ply]))
    return out


def short(fen: str) -> str:
    return " ".join(fen.split()[:4]) + " 0 1"


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--puzzles", type=Path, required=True)
    parser.add_argument("--scan", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    search = Searches(args.cache / "thinking.db", args.workers)
    puzzles = sample(args.puzzles, args.cache)
    print("puzzles", len(puzzles), flush=True)

    found = [(r, t) for r, t in zip(puzzles, search.pool.map(lambda r: twin(search, r), puzzles)) if t]
    print(f"twins {len(found)}", flush=True)
    pairs = spread(found, PAIRS, lambda x: x[0][3])
    TWINS.write_text(json.dumps({
        "_comment": "Made by scripts/generate_thinking_positions.py from Lichess puzzles (CC0), judged by Stockfish; "
        "not edited by hand.",
        "pairs": [{
            "id": r[0], "rating": r[3], "before": short(t.before), "move": t.move, "works": t.works,
            "works_line": " ".join(t.works_line), "fails": t.fails, "fails_line": " ".join(t.fails_line[:7]),
            "replies": " ".join(t.replies), "loss": t.loss,
        } for r, t in pairs],
    }, separators=(",", ":")) + "\n", encoding="utf-8")

    in_pairs = {r[0] for r, _ in pairs}
    rng = random.Random(7)
    boards: list[tuple[str, str, int | None, str, str, str]] = []
    left = spread([x for x in found if x[0][0] not in in_pairs], 3 * EACH, lambda x: x[0][3])
    twinned = {r[0] for r, _ in found}
    plain = spread([r for r in puzzles if r[0] not in twinned][:2500], 3 * EACH, lambda r: r[3])
    for row in plain:
        first, *line = row[2].split()
        board = chess.Board(row[1])
        board.push_uci(first)
        boards.append(("found", row[0], row[3], board.fen(), first, line[0]))
    for row, t in left:
        board = chess.Board(t.before)
        board.push_uci(t.fails)
        boards.append(("allowed", row[0], row[3], board.fen(), t.fails, t.move))
    for n, (fen, last, move) in enumerate(quiet_ones(args.scan, rng)[:1600]):
        boards.append(("quiet", f"b{n}", None, fen, last, move))

    out: list[dict[str, Any]] = []
    for kind in ("found", "allowed", "quiet"):
        some = [b for b in boards if b[0] == kind]
        for at in range(0, len(some), 24):
            for (_, name, rating, fen, last, move), q in zip(some[at:at + 24], search.pool.map(lambda b: glance(search, b), some[at:at + 24])):
                if q is not None and sum(o["kind"] == kind for o in out) < EACH:
                    out.append({"id": name, "kind": kind, "rating": rating, "fen": short(fen), "last": last, **q})
            if sum(o["kind"] == kind for o in out) >= EACH:
                break
        print(kind, sum(o["kind"] == kind for o in out), "from", at + 24, flush=True)
    search.close()
    BOARDS.write_text(json.dumps({
        "_comment": "Made by scripts/generate_thinking_positions.py from Lichess puzzles (CC0) and the Lichess broadcast "
        "database (CC BY-SA 4.0), judged by Stockfish; not edited by hand. moves: move:points lost:answers that hold, "
        "* when more do.",
        "boards": out,
    }, separators=(",", ":")) + "\n", encoding="utf-8")


def glance(search: Searches, one: tuple[str, str, int | None, str, str, str]) -> dict[str, Any] | None:
    """``judge``, after a cheap look that most quiet boards do not pass."""

    kind, _, _, fen, _, move = one
    if kind == "quiet":
        top = lines(search, fen, MOST_RIGHT + 2)
        if not LEVEL[0] <= top[0][1] <= LEVEL[1] or 100 * (top[0][1] - top[-1][1]) <= GOOD_MAX:
            return None
        if move not in [m for m, chance, _ in top if 100 * (top[0][1] - chance) <= GOOD_MAX]:
            return None
        board = chess.Board(fen)
        best = chess.Move.from_uci(top[0][0])
        if board.is_capture(best) or board.gives_check(best):
            return None
    q = judge(search, fen)
    if q is None or (kind == "found") != (move in q["keeps"]) and kind != "quiet":
        return None
    return q


if __name__ == "__main__":
    main()
