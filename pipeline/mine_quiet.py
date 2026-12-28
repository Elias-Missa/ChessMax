"""Mine quiet training positions from Lichess PGN games.

The core sampler is deliberately small and dependency-injected so tests can
verify the one-window / one-position rules without launching Stockfish.

Faster runs: ``--workers 4 --threads 4`` searches four games at once, and the
depth-10 screen (``--screen-depth``) skips the full search for positions that
are plainly not quiet.

Quiet positions are opening-agnostic: opening-flavored practice comes from the
tagged Lichess puzzle pool, not from this pipeline.
"""

from __future__ import annotations

import argparse
import io
import logging
import random
import sqlite3
import sys
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass
from multiprocessing import Pool
from multiprocessing.pool import AsyncResult
from pathlib import Path
from typing import Any, TextIO

import chess
import chess.engine
import chess.pgn

from pipeline.import_puzzles import default_db_path, ensure_positions_schema
from pipeline.io_utils import open_text_source
from server.engine import StockfishAnalyzer, analyze, is_quiet_position, resolve_engine_command

logger = logging.getLogger(__name__)

MIN_PLAYER_RATING = 1500
MAX_PLAYER_RATING = 2200
MIN_GAME_LENGTH_MOVES = 25
# PLACEHOLDER estimate, corrected by play afterwards: a position where the fifth
# choice is as good as the first is easy; one where it costs 1.5 pawns is not.
QUIET_RATING_FLOOR = 1200
QUIET_RATING_CEILING = 1800
QUIET_FULL_GAP_CP = 150.0


def estimate_quiet_rating(evals: Sequence[float]) -> int:
    """Starting rating for a mined position, from how forgiving it is."""

    gap = max(0.0, evals[0] - evals[-1]) if evals else 0.0
    share = min(1.0, gap / QUIET_FULL_GAP_CP)
    return round(QUIET_RATING_FLOOR + share * (QUIET_RATING_CEILING - QUIET_RATING_FLOOR))
MAX_LOPSIDED_EVAL_CP = 400
DEFAULT_BATCH_SIZE = 500
DEFAULT_TARGET_COUNT = 100
MOVE_WINDOWS: tuple[tuple[int, int], ...] = ((12, 15), (18, 22), (25, 30))
# A shallow search screens a position before the full one. PLACEHOLDER margin,
# not measured: depth 10 is noisier than depth 20, so the screen widens every
# quiet band by this much and only drops positions well outside them.
DEFAULT_SCREEN_DEPTH = 10
SCREEN_MARGIN_CP = 50.0

AnalysisFn = Callable[[str], dict[str, list[dict[str, int | str]]]]
QuietPredicate = Callable[[dict[str, list[dict[str, int | str]]]], bool]


@dataclass(frozen=True)
class QuietPosition:
    fen: str
    side_to_move: str
    best_move: str
    best_eval: float
    rating: int = 1500


def game_passes_filters(game: chess.pgn.Game) -> bool:
    """Return whether a PGN game is eligible before Stockfish sampling."""

    white_elo = parse_rating(game.headers.get("WhiteElo"))
    black_elo = parse_rating(game.headers.get("BlackElo"))
    if not rating_in_range(white_elo) or not rating_in_range(black_elo):
        return False

    if count_full_moves(game) < MIN_GAME_LENGTH_MOVES:
        return False

    return True


def looks_quiet(analysis: dict[str, list[dict[str, int | str]]]) -> bool:
    """The quiet test from ``is_quiet_position``, widened by ``SCREEN_MARGIN_CP``."""

    evals = [float(move["eval"]) for move in analysis.get("top_moves", []) if "eval" in move]
    if len(evals) < 5:
        return False
    top = 100.0 + SCREEN_MARGIN_CP
    reasonable = 150.0 + SCREEN_MARGIN_CP
    return all(-top <= e <= top for e in evals[:3]) and sum(
        -reasonable <= e <= reasonable for e in evals
    ) >= 5


