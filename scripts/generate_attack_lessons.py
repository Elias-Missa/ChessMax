"""Build ``core/constants/attack_positions.json``: lessons on attacks, tactics and openings.

    python -m scripts.generate_attack_lessons --puzzles lichess_db_puzzle.csv.zst --scan SCAN --cache FOLDER

The puzzles are Lichess's (https://database.lichess.org/#puzzles, CC0). ``SCAN`` is
what ``scripts/scan_broadcasts.py`` wrote. The texts are in ``attack_lessons.json``.

* ``lessons``: for each attack and theme, the boards its reading shows and those it asks.
  ``core/patterns.py`` decides what a board shows, and Stockfish has to agree that the
  first move is the best one.
* ``openings``: for each opening and colour, which attacks came up more often than in
  other openings, a board for each, and boards from that opening to practise on.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import random
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from functools import cache
from pathlib import Path
from typing import Any, Iterator

import chess
import zstandard

from core import openings, patterns
from scripts.generate_plan_lessons import DEPTH, OUT as PLANS, Searches

CONSTANTS = Path(__file__).resolve().parents[1] / "core" / "constants"
TEXTS = CONSTANTS / "attack_lessons.json"
OUT = CONSTANTS / "attack_positions.json"

#: Puzzles that people liked and that have a settled rating.
LIKED, PLAYED, SURE = 90, 300, 95
RATINGS = (900, 2100)
#: Boards that are asked: not a gift, and not out of reach.
ASKED_RATINGS = (1000, 1750)
SHOWN_RATINGS = (900, 1700)
#: Moves of the player's own.
MOST_MOVES = 3
POOL, OPENING_POOL = 48, 18
#: Kept of each kind while reading, chosen by chance.
KEEP = 400
#: An opening needs this many puzzles for a colour, and an attack this many in it.
OPENING_PUZZLES, ATTACK_PUZZLES = 800, 25
#: "More often than in other openings" starts here.
MORE_OFTEN = 1.25
#: A move costs this much and is still the best one: engine noise at this depth.
NOISE = 0.04
CHUNK = 20_000
#: The move of a sacrifice that fails has to cost this much, in winning chances.
FAILS = 0.25

Row = tuple[str, str, str, int, str, str]


def rows(path: Path) -> Iterator[Row]:
    with path.open("rb") as raw:
        text = io.TextIOWrapper(zstandard.ZstdDecompressor().stream_reader(raw), encoding="utf-8")
        reader = csv.reader(text)
        next(reader)
        for x in reader:
            if int(x[5]) >= LIKED and int(x[6]) >= PLAYED and int(x[4]) <= SURE \
                    and RATINGS[0] <= int(x[3]) <= RATINGS[1]:
                yield x[0], x[1], x[2], int(x[3]), x[7], x[9]


def chunks(path: Path) -> Iterator[list[Row]]:
    some: list[Row] = []
    for row in rows(path):
        some.append(row)
        if len(some) == CHUNK:
            yield some
            some = []
    yield some


@cache
def names() -> dict[str, str]:
    """Openings and first variations by Lichess's tag."""

    out = {}
    for one in openings.all_openings():
        for name in (openings.family(one.name), openings.variation(one.name)):
            # Lichess calls this one the Russian Game on its puzzles.
            out.setdefault(openings.tag(name).replace("Petrovs_Defense", "Russian_Game"), name)
    return out


