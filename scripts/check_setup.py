"""Say in plain words what works on this computer and what is missing.

    python -m scripts.check_setup

It plays a real move with every engine, counts the puzzles and asks Lichess one
question. It changes nothing.
"""

from __future__ import annotations

import logging
import sqlite3
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path

import chess

from chess_vol.engine import EngineNotFoundError
from core.human import best_available_policy
from pipeline import lichess_explorer
from pipeline.import_puzzles import default_db_path
from server import maia
from server.engine import analyze

ROOT = Path(__file__).resolve().parents[1]
START = chess.STARTING_FEN
# Fewer than this and the same puzzles soon come round again. PLACEHOLDER, not measured.
ENOUGH = 100

OK, NOTE, MISSING = "OK", "OPTIONAL", "MISSING"
Finding = tuple[str, str]


def version() -> Iterator[Finding]:
    def git(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=20)

    try:
        here = git("log", "-1", "--format=%h, %cd", "--date=short").stdout.strip()
        newest = git("ls-remote", "origin", "refs/heads/main").stdout.split("\t")[0]
        has_it = bool(newest) and git("merge-base", "--is-ancestor", newest, "HEAD").returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        here = newest = ""
        has_it = False
    if has_it:
        yield OK, f"ChessMax is up to date ({here})."
    elif newest:
        yield MISSING, f"There is a newer ChessMax than this one ({here}). Run: git pull"
    else:
        yield NOTE, "Could not ask GitHub whether there is a newer ChessMax."
    if all((ROOT / "node_modules" / name).is_dir() for name in ("chessground", "chess.js")):
        yield OK, "The board is installed."
    else:
        yield MISSING, "The board is not installed. Run: npm install"


def database(path: Path) -> Iterator[Finding]:
    if not path.is_file():
        yield MISSING, f"There is no database at {path}. Run: python -m pipeline.seed_demo"
        return
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)
    try:
        count = dict(connection.execute("SELECT classification, COUNT(*) FROM positions GROUP BY 1"))
        for kind, name in (("tactical", "tactical puzzles"), ("quiet", "quiet positions")):
            found = count.get(kind, 0)
            if found >= ENOUGH:
                yield OK, f"{found:,} {name}."
            else:
                yield MISSING, f"Only {found} {name}. Run: python -m pipeline.seed_demo"
        users, games = (connection.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in ("users", "games"))
        yield OK, f"The database has {users} account(s) and {games:,} game(s)."
    except sqlite3.Error as exc:
        yield MISSING, f"The database at {path} is not ready ({exc}). Start ChessMax once, then try again."
    finally:
        connection.close()


def engines() -> Iterator[Finding]:
    try:
        analyze(START, depth=10, multipv=1)
        yield OK, "Stockfish works."
    except EngineNotFoundError:
        yield MISSING, "Stockfish is not installed. On Windows: winget install stockfish"
    except Exception as exc:  # noqa: BLE001 — said to the player
        yield MISSING, f"Stockfish is there but does not work: {exc}"

    plays = [r for r in maia.MAIA1_RATINGS if maia.has_maia_assets(r) and maia.maia_move(START, r)]
    if plays:
        yield OK, f"Maia plays at {', '.join(map(str, plays))}."
    if len(plays) < len(maia.MAIA1_RATINGS):
        rest = ", ".join(str(r) for r in maia.MAIA1_RATINGS if r not in plays)
        yield MISSING, (
            f"Maia does not play at {rest}, so Stockfish stands in. It needs data/lc0.exe (or lc0) "
            "and data/maia_weights/maia-<rating>.pb.gz"
        )
    if maia.MAIA3_RATINGS[0] not in maia.offered_ratings():
        yield NOTE, "Maia-3 is not installed, so opponents stop at 1900."
    elif maia.maia_move(START, 2200):
        yield OK, "Maia-3 plays at 2000 to 2600."
    else:
        yield MISSING, "Maia-3 is installed but does not play. The reason is above."

    policy = best_available_policy()
    moves = list(chess.Board().legal_moves)
    try:
        works = policy is not None and bool(policy(START, 1500, moves))
    except Exception:  # noqa: BLE001 — said to the player
        logging.exception("the human model does not work")
        works = False
    if works:
        yield OK, "Game Review can say how hard a move is to find."
    else:
        yield NOTE if policy is None else MISSING, (
            "Game Review leaves out how hard a move is to find: that needs Maia-3 or Maia-2."
        )


def lichess() -> Iterator[Finding]:
    asked = (("masters", "of master games", {}), ("lichess", "for your rating", {"ratings": [1600]}))
    for name, what, options in asked:
        try:
            lichess_explorer.fetch_position(START, database=name, **options)
            yield OK, f"Opening statistics {what} arrive."
        except lichess_explorer.ExplorerError as exc:
            yield NOTE, f"No opening statistics {what}: {exc}"


def report(sections: tuple[Callable[[], Iterator[Finding]], ...]) -> int:
    """Print every finding and return how many things are missing."""

    missing = 0
    for section in sections:
        for state, text in section():
            print(f"{state:<9} {text}", flush=True)
            missing += state == MISSING
    print("\nEverything that is needed works." if not missing else f"\n{missing} thing(s) to put right.")
    return missing


def main() -> None:
    logging.basicConfig(level=logging.WARNING)
    raise SystemExit(bool(report((version, lambda: database(default_db_path()), engines, lichess))))


if __name__ == "__main__":
    main()