def sample_quiet_position(
    game: chess.pgn.Game,
    rng: random.Random | None = None,
    analysis_fn: AnalysisFn | None = None,
    quiet_predicate: QuietPredicate = is_quiet_position,
    screen_fn: AnalysisFn | None = None,
    window: tuple[int, int] | None = None,
) -> QuietPosition | None:
    """Sample at most one quiet position from one window, a random one by default.

    The window is searched in a shuffled order and the first quiet position
    wins: the same uniform pick among the quiet ones, without searching the
    rest. ``screen_fn``, when given, is a cheap search that must pass
    ``looks_quiet`` before ``analysis_fn`` runs.
    """

    rng = rng or random.Random()
    analysis_fn = analysis_fn or stockfish_analysis
    start_move, end_move = window or rng.choice(MOVE_WINDOWS)
    boards = [
        board
        for board in positions_in_move_window(game, range(start_move, end_move + 1))
        if board.legal_moves.count() > 1
    ]
    rng.shuffle(boards)

    for board in boards:
        fen = board.fen()
        if screen_fn is not None and not looks_quiet(screen_fn(fen)):
            continue

        analysis = analysis_fn(fen)
        top_moves = analysis.get("top_moves", [])
        if not top_moves:
            continue

        best_eval = float(top_moves[0]["eval"])
        if abs(best_eval) > MAX_LOPSIDED_EVAL_CP:
            continue

        if quiet_predicate(analysis):
            return QuietPosition(
                fen=fen,
                side_to_move="w" if board.turn == chess.WHITE else "b",
                best_move=str(top_moves[0]["move"]),
                best_eval=best_eval,
                rating=estimate_quiet_rating([float(m["eval"]) for m in top_moves]),
            )

    return None


def mine_quiet_positions(
    pgn_file: TextIO,
    connection: sqlite3.Connection,
    target_count: int = DEFAULT_TARGET_COUNT,
    batch_size: int = DEFAULT_BATCH_SIZE,
    rng: random.Random | None = None,
    analysis_fn: AnalysisFn | None = None,
    quiet_predicate: QuietPredicate = is_quiet_position,
    progress_every: int | None = None,
    screen_fn: AnalysisFn | None = None,
) -> int:
    """Stream PGN games, insert quiet positions, and return inserted count."""

    if target_count < 1:
        raise ValueError("target_count must be at least 1")
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")

    ensure_positions_schema(connection)
    existing_fens = load_existing_quiet_fens(connection)
    initial_count = len(existing_fens)

    inserted = 0
    scanned = 0
    eligible = 0
    skipped_duplicate = 0
    batch: list[QuietPosition] = []

    while initial_count + inserted < target_count:
        game = chess.pgn.read_game(pgn_file)
        if game is None:
            break
        scanned += 1
        if not game_passes_filters(game):
            if progress_every and scanned % progress_every == 0:
                print_progress(scanned, eligible, inserted, skipped_duplicate)
            continue
        eligible += 1

        position = sample_quiet_position(
            game,
            rng=rng,
            analysis_fn=analysis_fn,
            quiet_predicate=quiet_predicate,
            screen_fn=screen_fn,
        )
        if position is None:
            if progress_every and scanned % progress_every == 0:
                print_progress(scanned, eligible, inserted, skipped_duplicate)
            continue

        if position.fen in existing_fens:
            skipped_duplicate += 1
            if progress_every and scanned % progress_every == 0:
                print_progress(scanned, eligible, inserted, skipped_duplicate)
            continue
        existing_fens.add(position.fen)

        batch.append(position)
        if len(batch) >= batch_size:
            inserted += insert_quiet_positions(connection, batch)
            connection.commit()
            batch = []
            if progress_every:
                print_progress(scanned, eligible, inserted, skipped_duplicate)

    if batch and initial_count + inserted < target_count:
        remaining = target_count - initial_count - inserted
        inserted += insert_quiet_positions(connection, batch[:remaining])
        connection.commit()

    connection.commit()
    return inserted


# One Stockfish per worker process, opened with its first game. Not in the pool's
# initializer: a pool replaces a worker whose initializer fails, for ever.
_WORKER: dict[str, Any] = {}

# This many games failing in a row means the engines are broken, not the games.
MAX_FAILURES_IN_A_ROW = 10


def _init_worker(threads: int, hash_mb: int, depth: int, screen_depth: int) -> None:
    _WORKER["settings"] = (threads, hash_mb, depth, screen_depth)


def _open_worker_engine() -> None:
    threads, hash_mb, depth, screen_depth = _WORKER["settings"]
    analyzer = StockfishAnalyzer(threads=threads, hash_mb=hash_mb).__enter__()
    _WORKER["analysis"] = analyzer_at_depth(analyzer, depth)
    _WORKER["screen"] = analyzer_at_depth(analyzer, screen_depth) if screen_depth else None


def _sample_in_worker(pgn_text: str, seed: int) -> QuietPosition | None:
    game = chess.pgn.read_game(io.StringIO(pgn_text))
    if game is None:
        return None
    if "analysis" not in _WORKER:
        _open_worker_engine()
    try:
        return sample_quiet_position(
            game,
            rng=random.Random(seed),
            analysis_fn=_WORKER["analysis"],
            screen_fn=_WORKER["screen"],
        )
    except chess.engine.EngineTerminatedError:
        # A dead engine never answers again, so the next game opens a new one.
        del _WORKER["analysis"]
        raise


