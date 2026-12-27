"""Build ``core/constants/idea_positions.json``: new positions for each idea.

    python -m scripts.generate_idea_positions --cache some/folder [--fetch-only]

After a remembered mistake the player gets a position they have not seen, with the
same idea (``server/followups.py``). A player with the full puzzle import gets it from
there; this small set is for everyone else. The puzzles are Lichess's, which are in
the public domain (CC0), read from its public puzzle API.

A puzzle is kept when ``idea_of`` names it, so it passes the test a mistake passes,
and when Stockfish agrees that every move asked for is the only good one.

Downloads and Stockfish's verdicts are kept in ``--cache``; running it again only
does what is missing.
"""

from __future__ import annotations

import argparse
import json
import time
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import chess

from core.evaluation import win_prob_cp
from core.grading import GOOD_MAX
from server.engine import StockfishAnalyzer
from server.followups import BUNDLED
from server.ideas import IDEAS, idea_of, lesson_line

API = "https://lichess.org/api/puzzle/batch/{theme}?nb=50&difficulty={difficulty}"
DIFFICULTIES = ("easiest", "easier", "normal", "harder", "hardest")
PAUSE = 2.0
DEPTH = 16
WORKERS = 3
#: Kept for each idea, spread evenly over the ratings found.
PER_IDEA = 40


def _fetch(cache: Path, rounds: int) -> list[dict[str, Any]]:
    themes = sorted({theme for idea in IDEAS.values() for theme in idea.themes})
    out: dict[str, dict[str, Any]] = {}
    for turn in range(rounds):
        for theme in themes:
            for difficulty in DIFFICULTIES:
                path = cache / f"{theme}-{difficulty}-{turn}.json"
                if not path.exists():
                    request = urllib.request.Request(
                        API.format(theme=theme, difficulty=difficulty),
                        headers={"User-Agent": "idea-positions-script"},
                    )
                    with urllib.request.urlopen(request, timeout=30) as response:
                        path.write_bytes(response.read())
                    time.sleep(PAUSE)
                for item in json.loads(path.read_text())["puzzles"]:
                    out[item["puzzle"]["id"]] = item
    return list(out.values())


def _read(item: dict[str, Any]) -> dict[str, Any] | None:
    """The position to solve, the move that led to it, and the line to ask for."""

    puzzle, board = item["puzzle"], chess.Board()
    for san in item["game"]["pgn"].split()[: int(puzzle["initialPly"]) + 1]:
        board.push_san(san)
    fen, last = board.fen(), board.peek().uci()
    idea = idea_of(fen, puzzle["solution"], last_uci=last)
    if idea is None or not set(IDEAS[idea].themes) & set(puzzle["themes"]):
        return None  # Both readings have to agree on a position we choose to show.
    return {
        "id": puzzle["id"], "rating": int(puzzle["rating"]), "fen": fen, "last": last,
        "line": " ".join(lesson_line(fen, puzzle["solution"])), "themes": ",".join(puzzle["themes"]),
        "idea": idea,
    }


def _only_good(entry: dict[str, Any], engine: StockfishAnalyzer) -> bool:
    board, line = chess.Board(entry["fen"]), entry["line"].split()
    for at, uci in enumerate(line):
        if at % 2 == 0:
            top = engine.analyze(board.fen(), depth=DEPTH, multipv=2)["top_moves"]
            if top[0]["move"] != uci:
                return False
            if len(top) > 1:
                best, second = (win_prob_cp(float(m["eval"])) for m in top[:2])
                if best - second <= GOOD_MAX / 100:
                    return False
        board.push_uci(uci)
    return True


def _key(entry: dict[str, Any]) -> str:
    return f"{entry['id']}:{len(entry['line'].split())}"


def _spread(entries: list[dict[str, Any]], n: int) -> list[dict[str, Any]]:
    entries = sorted(entries, key=lambda e: (e["rating"], e["id"]))
    if len(entries) <= n:
        return entries
    return [entries[round(i * (len(entries) - 1) / (n - 1))] for i in range(n)]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--rounds", type=int, default=1, help="how often to ask for each theme")
    parser.add_argument("--fetch-only", action="store_true")
    args = parser.parse_args()
    args.cache.mkdir(parents=True, exist_ok=True)

    items = _fetch(args.cache, args.rounds)
    print(f"{len(items)} puzzles")
    if args.fetch_only:
        return
    by_idea: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for entry in filter(None, map(_read, items)):
        by_idea[entry.pop("idea")].append(entry)
    # A few spare ones, because the engine turns some down.
    chosen = {idea: _spread(by_idea[idea], PER_IDEA * 3 // 2) for idea in IDEAS}
    known_file = args.cache / "verdicts.txt"
    known = dict(line.split() for line in known_file.read_text().splitlines()) if known_file.exists() else {}
    work = [e for entries in chosen.values() for e in entries if _key(e) not in known]
    parts = [work[i::WORKERS] for i in range(WORKERS)]

    def check(part: list[dict[str, Any]]) -> dict[str, str]:
        with StockfishAnalyzer() as engine:
            return {_key(entry): "good" if _only_good(entry, engine) else "bad" for entry in part}

    with ThreadPoolExecutor(WORKERS) as pool:
        for verdicts in pool.map(check, parts):
            known.update(verdicts)
    known_file.write_text("".join(f"{key} {verdict}\n" for key, verdict in known.items()))
    out = {
        idea: _spread([e for e in entries if known[_key(e)] == "good"], PER_IDEA)
        for idea, entries in chosen.items()
    }
    for idea, entries in out.items():
        ratings = [e["rating"] for e in entries] or [0]
        print(f"{idea:20} {len(entries):3} of {len(by_idea[idea]):4}  {min(ratings)}-{max(ratings)}")
    lines = [f'  {json.dumps(idea)}: [\n' + ",\n".join(f"    {json.dumps(e)}" for e in entries) + "\n  ]"
             for idea, entries in out.items()]
    note = "Lichess puzzles (CC0). Made by scripts/generate_idea_positions.py; do not edit."
    BUNDLED.write_text(
        "{\n" + f'  "_comment": {json.dumps(note)},\n' + ",\n".join(lines) + "\n}\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
