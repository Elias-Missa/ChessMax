"""Stockfish-backed analysis helpers for Phase 1.

The public functions in this module intentionally match the M1 API from
``chess_trainer_spec.md`` so later pipeline and server code can build on them.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import threading
from collections.abc import Iterator
from concurrent.futures import CancelledError
from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from pathlib import Path
from typing import Any

import chess
import chess.engine

from chess_vol.engine import EngineNotFoundError, _resolve_path as _vol_resolve_path
from core.positions import check_searchable


logger = logging.getLogger(__name__)

DEFAULT_ENGINE_COMMAND = "stockfish"
MATE_SCORE_CP = 100_000
_REPO_ROOT = Path(__file__).resolve().parents[1]


def resolve_engine_command(command: str = DEFAULT_ENGINE_COMMAND) -> str:
    """Resolve the default ``"stockfish"`` command to an actual binary.

    Explicit (non-default) commands are returned untouched. The default goes
    through the same resolution as the vol package — ``$STOCKFISH_PATH`` →
    PATH lookup → known install locations — plus ``data/stockfish*`` as a
    final fallback, so a binary dropped into ``data/`` just works.
    """

    if command != DEFAULT_ENGINE_COMMAND:
        return command
    try:
        return _vol_resolve_path(None)
    except EngineNotFoundError:
        data_dir = _REPO_ROOT / "data"
        for candidate in sorted(data_dir.glob("stockfish*")):
            if candidate.is_file():
                return str(candidate)
        raise

GRADE_THRESHOLDS: tuple[tuple[float, str], ...] = (
    (10, "best"),
    (30, "good"),
    (100, "acceptable"),
    (150, "inaccuracy"),
    (300, "mistake"),
    (float("inf"), "blunder"),
)


def analyze(
    fen: str,
    depth: int = 20,
    multipv: int = 5,
    engine_command: str = DEFAULT_ENGINE_COMMAND,
) -> dict[str, list[dict[str, int | str]]]:
    """Analyze ``fen`` with Stockfish and return top moves from side-to-move POV.

    Evaluations are centipawns normalized to the player whose turn it is in
    ``fen``. Mate scores are converted to large centipawn values so callers can
    still compare candidate moves numerically.

    Calls with the default engine command share one long-lived Stockfish
    process; spawning (and tearing down) a fresh engine per analysis made every
    interactive route feel hung.
    """

    if multipv < 1:
        raise ValueError("multipv must be at least 1")

    if engine_command == DEFAULT_ENGINE_COMMAND:
        return _SHARED_ANALYZER(fen, depth=depth, multipv=multipv)

    with StockfishAnalyzer(engine_command) as analyzer:
        return analyzer.analyze(fen, depth=depth, multipv=multipv)


_BACKGROUND: ContextVar[bool] = ContextVar("engine_background", default=False)


@contextmanager
def background_work() -> Iterator[None]:
    """Mark searches made inside as nobody's in a hurry for.

    The pool always keeps one engine out of their reach, so a player waiting for
    a move never queues behind a warm-up or a sync.
    """

    token = _BACKGROUND.set(True)
    try:
        yield
    finally:
        _BACKGROUND.reset(token)


def pool_size() -> int:
    configured = os.environ.get("CHESS_TRAINER_ENGINES", "")
    if configured.isdigit() and int(configured) > 0:
        return int(configured)
    return max(1, min(3, (os.cpu_count() or 2) // 2))


class SharedStockfishAnalyzer:
    """A few process-lifetime Stockfishes shared across requests.

    Engines start on first use, one search runs per engine (``SimpleEngine`` is
    not thread-safe), and an engine that has died is replaced.
    """

    def __init__(
        self, engine_command: str = DEFAULT_ENGINE_COMMAND, size: int | None = None
    ) -> None:
        self._command = engine_command
        self._size = size or pool_size()
        self._slots = threading.Semaphore(self._size)
        self._background = threading.Semaphore(max(1, self._size - 1))
        self._lock = threading.Lock()
        self._idle: list[StockfishAnalyzer] = []
        self._watching_exit = False

    def __call__(
        self,
        fen: str,
        depth: int = 20,
        multipv: int = 5,
    ) -> dict[str, list[dict[str, int | str]]]:
        gate = self._background if _BACKGROUND.get() else nullcontext()
        with gate, self._slots:
            last_error: Exception | None = None
            # Every idle engine may be dead, and then a new one is needed.
            for _attempt in range(self._size + 1):
                analyzer: StockfishAnalyzer | None = None
                try:
                    analyzer = self._take()
                    result = analyzer.analyze(fen, depth=depth, multipv=multipv)
                # Cancelled is what python-chess says when it died while idle.
                except (chess.engine.EngineError, CancelledError, BrokenPipeError, OSError) as exc:
                    last_error = exc
                    if analyzer is not None:
                        _quit(analyzer)
                    continue
                except BaseException:
                    if analyzer is not None:
                        self._give_back(analyzer)
                    raise
                self._give_back(analyzer)
                return result
            raise RuntimeError(f"Stockfish analysis failed: {last_error}") from last_error

    def _take(self) -> StockfishAnalyzer:
        with self._lock:
            if self._idle:
                return self._idle.pop()
            self._close_when_the_program_ends()
        analyzer = StockfishAnalyzer(self._command)
        analyzer.__enter__()
        return analyzer

    def _give_back(self, analyzer: StockfishAnalyzer) -> None:
        with self._lock:
            self._idle.append(analyzer)

    def _close_when_the_program_ends(self) -> None:
        """``atexit`` is too late: Python joins python-chess's engine thread
        first, and that thread only ends when its engine quits, so the process
        would hang on exit forever."""

        if self._watching_exit:
            return
        self._watching_exit = True

        def watch() -> None:
            threading.main_thread().join()
            self.close()

        threading.Thread(target=watch, name="stockfish-pool-exit", daemon=True).start()

    def close(self) -> None:
        with self._lock:
            idle, self._idle = self._idle, []
        for analyzer in idle:
            _quit(analyzer)


def _quit(analyzer: StockfishAnalyzer) -> None:
    try:
        analyzer.__exit__(None, None, None)
    except Exception:  # noqa: BLE001 — best-effort teardown
        logger.debug("Stockfish did not quit cleanly", exc_info=True)


_SHARED_ANALYZER = SharedStockfishAnalyzer()


class StockfishAnalyzer:
    """Reusable Stockfish process for batch analysis jobs."""

    def __init__(
        self,
        engine_command: str = DEFAULT_ENGINE_COMMAND,
        threads: int = 1,
        hash_mb: int = 128,
    ) -> None:
        self.engine_command = engine_command
        self.threads = threads
        self.hash_mb = hash_mb
        self.engine: chess.engine.SimpleEngine | None = None

    def __enter__(self) -> "StockfishAnalyzer":
        self.engine = chess.engine.SimpleEngine.popen_uci(
            resolve_engine_command(self.engine_command)
        )
        options: dict[str, int] = {}
        if self.threads > 1:
            options["Threads"] = self.threads
        if self.hash_mb:
            options["Hash"] = self.hash_mb
        if options:
            self.engine.configure(options)
        return self

    def __exit__(self, *args: object) -> None:
        if self.engine is not None:
            self.engine.quit()
            self.engine = None

    def analyze(
        self,
        fen: str,
        depth: int = 20,
        multipv: int = 5,
    ) -> dict[str, list[dict[str, int | str]]]:
        if multipv < 1:
            raise ValueError("multipv must be at least 1")
        if self.engine is None:
            raise RuntimeError("StockfishAnalyzer must be used as a context manager")

        board = chess.Board(fen)
        check_searchable(board)
        raw_infos = self.engine.analyse(
            board,
            chess.engine.Limit(depth=depth),
            multipv=multipv,
            # A fresh marker clears the hash, so a position scores the same
            # whatever was searched before it.
            game=object(),
        )
        return analysis_to_top_moves(board, raw_infos)


def analysis_to_top_moves(
    board: chess.Board,
    raw_infos: dict[str, Any] | list[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    infos = raw_infos if isinstance(raw_infos, list) else [raw_infos]
    top_moves: list[dict[str, Any]] = []

    for info in infos:
        pv = info.get("pv")
        score = info.get("score")
        if not pv or score is None:
            continue

        eval_cp = score.pov(board.turn).score(mate_score=MATE_SCORE_CP)
        if eval_cp is None:
            continue

        top_moves.append({
            "move": pv[0].uci(),
            "eval": int(eval_cp),
            "pv": [m.uci() for m in pv[:5]],
        })

    return {"top_moves": top_moves}


def is_quiet_position(analysis: dict[str, list[dict[str, Any]]]) -> bool:
    """Return whether an analysis result passes the spec's quiet criteria."""

    top_moves = analysis.get("top_moves", [])
    evals = [float(move["eval"]) for move in top_moves if "eval" in move]

    if len(evals) < 5:
        return False

    top_three_are_balanced = all(-100 <= eval_cp <= 100 for eval_cp in evals[:3])
    at_least_five_reasonable = sum(-150 <= eval_cp <= 150 for eval_cp in evals) >= 5

    return top_three_are_balanced and at_least_five_reasonable