def mine_quiet_positions_parallel(
    pgn_file: TextIO,
    connection: sqlite3.Connection,
    *,
    workers: int,
    threads: int = 1,
    hash_mb: int = 128,
    depth: int = 20,
    screen_depth: int = DEFAULT_SCREEN_DEPTH,
    target_count: int = DEFAULT_TARGET_COUNT,
    batch_size: int = DEFAULT_BATCH_SIZE,
    rng: random.Random | None = None,
    progress_every: int | None = None,
) -> int:
    """``mine_quiet_positions`` with each eligible game searched in its own process.

    One reader streams and filters games; ``workers`` processes, each with its
    own Stockfish, sample them. At most two games per worker are in flight, so
    the stream is never read far ahead of the search. The pool is terminated,
    not joined: a worker holding an open engine never exits on its own.

    Raises before reading a game when there is no Stockfish, and after
    ``MAX_FAILURES_IN_A_ROW`` failed games, once what was found is saved.
    """

    if target_count < 1:
        raise ValueError("target_count must be at least 1")
    if batch_size < 1:
        raise ValueError("batch_size must be at least 1")
    if workers < 1:
        raise ValueError("workers must be at least 1")
    resolve_engine_command()

    rng = rng or random.Random()
    ensure_positions_schema(connection)
    existing_fens = load_existing_quiet_fens(connection)
    initial_count = len(existing_fens)

    inserted = 0
    scanned = 0
    eligible = 0
    skipped_duplicate = 0
    batch: list[QuietPosition] = []
    pending: list[AsyncResult[QuietPosition | None]] = []
    exhausted = False
    failures = 0
    broken: Exception | None = None

    with Pool(workers, initializer=_init_worker, initargs=(threads, hash_mb, depth, screen_depth)) as pool:
        while broken is None and initial_count + inserted + len(batch) < target_count:
            while not exhausted and len(pending) < workers * 2:
                game = chess.pgn.read_game(pgn_file)
                if game is None:
                    exhausted = True
                    break
                scanned += 1
                if game_passes_filters(game):
                    eligible += 1
                    pending.append(
                        pool.apply_async(_sample_in_worker, (str(game), rng.getrandbits(64)))
                    )
            if not pending:
                break

            while not any(result.ready() for result in pending):
                pending[0].wait(0.05)
            done = [result for result in pending if result.ready()]
            pending = [result for result in pending if not result.ready()]
            for result in done:
                try:
                    position = result.get()
                except Exception as exc:  # noqa: BLE001 — one bad game must not stop the run
                    logger.exception("quiet sampling failed for one game")
                    failures += 1
                    if failures >= MAX_FAILURES_IN_A_ROW:
                        broken = exc
                    continue
                failures = 0
                if position is None:
                    continue
                if position.fen in existing_fens:
                    skipped_duplicate += 1
                    continue
                existing_fens.add(position.fen)
                batch.append(position)

            if len(batch) >= batch_size:
                remaining = target_count - initial_count - inserted
                inserted += insert_quiet_positions(connection, batch[:remaining])
                connection.commit()
                batch = []
                if progress_every:
                    print_progress(scanned, eligible, inserted, skipped_duplicate)

    if batch and initial_count + inserted < target_count:
        remaining = target_count - initial_count - inserted
        inserted += insert_quiet_positions(connection, batch[:remaining])
    connection.commit()
    if broken is not None:
        raise RuntimeError(
            f"stopped after {failures} failed games in a row, with {inserted} positions saved"
        ) from broken
    return inserted


def load_existing_quiet_fens(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT fen FROM positions WHERE classification = 'quiet'"
        ).fetchall()
    }


