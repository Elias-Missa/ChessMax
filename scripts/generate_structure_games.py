"""Build ``core/constants/structure_games.json``: master games to learn plans from.

    python -m scripts.generate_structure_games --cache some/folder [--fetch-only]

Games come from the Lichess explorer's collection of master games: for each
opening line below and its usual next moves, the strongest players' games that
somebody won. A game is kept under the pawn structure it stayed in longest. From
each, a few decisions of the winner are chosen, and Stockfish grades every legal
move there, so the page can judge any guess without an engine.

Downloads and grades are kept in ``--cache``; running it again only does what is
missing.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import time
import urllib.error
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import chess
import chess.pgn

from core import structures
from core.evaluation import win_prob_cp
from core.grading import GOOD_MAX
from server.engine import StockfishAnalyzer

OUT = Path(__file__).resolve().parents[1] / "core" / "constants" / "structure_games.json"
EXPLORER = "https://explorer.lichess.ovh/masters"
PAUSE = 1.1
#: Games won by each colour, for each line. Draws teach neither side's plan.
GAMES_PER_COLOR = 7
#: The next moves of a line that are looked at too.
NEXT_MOVES = 4

LINES = """
c4 c5 Nf3 Nf6 Nc3 e6 g3 b6 Bg2 Bb7 O-O Be7 d4 cxd4 Qxd4 d6
e4 c5 Nf3 e6 d4 cxd4 Nxd4 a6 c4 Nf6 Nc3 Qc7
e4 c5 Nf3 e6 d4 cxd4 Nxd4 Nc6 Nb5 d6 c4
e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 g6 c4 Bg7
e4 c5 Nf3 d6 Bb5+ Bd7 Bxd7+ Qxd7 c4
e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6 Be3 Bg7 f3
e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 g6 Be2
e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Be3 e5
e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Be2 e5
e4 c5 Nf3 Nc6 d4 cxd4 Nxd4 Nf6 Nc3 e5
e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Be3 e6
e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 e6 Be2
e4 c5 Nf3 d6 d4 cxd4 Nxd4 Nf6 Nc3 a6 Bg5 e6
d4 Nf6 c4 c5 d5 e6 Nc3 exd5 cxd5 d6 e4 g6
d4 Nf6 c4 e6 Nf3 c5 d5 exd5 cxd5 d6
d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 Nf3 O-O Be2 e5 O-O Nc6 d5
d4 Nf6 c4 g6 Nc3 Bg7 e4 d6 f3 O-O Be3 e5 d5
e4 e6 d4 d5 e5 c5
e4 e6 d4 d5 Nc3 Nf6 e5 Nfd7 f4 c5
e4 e6 d4 d5 Nd2 Nf6 e5 Nfd7
e4 c6 d4 d5 e5 Bf5
e4 c6 d4 d5 e5 c5
d4 d5 c4 e6 Nc3 Nf6 cxd5 exd5 Bg5 c6
d4 Nf6 c4 e6 Nf3 d5 Nc3 Be7 cxd5 exd5
e4 c6 d4 d5 exd5 cxd5 Bd3
d4 f5 c4 Nf6 g3 e6 Bg2 d5
d4 d5 e3 Nf6 Bd3 e6 f4
d4 d5 Bf4 Nf6 e3
d4 Nf6 Nf3 d5 Bf4 c5 e3
d4 Nf6 Nf3 e6 Bf4 d5 e3 c5 c3
d4 d5 Nf3 Nf6 e3 e6 Bd3 c5 c3
d4 d5 c4 e6 Nc3 Nf6 Bg5 Be7 e3 O-O
d4 d5 c4 c6 Nf3 Nf6 Nc3 e6 e3 Nbd7
d4 Nf6 c4 e6 g3 d5 Bg2 Be7 Nf3 O-O O-O
e4 c6 d4 d5 Nc3 dxe4 Nxe4 Bf5
e4 c6 d4 d5 Nc3 dxe4 Nxe4 Nd7
e4 e6 d4 d5 Nc3 dxe4 Nxe4 Nd7
d4 Nf6 c4 e6 Nf3 b6 e3 Bb7 Bd3 d5 O-O
d4 Nf6 c4 e6 Nf3 d5 Nc3 Be7 Bg5 h6 Bh4 O-O e3 b6
e4 c6 d4 d5 exd5 cxd5 c4 Nf6 Nc3 e6 Nf3 Bb4 cxd5 Nxd5
d4 d5 c4 dxc4 Nf3 Nf6 e3 e6 Bxc4 c5 O-O a6
d4 Nf6 c4 e6 Nc3 Bb4 e3 O-O Bd3 d5 Nf3 c5 O-O cxd4 exd4
d4 Nf6 c4 g6 Nc3 d5 cxd5 Nxd5 e4 Nxc3 bxc3
e4 e6 d4 d5 Nc3 Bb4 e5 c5 a3 Bxc3+ bxc3 Ne7
e4 e5 Nf3 Nf6 Nxe5 d6 Nf3 Nxe4 d4 d5
e4 e6 d4 d5 exd5 exd5
d4 d5 Bf4 c5 e4
e4 c5 c3 d5 exd5 Qxd5 d4 Nf6
e4 e6 d4 d5 Nd2 c5 exd5 exd5
e4 e5 Nf3 Nc6 Bb5 a6 Ba4 Nf6 O-O Be7 Re1 b5 Bb3 d6 c3 O-O h3
e4 e5 Nf3 Nc6 Bc4 Bc5 c3 Nf6 d3 d6
e4 e5 Nf3 Nc6 Bb5 Nf6 d3 Bc5 c3
e4 c5 Nc3 Nc6 g3 g6 Bg2 Bg7 d3
e4 c5 Nf3 e6 d3 Nc6 g3
e4 e5 Nf3 d6 d4 exd4 Nxd4
e4 e5 Nf3 Nc6 d4 exd4 Nxd4 Bc5
e4 e5 Nf3 Nc6 Bb5 d6 d4
e4 e5 Nf3 Nc6 Bb5 Nf6 O-O Nxe4 d4 Nd6 Bxc6 dxc6 dxe5 Nf5
e4 e6 d4 d5 Nc3 dxe4 Nxe4 Be7
e4 c5 Nf3 e6 c3 d5 e5
e4 c5 c3 Nf6 e5 Nd5 d4 cxd4 Nf3
d4 d5 Bf4 Nf6 e3 e6 Nf3 Bd6 Bg3
d4 d5 Bf4 c5 e3 Nc6 c3 Nf6 Nd2 e6 Ngf3 Bd6 Bg3
d4 d5 Bf4 Nf6 e3 c5 c3 Nc6 Nd2 Qb6 Qb3
d4 d5 Nf3 Nf6 Bf4 e6 e3 c5 c3 Nc6 Nbd2 Bd6 Bg3 O-O Bd3
d4 d5 Nf3 Nf6 e3 e6 Bd3 c5 b3
d4 Nf6 c4 g6 Nc3 d5 cxd5 Nxd5 e4 Nxc3 bxc3 Bg7 Bc4 c5 Ne2
d4 Nf6 c4 g6 Nc3 d5 cxd5 Nxd5 e4 Nxc3 bxc3 Bg7 Nf3 c5 Rb1
d4 Nf6 c4 g6 Nc3 d5 cxd5 Nxd5 e4 Nxc3 bxc3 Bg7 Nf3 c5 Be3
d4 d5 c4 e6 Nc3 Nf6 Nf3 Be7 Bf4 O-O e3
d4 d5 c4 c6 Nf3 Nf6 Nc3 e6 e3 Nbd7 Qc2 Bd6
""".strip().splitlines()

#: Decisions asked in one game, and games kept for each side of a structure.
ASKED = 7
PER_SIDE = 3
#: Moves in a game that belong to a plan of the side that is learned.
SHOWN = 2
DEPTH = 13
#: A side must be a little better at the end of the part shown, or have won.
FIRST_PLY, LAST_PLY = 16, 64


def _get(url: str, accept: str) -> str:
    request = urllib.request.Request(
        url, headers={"User-Agent": "ChessMax structure games", "Accept": accept}
    )
    for attempt in range(6):
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            if exc.code != 429 and exc.code < 500:
                raise
            time.sleep(60 if exc.code == 429 else 5 * (attempt + 1))
        except urllib.error.URLError:
            time.sleep(5 * (attempt + 1))
    raise RuntimeError(f"no answer from {url}")


def fetch(cache: Path) -> None:
    cache.mkdir(parents=True, exist_ok=True)
    for number, line in enumerate(LINES, 1):
        board, played = chess.Board(), []
        for san in line.split():
            played.append(board.push_san(san).uci())
        here = _index(cache, played)
        found = list(here["topGames"])
        for move in here["moves"][:NEXT_MOVES]:
            found += _index(cache, [*played, move["uci"]])["topGames"]
        wins: dict[str, list[str]] = {"white": [], "black": []}
        for game in found:
            if game["winner"] and game["id"] not in wins[game["winner"]]:
                wins[game["winner"]].append(game["id"])
        for name in [n for side in wins.values() for n in side[:GAMES_PER_COLOR]]:
            target = cache / f"{name}.pgn"
            if not target.exists():
                target.write_text(_get(f"{EXPLORER}/pgn/{name}", "*/*"), encoding="utf-8")
                time.sleep(PAUSE)
        print(f"{number}/{len(LINES)} won by {[len(w) for w in wins.values()]}: {line}", flush=True)


def _index(cache: Path, played: list[str]) -> dict[str, Any]:
    kept = cache / f"index-{hashlib.md5(' '.join(played).encode()).hexdigest()}.json"
    if not kept.exists():
        kept.write_text(_get(
            f"{EXPLORER}?play={','.join(played)}&topGames=15&moves={NEXT_MOVES}", "application/json"
        ), encoding="utf-8")
        time.sleep(PAUSE)
    return json.loads(kept.read_text(encoding="utf-8"))


def read_games(cache: Path) -> dict[tuple[str, str], list[dict[str, Any]]]:
    """Every downloaded game that shows a structure, by structure and side."""

    out: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for path in sorted(cache.glob("*.pgn")):
        game = chess.pgn.read_game(io.StringIO(path.read_text(encoding="utf-8")))
        if game is None or game.errors:
            continue
        board, boards, moves = game.board(), [], list(game.mainline_moves())
        for move in moves:
            boards.append(board.copy(stack=False))
            board.push(move)
        window = range(FIRST_PLY, min(LAST_PLY, len(moves)))
        found = structures.main_structure(boards[i] for i in window)
        result = game.headers.get("Result")
        if found is None or result not in ("1-0", "0-1"):
            continue
        # The winner's side: the plan is seen working.
        color = result == "1-0"
        side = found.side_of(color)
        there = [i for i in window if structures.find(boards[i]) == found]
        start = there[0]
        asked = []
        for i in range(start, min(there[-1] + 4, len(moves))):
            b = boards[i]
            if b.turn != color or b.is_check() or b.legal_moves.count() < 12:
                continue
            # Taking back is no decision.
            if i and b.is_capture(moves[i]) and moves[i].to_square == moves[i - 1].to_square:
                continue
            asked.append((i, structures.plan_of(found, side, b, moves[i])))
        if sum(plan is not None for _, plan in asked) < SHOWN:
            continue
        ratings = [int(game.headers.get(k) or 0) if str(game.headers.get(k) or "").isdigit() else 0
                   for k in ("WhiteElo", "BlackElo")]
        out[found.id, side].append({
            "id": path.stem, "found": found, "color": color, "moves": moves, "boards": boards,
            "asked": asked, "headers": dict(game.headers), "plans": len({p for _, p in asked} - {None}),
            "rating": sum(ratings),
        })
    return out


def grade(board: chess.Board, engine: StockfishAnalyzer, cache: Path) -> dict[str, int]:
    """Points of winning chance each legal move gives away."""

    kept = cache / f"grade-{hashlib.md5(f'{DEPTH} {board.fen()}'.encode()).hexdigest()}.json"
    if kept.exists():
        return json.loads(kept.read_text(encoding="utf-8"))
    top = engine.analyze(board.fen(), depth=DEPTH, multipv=board.legal_moves.count())["top_moves"]
    best = max(win_prob_cp(int(m["eval"])) for m in top)
    losses = {str(m["move"]): round((best - win_prob_cp(int(m["eval"]))) * 100) for m in top}
    kept.write_text(json.dumps(losses), encoding="utf-8")
    return losses


def pick(game: dict[str, Any], engine: StockfishAnalyzer, cache: Path) -> dict[str, Any] | None:
    """The decisions to ask, or ``None`` when the game is no good example."""

    # Moves that show the plan first, then the ones between, in playing order.
    wanted = sorted(game["asked"], key=lambda a: (a[1] is None, a[0]))[:ASKED + 4]
    questions = []
    for ply, plan in sorted(wanted):
        losses = grade(game["boards"][ply], engine, cache)
        played = game["moves"][ply].uci()
        if losses.get(played, 100) > GOOD_MAX:
            continue
        if sum(loss <= GOOD_MAX for loss in losses.values()) > 0.7 * len(losses):
            continue  # nearly everything is fine, so there is nothing to judge
        questions.append({"ply": ply, "plan": plan, "losses": losses})
    questions = sorted(sorted(questions, key=lambda q: (q["plan"] is None, q["ply"]))[:ASKED],
                       key=lambda q: q["ply"])
    if len(questions) < 4 or sum(q["plan"] is not None for q in questions) < SHOWN:
        return None
    last = questions[-1]["ply"]
    h = game["headers"]
    return {
        "id": game["id"], "structure": game["found"].id, "owner": "white" if game["found"].owner else "black",
        "side": game["found"].side_of(game["color"]), "color": "white" if game["color"] else "black",
        "white": h.get("White"), "black": h.get("Black"), "event": h.get("Event"),
        "year": int((h.get("Date") or "0")[:4]) if (h.get("Date") or "?")[:4].isdigit() else None,
        "result": h.get("Result"), "moves": " ".join(m.uci() for m in game["moves"][:last + 1]),
        "questions": [
            {"ply": q["ply"], "plan": q["plan"],
             "losses": " ".join(f"{m}:{n}" for m, n in sorted(q["losses"].items(), key=lambda x: x[1]))}
            for q in questions
        ],
    }


def choose(key: tuple[str, str], games: list[dict[str, Any]], cache: Path) -> list[dict[str, Any]]:
    kept: list[dict[str, Any]] = []
    players: set[str] = set()
    with StockfishAnalyzer() as engine:
        for game in sorted(games, key=lambda g: (-g["plans"], -g["rating"], g["id"])):
            winner = game["headers"]["White" if game["color"] else "Black"]
            if winner in players:
                continue
            made = pick(game, engine, cache)
            if made is not None:
                kept.append(made)
                players.add(winner)
                if len(kept) == PER_SIDE:
                    break
    print(f"{key[0]} {key[1]}: kept {len(kept)} of {len(games)}", flush=True)
    return kept


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache", type=Path, required=True)
    parser.add_argument("--fetch-only", action="store_true")
    parser.add_argument("--workers", type=int, default=3)
    args = parser.parse_args()
    fetch(args.cache)
    if args.fetch_only:
        return
    pools = read_games(args.cache)
    with ThreadPoolExecutor(args.workers) as threads:
        made = list(threads.map(lambda k: choose(k, pools[k], args.cache), sorted(pools)))
    games = [g for part in made for g in part]
    OUT.write_text(json.dumps({
        "_comment": "Generated by scripts/generate_structure_games.py from the Lichess masters "
        "database; regenerate, do not edit. `losses` are points of winning chance given away, "
        f"Stockfish at depth {DEPTH}.",
        "games": games,
    }, ensure_ascii=False, separators=(",", ":")).replace('{"id"', '\n{"id"') + "\n", encoding="utf-8")
    print(f"{len(games)} games written to {OUT}")


if __name__ == "__main__":
    main()