def look(some: list[Row]) -> tuple[Counter[Any], dict[str, list[dict[str, Any]]]]:
    """What a chunk of puzzles shows. Everything with an opening is counted."""

    counts: Counter[Any] = Counter()
    kept: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for name, fen, moves, rating, themes, tags in some:
        first, *line = moves.split()
        board = chess.Board(fen)
        board.push_uci(first)
        attack = patterns.seen_by_attacker(board.fen(), line, themes.split())
        shown = patterns.patterns(attack)
        known = [names()[t] for t in tags.split() if t in names()]
        side = "white" if board.turn else "black"
        one = {
            "id": name, "fen": board.fen(), "line": line, "rating": rating, "openings": known, "attacks": shown,
            "last": first,
        }
        if known:
            counts["tagged", side] += 1
            counts.update(("attack", side, key) for key in shown)
            for opening in known:
                counts["opening", opening, side] += 1
                counts.update(("both", opening, side, key) for key in shown)
        if len(attack.mine) > MOST_MOVES:
            continue
        told = side == "white" and SHOWN_RATINGS[0] <= rating <= SHOWN_RATINGS[1]
        for kind, some_ in (("theme", patterns.THEMES), ("attack", patterns.ATTACKS), ("step", patterns.STEPS)):
            for key, does in some_.items():
                if (kind != "step" or told) and does(attack):
                    kept[f"{kind}-{key}"].append(one)
                    if told and patterns.for_reading(key, attack):
                        kept[f"read-{key}"].append(one)
        if ASKED_RATINGS[0] <= rating <= ASKED_RATINGS[1] and "endgame" not in themes:
            for opening in known:
                kept[f"opening-{opening}-{side}"].append(one)
                for key in shown:
                    kept[f"both-{opening}-{side}-{key}"].append(one)
    rng = random.Random(some[0][0] if some else "")
    return counts, {k: rng.sample(v, KEEP // 8) if len(v) > KEEP // 8 else v for k, v in kept.items()}


def read(path: Path, cache_: Path, workers: int) -> tuple[Counter[Any], dict[str, list[dict[str, Any]]]]:
    target = cache_ / "puzzles.json"
    if target.exists():
        data = json.loads(target.read_text(encoding="utf-8"))
        return Counter({tuple(k): n for k, n in data["counts"]}), data["kept"]
    counts: Counter[Any] = Counter()
    kept: dict[str, list[dict[str, Any]]] = defaultdict(list)
    with ProcessPoolExecutor(workers) as pool:
        for some, boards in pool.map(look, chunks(path)):
            counts.update(some)
            for key, more in boards.items():
                kept[key].extend(more)
    rng = random.Random(3)
    kept = {k: rng.sample(v, KEEP) if len(v) > KEEP else v for k, v in kept.items()}
    target.write_text(json.dumps({"counts": [[list(k), n] for k, n in counts.items()], "kept": kept}))
    return counts, kept


class Chooser:
    """Takes boards that Stockfish agrees with, none of them twice."""

    def __init__(self, search: Searches) -> None:
        self.search, self.used = search, set[str]()

    def agrees(self, one: dict[str, Any]) -> bool:
        """The first move is the best there is, and no other comes near it."""

        board = chess.Board(one["fen"])
        top = self.search(one["fen"], DEPTH, share=1.5 / board.legal_moves.count())
        best = max(chance for _, chance, _ in top)
        mine = next((chance for move, chance, _ in top if move == one["line"][0]), None)
        return mine is not None and best - mine <= NOISE

    def take(self, some: list[dict[str, Any]], most: int, ratings: tuple[int, int] = ASKED_RATINGS) -> list[dict[str, Any]]:
        fresh = [o for o in some if o["id"] not in self.used and ratings[0] <= o["rating"] <= ratings[1]]
        out: list[dict[str, Any]] = []
        for at in range(0, len(fresh), 16):
            batch = fresh[at:at + 16]
            for one, good in zip(batch, self.search.pool.map(self.agrees, batch)):
                if good and len(out) < most and one["id"] not in self.used:
                    out.append(one)
                    self.used.add(one["id"])
            if len(out) >= most:
                break
        return out


def asked(one: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": one["id"], "fen": " ".join(one["fen"].split()[:4]) + " 0 1", "line": " ".join(one["line"]),
        "rating": one["rating"], "openings": one["openings"],
    }


def spread(some: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Boards of many openings before a second one of the same."""

    by: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for one in some:
        by[openings.family(one["openings"][0]) if one["openings"] else ""].append(one)
    out = []
    while any(by.values()):
        for family in list(by):
            # As many without an opening as there are families would drown the rest.
            if by[family]:
                out.append(by[family].pop())
    return out


def simple(some: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The clearest first: short, and easy to solve."""

    return sorted(some, key=lambda o: (abs(len(o["line"]) - 3), o["rating"], o["id"]))


_FAILS = {
    # Where the piece comes from, where it takes, and where the king stands.
    "greek_gift": ((chess.BISHOP,), (chess.H7,), (chess.G8,)),
    "f7": ((chess.BISHOP, chess.KNIGHT), (chess.F7,), (chess.E8, chess.G8)),
    "shelter": ((chess.BISHOP, chess.KNIGHT), (chess.H6, chess.G7), (chess.G8,)),
}


def failing(key: str, search: Searches, games: list[dict[str, Any]]) -> dict[str, Any] | None:
    """A board from a real game where the sacrifice was there and would have lost."""

    kinds, squares, kings = _FAILS[key]
    candidates = []
    for game in games:
        board = chess.Board()
        for ply, uci in enumerate(game["moves"].split()[:44]):
            if board.turn and ply >= 12 and board.king(chess.BLACK) in kings and board.queens:
                for square in squares:
                    if board.piece_at(square) != chess.Piece(chess.PAWN, chess.BLACK):
                        continue
                    for origin in board.attackers(chess.WHITE, square):
                        move = chess.Move(origin, square)
                        if board.piece_type_at(origin) in kinds and board.is_legal(move):
                            if patterns.seen_by_attacker(board.fen(), [move.uci()]).gives_up():
                                candidates.append((board.fen(), move, game))
            board.push_uci(uci)
        if len(candidates) > 60:
            break

    def judge(one: tuple[str, chess.Move, dict[str, Any]]) -> dict[str, Any] | None:
        fen, move, game = one
        best = search(fen, DEPTH, share=0)[0][1]
        board = chess.Board(fen)
        board.push(move)
        answer = search(board.fen(), DEPTH, share=0)[0]
        if not 0.4 <= best <= 0.7 or best - (1 - answer[1]) < FAILS or len(answer[2]) < 4:
            return None
        # Black takes the piece, which is what the text says.
        reply = chess.Move.from_uci(answer[2][0])
        if reply.to_square != move.to_square:
            return None
        if key == "greek_gift" and board.piece_type_at(reply.from_square) != chess.KNIGHT:
            return None
        return {
            "fen": fen, "moves": [move.uci(), *answer[2][:5]], "loss": best - (1 - answer[1]),
            **{k: game[k] for k in ("white", "black", "event", "date", "url")},
        }

    found = [one for one in search.pool.map(judge, candidates) if one]
    found.sort(key=lambda o: -o["loss"])
    return {k: v for k, v in found[0].items() if k != "loss"} if found else None


def example_game(games: list[dict[str, Any]], opening: str, key: str, owner: str) -> dict[str, Any] | None:
    """The structure on the board, from the strongest game of this opening that had it."""

    some = [
        g for g in games if g["structure"] == key and g["owner"] == owner
        and opening in (openings.family(g["opening"]), openings.variation(g["opening"]))
    ]
    if not some:
        return None
    game = max(some, key=lambda g: (sum(g["elos"]), g["url"]))
    board = chess.Board()
    moves = game["moves"].split()
    for uci in moves[:game["plies"][min(4, len(game["plies"]) - 1)]]:
        board.push_uci(uci)
    return {"fen": board.fen(), "last": board.peek().uci(), **{k: game[k] for k in ("white", "black", "event", "date", "url")}}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--puzzles", type=Path, required=True)
    parser.add_argument("--scan", type=Path, required=True)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)
    counts, kept = read(args.puzzles, args.cache, args.workers)
    print("read", sum(n for k, n in counts.items() if k[0] == "tagged"), "puzzles with an opening", flush=True)
    search = Searches(args.cache / "attacks.db", args.workers)
    chooser = Chooser(search)
    texts = json.loads(TEXTS.read_text(encoding="utf-8"))
    games = [json.loads(line) for p in sorted(args.scan.glob("*.jsonl")) for line in p.open(encoding="utf-8")]
    lead = json.loads(PLANS.read_text(encoding="utf-8"))["openings"] if PLANS.exists() else {}

    overall = {
        side: {key: counts["attack", side, key] / counts["tagged", side] for key in patterns.ATTACKS}
        for side in ("white", "black")
    }

    def times(opening: str, side: str, key: str) -> float:
        return counts["both", opening, side, key] / counts["opening", opening, side] / overall[side][key]

    big = sorted(
        ((k[1], k[2]) for k, n in counts.items() if k[0] == "opening" and n >= OPENING_PUZZLES),
        key=lambda k: -counts["opening", *k],
    )
    lessons: dict[str, Any] = {}
    for kind in ("attack", "theme"):
        for lesson in texts[kind]:
            key = f"{kind}-{lesson['key']}"
            steps = []
            for step in lesson["steps"]:
                where = f"read-{step['pattern']}"
                found = chooser.take(simple(kept.get(where, [])), 1, SHOWN_RATINGS)
                if not found:
                    raise SystemExit(f"no board shows {where}")
                steps.append(asked(found[0]))
            careful = failing(lesson["key"], search, games[::7]) if "careful" in lesson else None
            pool = spread(sorted(kept[key], key=lambda o: o["id"]))
            questions = chooser.take(pool, POOL)
            more = sorted(
                ((times(o, side, lesson["key"]), o, side) for o, side in big
                 if kind == "attack" and ":" not in o and counts["both", o, side, lesson["key"]] >= ATTACK_PUZZLES),
                reverse=True,
            )
            lessons[key] = {
                "steps": steps, "careful": careful, "questions": [asked(q) for q in questions],
                "often": [[o, side, round(x, 1)] for x, o, side in more[:4] if x >= MORE_OFTEN],
            }
            print(key, len(steps), "steps", len(questions), "questions", bool(careful), lessons[key]["often"], flush=True)

    made: dict[str, Any] = {}
    for opening, side in big:
        ranked = sorted(
            (key for key in patterns.ATTACKS if counts["both", opening, side, key] >= ATTACK_PUZZLES),
            key=lambda key: -times(opening, side, key),
        )
        # Only what is at least as usual here as elsewhere belongs to the opening.
        ranked = [key for key in ranked if times(opening, side, key) >= 1]
        shown = []
        for key in ranked[:3]:
            found = chooser.take(simple(kept.get(f"both-{opening}-{side}-{key}", [])), 1, SHOWN_RATINGS)
            if found:
                shown.append({
                    "attack": key, "times": round(times(opening, side, key), 1),
                    "share": round(counts["both", opening, side, key] / counts["opening", opening, side], 3),
                    **asked(found[0]),
                })
        pool = kept[f"opening-{opening}-{side}"]
        # Boards with an attack on the king first: that is what the lesson is about.
        pool = sorted(pool, key=lambda o: (not o["attacks"], o["id"]))
        questions = chooser.take(pool, OPENING_POOL)
        pawns = []
        for key, owner, share in lead.get(opening, lead.get(openings.family(opening), {"to": []}))["to"][:2]:
            name = opening if opening in lead else openings.family(opening)
            board = example_game(games, name, key, owner)
            if board:
                pawns.append({"structure": key, "owner": owner, "share": share, **board})
        if len(questions) < 12 or not shown or len(shown) + len(pawns) < 2:
            print("left out:", opening, side, len(questions), len(shown))
            continue
        made[f"{opening}|{side}"] = {
            "puzzles": counts["opening", opening, side], "attacks": shown, "structures": pawns,
            "questions": [asked(q) for q in questions],
        }
    search.close()
    print(len(made), "openings and colours")
    OUT.write_text(json.dumps({
        "_comment": "Made by scripts/generate_attack_lessons.py; not edited by hand. Puzzles from the Lichess puzzle "
        "database (CC0), games from the Lichess broadcasts (CC BY-SA 4.0), judged by Stockfish. often and times: how "
        "many times as often an attack came up as in all openings together.",
        "lessons": lessons, "openings": made,
    }, ensure_ascii=False, separators=(",", ":")) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