def grade_from_eval_loss(eval_loss: float) -> str:
    """Map centipawn loss to the spec's grade labels."""

    for threshold, grade in GRADE_THRESHOLDS:
        if eval_loss <= threshold:
            return grade

    raise RuntimeError("unreachable grade threshold")


def grade_move(
    fen: str,
    user_move: str,
    best_eval: float,
    depth: int = 18,
    engine_command: str = DEFAULT_ENGINE_COMMAND,
) -> dict[str, float | str]:
    """Grade a user move by comparing its resulting eval to the best eval.

    ``best_eval`` must be the original position's best-move evaluation from the
    user's POV. After the user move, the board turn belongs to the opponent, so
    the resulting Stockfish eval is flipped back to the user's POV.
    """

    board = chess.Board(fen)
    move = chess.Move.from_uci(user_move)
    if move not in board.legal_moves:
        raise ValueError(f"Illegal move for position: {user_move}")

    board.push(move)
    response = analyze(
        board.fen(),
        depth=depth,
        multipv=1,
        engine_command=engine_command,
    )

    if not response["top_moves"]:
        raise RuntimeError("Engine returned no analysis for resulting position")

    opponent_eval_after = float(response["top_moves"][0]["eval"])
    user_eval_after = -opponent_eval_after
    eval_loss = float(best_eval) - user_eval_after

    return {
        "eval_loss": eval_loss,
        "grade": grade_from_eval_loss(eval_loss),
    }


def _main() -> None:
    parser = argparse.ArgumentParser(description="Analyze a FEN with Stockfish.")
    parser.add_argument("fen", help="FEN to analyze")
    parser.add_argument("--depth", type=int, default=20)
    parser.add_argument("--multipv", type=int, default=5)
    parser.add_argument("--engine", default=DEFAULT_ENGINE_COMMAND)
    args = parser.parse_args()

    result = analyze(
        args.fen,
        depth=args.depth,
        multipv=args.multipv,
        engine_command=args.engine,
    )
    result["is_quiet"] = is_quiet_position(result)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    _main()