def insert_quiet_positions(
    connection: sqlite3.Connection,
    positions: Sequence[QuietPosition],
) -> int:
    connection.executemany(
        """
        INSERT INTO positions (
            fen,
            side_to_move,
            source,
            classification,
            opening_tag,
            best_move,
            best_eval,
            solution_moves,
            themes,
            rating,
            rating_deviation
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        [
            (
                position.fen,
                position.side_to_move,
                "pipeline_quiet",
                "quiet",
                None,
                position.best_move,
                position.best_eval,
                None,
                None,
                position.rating,
                None,
            )
            for position in positions
        ],
    )
    return len(positions)


def positions_in_move_window(
    game: chess.pgn.Game,
    target_moves: range,
) -> Iterator[chess.Board]:
    """Yield board copies after each ply whose just-played full-move is in ``target_moves``.

    Yields both colors-to-move so the mined pool isn't biased toward White.
    """

    targets = set(target_moves)
    board = game.board()
    for move in game.mainline_moves():
        board.push(move)
        # After White's move N: turn=BLACK, fullmove_number=N
        # After Black's move N: turn=WHITE, fullmove_number=N+1
        just_played = (
            board.fullmove_number
            if board.turn == chess.BLACK
            else board.fullmove_number - 1
        )
        if just_played in targets:
            yield board.copy(stack=False)


def stockfish_analysis(fen: str) -> dict[str, list[dict[str, int | str]]]:
    return analyze(fen, depth=20, multipv=5)


def analyzer_at_depth(
    analyzer: StockfishAnalyzer,
    depth: int,
) -> AnalysisFn:
    def analyze_at_depth(fen: str) -> dict[str, list[dict[str, int | str]]]:
        return analyzer.analyze(fen, depth=depth, multipv=5)

    return analyze_at_depth


def count_full_moves(game: chess.pgn.Game) -> int:
    board = game.board()
    completed_full_moves = 0
    for move in game.mainline_moves():
        board.push(move)
        if board.turn == chess.WHITE:
            completed_full_moves = board.fullmove_number - 1
    return completed_full_moves


def parse_rating(value: str | None) -> int | None:
    if value is None:
        return None
    try:
        return int(value)
    except ValueError:
        return None


def rating_in_range(rating: int | None) -> bool:
    return rating is not None and MIN_PLAYER_RATING <= rating <= MAX_PLAYER_RATING


def print_progress(
    scanned: int,
    eligible: int,
    inserted: int,
    skipped_duplicate: int = 0,
) -> None:
    print(
        f"scanned={scanned} eligible={eligible} inserted={inserted} "
        f"dup_skipped={skipped_duplicate}",
        file=sys.stderr,
        flush=True,
    )


def _main() -> None:
    parser = argparse.ArgumentParser(description="Mine quiet positions from PGN games.")
    parser.add_argument("pgn_source", help="Path or HTTPS URL to a PGN or PGN .zst file")
    parser.add_argument(
        "--db",
        type=Path,
        default=default_db_path(),
        help="SQLite database path to create or update",
    )
    parser.add_argument("--target-count", type=int, default=DEFAULT_TARGET_COUNT)
    parser.add_argument("--batch-size", type=int, default=DEFAULT_BATCH_SIZE)
    parser.add_argument("--seed", type=int, help="Optional RNG seed for repeatable runs")
    parser.add_argument("--progress-every", type=int, default=1000)
    parser.add_argument(
        "--depth",
        type=int,
        default=20,
        help="Stockfish analysis depth for candidate quiet positions",
    )
    parser.add_argument(
        "--threads",
        type=int,
        default=1,
        help="Stockfish UCI Threads option",
    )
    parser.add_argument(
        "--hash-mb",
        type=int,
        default=128,
        help="Stockfish UCI Hash option in MB",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=1,
        help="Processes searching games in parallel, each with its own Stockfish",
    )
    parser.add_argument(
        "--screen-depth",
        type=int,
        default=DEFAULT_SCREEN_DEPTH,
        help="Depth of the quick search a position must pass first (0 = no screen)",
    )
    parser.add_argument(
        "--skip-games",
        type=int,
        default=0,
        help="Games to skip at the start of the stream, e.g. ones an earlier run sampled",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    rng = random.Random(args.seed)

    args.db.parent.mkdir(parents=True, exist_ok=True)
    with open_text_source(args.pgn_source) as pgn_file:
        for _ in range(args.skip_games):
            if not chess.pgn.skip_game(pgn_file):
                break
        with sqlite3.connect(args.db, timeout=30) as connection:
            if args.workers > 1:
                inserted = mine_quiet_positions_parallel(
                    pgn_file,
                    connection,
                    workers=args.workers,
                    threads=args.threads,
                    hash_mb=args.hash_mb,
                    depth=args.depth,
                    screen_depth=args.screen_depth,
                    target_count=args.target_count,
                    batch_size=args.batch_size,
                    rng=rng,
                    progress_every=args.progress_every,
                )
            else:
                with StockfishAnalyzer(threads=args.threads, hash_mb=args.hash_mb) as analyzer:
                    inserted = mine_quiet_positions(
                        pgn_file,
                        connection,
                        target_count=args.target_count,
                        batch_size=args.batch_size,
                        rng=rng,
                        analysis_fn=analyzer_at_depth(analyzer, args.depth),
                        progress_every=args.progress_every,
                        screen_fn=(
                            analyzer_at_depth(analyzer, args.screen_depth)
                            if args.screen_depth
                            else None
                        ),
                    )

    print(f"Inserted {inserted} quiet positions into {args.db}")


if __name__ == "__main__":
    _main()
