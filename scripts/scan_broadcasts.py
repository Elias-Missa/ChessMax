"""One pass over the Lichess broadcast games, for the lessons about plans.

    python -m scripts.scan_broadcasts --games FOLDER --out FOLDER [--workers 4]

``--games`` holds ``lichess_db_broadcast_*.pgn.zst`` from
https://database.lichess.org/broadcast/ (CC BY-SA 4.0). For every game of two
players rated ``LEAST`` or more it writes one line: players, opening, the pawn
structure that stood longest and its owner, when it stood, and the moves. Months
that are done are skipped.
"""

from __future__ import annotations

import argparse
import json
import re
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path
from typing import Any

import chess

from core import openings, structures
from scripts.generate_lesson_positions import _person, _texts
from server.plans import FIRST_PLY, LAST_PLY

#: Both players. Below it, moves stop being an example.
LEAST = 2200
_HEADER = re.compile(r'^\[(\w+) "(.*)"\]$', re.M)
_NOT_MOVES = re.compile(r"\d+\.+|\$\d+|[?!]+|1-0|0-1|1/2-1/2|\*")


def read(text: str) -> dict[str, Any] | None:
    h = dict(_HEADER.findall(text))
    try:
        elos = int(h.get("WhiteElo", 0)), int(h.get("BlackElo", 0))
    except ValueError:
        return None
    if min(elos) < LEAST or "FEN" in h or h.get("Variant", "Standard") != "Standard":
        return None
    if h.get("Result") not in ("1-0", "0-1", "1/2-1/2") or not _person(h):  # type: ignore[arg-type]
        return None
    body = text[text.rindex("]\n") + 2:] if "]\n" in text else text
    board, moves, stood, opening = chess.Board(), [], [], None
    for san in _NOT_MOVES.sub(" ", body).split():
        try:
            move = board.parse_san(san)
        except ValueError:
            return None
        board.push(move)
        moves.append(move.uci())
        ply = len(moves)
        if ply <= 24:
            opening = openings.opening_at(board) or opening
        if FIRST_PLY <= ply <= LAST_PLY:
            stood.append((ply, structures.find(board)))
    if len(moves) < 30 or opening is None:
        return None
    counts: dict[Any, int] = {}
    for _, found in stood:
        if found:
            counts[found] = counts.get(found, 0) + 1
    main = max(counts, key=lambda f: counts[f], default=None)
    if main and counts[main] < 6:
        main = None
    return {
        "white": h["White"], "black": h["Black"], "elos": elos, "event": h.get("Event", ""),
        "date": h.get("UTCDate") or h.get("Date", ""), "result": h["Result"],
        "url": h.get("GameURL") or h.get("Site", ""), "opening": opening.name, "eco": opening.eco,
        "structure": main.id if main else None, "owner": None if not main else "white" if main.owner else "black",
        "plies": [p for p, f in stood if f == main] if main else [], "moves": " ".join(moves),
    }


def month(job: tuple[str, str]) -> tuple[str, int, int]:
    source, target = Path(job[0]), Path(job[1])
    kept = every = 0
    part = target.with_suffix(".part")
    with part.open("w", encoding="utf-8") as out:
        for text in _texts(source):
            every += 1
            if one := read(text):
                kept += 1
                out.write(json.dumps(one, ensure_ascii=False) + "\n")
    part.rename(target)
    return source.name, every, kept


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--games", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--workers", type=int, default=4)
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    jobs = [
        (str(p), str(args.out / f"{p.name.split('.')[0]}.jsonl")) for p in sorted(args.games.glob("*.pgn.zst"))
    ]
    with ProcessPoolExecutor(args.workers) as pool:
        for name, every, kept in pool.map(month, [j for j in jobs if not Path(j[1]).exists()]):
            print(f"{name}: {kept} of {every} games kept", flush=True)


if __name__ == "__main__":
    main()
