"""Maia move selection with Stockfish fallback.

Opponents up to 1900 are the per-rating Maia-1 nets through lc0. Above that they
are Maia-3, one Elo-conditioned model (``core.human.Maia3Policy``).
"""

from __future__ import annotations

import importlib.util
import logging
import math
import os
import random
import re
import shutil
import threading
from pathlib import Path
from typing import Any

import chess
import chess.engine

from server.closing import when_the_program_ends
from server.engine import analyze

logger = logging.getLogger(__name__)


MAIA1_RATINGS: tuple[int, ...] = (1100, 1300, 1500, 1700, 1900)
# Maia-1 has no net above 1900. Maia-3 takes the rating as an input, so each of
# these rungs is the same checkpoint asked at a different Elo.
MAIA3_RATINGS: tuple[int, ...] = (2000, 2100, 2200, 2300, 2400, 2500, 2600)
MAIA_RATINGS: tuple[int, ...] = MAIA1_RATINGS + MAIA3_RATINGS
# Anchored to the repo root so lc0/weights resolve regardless of the CWD the
# server was started from.
_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LOCAL_LC0 = _REPO_ROOT / "data" / "lc0.exe"
DEFAULT_LC0_COMMAND = os.environ.get("CHESS_TRAINER_LC0", "lc0")
DEFAULT_WEIGHTS_DIR = Path(
    os.environ.get(
        "CHESS_TRAINER_MAIA_WEIGHTS_DIR",
        str(_REPO_ROOT / "data" / "maia_weights"),
    )
)
# Maia is a policy network trained to predict the human move, and its rating
# labels hold for ONE node. Any search on top corrects the human mistakes it was
# trained to reproduce, so more nodes is a stronger, less human opponent under
# the same label. Raise this only to experiment.
MAIA_NODES = int(os.environ.get("CHESS_TRAINER_MAIA_NODES", "1"))
# Moves the policy gives less than this share of its favourite are not sampled.
POLICY_FLOOR = 0.05

# Stand-in when Maia is not installed: Stockfish's top moves, sampled with a
# spread that grows as the rating falls. PLACEHOLDER spreads in centipawns; they
# order the levels, they do not claim to match real ratings.
FALLBACK_DEPTH = 8
FALLBACK_MULTIPV = 8
FALLBACK_SPREAD_CP: dict[int, float] = {
    1100: 120.0, 1300: 90.0, 1500: 65.0, 1700: 45.0, 1900: 30.0,
    2000: 26.0, 2100: 22.0, 2200: 19.0, 2300: 16.0, 2400: 13.0, 2500: 11.0, 2600: 9.0,
}


def offered_ratings() -> list[int]:
    """The opponents a player can choose here.

    2000 and up only with Maia-3. Without it a Stockfish stand-in would take the
    place of the 1900 net, which plays more like a person. Up to 1900 there is no
    better choice to offer, so those stay and the page names the stand-in.
    """

    return list(MAIA_RATINGS if _maia3_installed() else MAIA1_RATINGS)


def normalize_maia_rating(value: int) -> int:
    """Snap an arbitrary rating to the nearest supported Maia bucket."""

    return min(offered_ratings(), key=lambda candidate: abs(candidate - value))


def _nearest_maia1_net(value: int) -> int:
    """The lc0 net for paths that only Maia-1 can serve (policy top-k)."""

    return min(MAIA1_RATINGS, key=lambda candidate: abs(candidate - value))


def _weight_path(rating: int) -> Path:
    return DEFAULT_WEIGHTS_DIR / f"maia-{rating}.pb.gz"


def _resolved_weight_path(rating: int) -> Path | None:
    candidates = [
        DEFAULT_WEIGHTS_DIR / f"maia-{rating}.pb.gz",
        DEFAULT_WEIGHTS_DIR / f"maia-{rating}.pb" / "ckpt-40-400000.pb",
        DEFAULT_WEIGHTS_DIR / f"maia-{rating}.pb",
    ]
    for candidate in candidates:
        if candidate.exists():
            return candidate
    return None


def _resolved_lc0_command() -> str:
    env_value = os.environ.get("CHESS_TRAINER_LC0")
    if env_value:
        return env_value
    if DEFAULT_LOCAL_LC0.exists():
        return str(DEFAULT_LOCAL_LC0)
    return DEFAULT_LC0_COMMAND


def _command_exists(command: str) -> bool:
    command_path = Path(command)
    if command_path.exists():
        return True
    return bool(shutil.which(command))


def _maia3_installed() -> bool:
    return all(importlib.util.find_spec(name) is not None for name in ("maia3", "torch"))


def _has_maia_assets(rating: int) -> bool:
    if rating in MAIA3_RATINGS:
        return _maia3_installed()
    return _command_exists(_resolved_lc0_command()) and _resolved_weight_path(rating) is not None


def maia_capabilities() -> dict[str, Any]:
    resolved = _resolved_lc0_command()
    available_ratings = [rating for rating in MAIA_RATINGS if _has_maia_assets(rating)]
    return {
        "lc0_command": resolved,
        "weights_dir": str(DEFAULT_WEIGHTS_DIR),
        "maia_available": bool(available_ratings),
        "available_ratings": available_ratings,
        "fallback_engine": "stockfish",
        "supported_ratings": list(MAIA_RATINGS),
        "offered_ratings": offered_ratings(),
    }


def choose_engine_for_rating(rating: int) -> str:
    """Return the engine that will be used for a playout."""

    return "maia" if _has_maia_assets(normalize_maia_rating(rating)) else "stockfish"


def has_maia_assets(rating: int) -> bool:
    """Public check: the Maia model for the (normalized) rating is installed."""

    return _has_maia_assets(normalize_maia_rating(rating))


def maia_move(fen: str, maia_rating: int) -> str | None:
    """Public Maia move lookup (no Stockfish fallback). ``None`` on failure."""

    return _best_move_maia(fen, normalize_maia_rating(maia_rating))


def _policy_top_moves(engine: chess.engine.SimpleEngine, fen: str, k: int) -> list[str] | None:
    """Top-``k`` Maia policy moves from an already-open lc0 ``engine``.

    Runs a single forward pass (``nodes=1``) at ``MultiPV=k`` — the raw policy
    head, i.e. the human move distribution Maia reproduces. Returns ``None`` for
    terminal positions or engine errors.
    """

    board = chess.Board(fen)
    if board.is_game_over():
        return None
    want = max(1, min(k, board.legal_moves.count()))
    try:
        infos = engine.analyse(board, chess.engine.Limit(nodes=1), multipv=want)
    except (chess.engine.EngineError, OSError, ValueError):
        return None

    rows = infos if isinstance(infos, list) else [infos]
    moves: list[str] = []
    for row in rows:
        pv = row.get("pv")
        if pv:
            uci = pv[0].uci()
            if uci not in moves:
                moves.append(uci)
    return moves or None


class MaiaPolicyEngine:
    """Persistent lc0 process for Maia policy top-k lookups.

    Opens lc0 with the Maia weights **once** and reuses it across many
    positions, instead of the cold-start-per-call behaviour of
    :func:`maia_top_moves` (which reloads the weight file on every call — far
    too slow for scanning whole games in "Your Mistakes"). Use as a context
    manager::

        with MaiaPolicyEngine() as maia:
            topk = maia.top_moves(fen)

    ``top_moves`` mirrors :func:`maia_top_moves`'s contract: up to ``k`` UCI
    moves in policy order, or ``None`` when Maia assets are unavailable or the
    position is terminal — so callers can use it as a drop-in ``maia_topk_fn``.
    """

    def __init__(self, net: int = 1900) -> None:
        self._rating = _nearest_maia1_net(net)
        self._engine: chess.engine.SimpleEngine | None = None

    def __enter__(self) -> "MaiaPolicyEngine":
        if not _has_maia_assets(self._rating):
            return self
        weight_path = _resolved_weight_path(self._rating)
        if weight_path is None:
            return self
        command = [_resolved_lc0_command(), f"--weights={weight_path}"]
        try:
            self._engine = chess.engine.SimpleEngine.popen_uci(command)
        except (chess.engine.EngineError, OSError, ValueError):
            self._engine = None
        return self

    def __exit__(self, *_exc: object) -> bool:
        if self._engine is not None:
            try:
                self._engine.quit()
            except Exception:  # noqa: BLE001 — best-effort teardown
                pass
            self._engine = None
        return False

    @property
    def available(self) -> bool:
        return self._engine is not None

    def top_moves(self, fen: str, k: int = 3) -> list[str] | None:
        if self._engine is None:
            return None
        return _policy_top_moves(self._engine, fen, k)


def maia_top_moves(fen: str, net: int = 1900, k: int = 3) -> list[str] | None:
    """Return up to ``k`` moves Maia(``net``) most favours, in policy order.

    Cold-starts a fresh lc0 process per call (loading the weight file each
    time). This remains the lenient global ``maia_topk_fn`` seam wired in
    :mod:`server.main`; the long-running "Your Mistakes" generation instead
    reuses one :class:`MaiaPolicyEngine` for the whole run.

    This backs the "Your Mistakes" findability gate: a tactic is only a fair
    puzzle if its solution is among the moves a ~1900 human would actually
    consider. Returns ``None`` when Maia assets are unavailable or the position
    is terminal — callers treat ``None`` as "gate not applied" (lenient).
    """

    normalized = _nearest_maia1_net(net)
    if not _has_maia_assets(normalized):
        return None
    board = chess.Board(fen)
    if board.is_game_over():
        return None
    with MaiaPolicyEngine(normalized) as engine:
        return engine.top_moves(fen, k)


def best_move(fen: str, maia_rating: int) -> tuple[str | None, str]:
    """Return ``(uci_move, engine_name)`` for the side to move.

    ``engine_name`` is what actually played. Callers show it, because a
    Stockfish stand-in must not be presented as Maia.
    """

    board = chess.Board(fen)
    if board.is_game_over():
        return None, choose_engine_for_rating(maia_rating)

    normalized = normalize_maia_rating(maia_rating)
    if _has_maia_assets(normalized):
        move = _best_move_maia(fen, normalized)
        if move is not None:
            return move, "maia"
        logger.warning("Maia %s gave no move; using the Stockfish stand-in", normalized)

    top_moves = analyze(fen, depth=FALLBACK_DEPTH, multipv=FALLBACK_MULTIPV).get("top_moves", [])
    if not top_moves:
        return None, "stockfish"
    return _sample_weakened(top_moves, FALLBACK_SPREAD_CP[normalized]), "stockfish"


def _sample_weakened(top_moves: list[dict[str, Any]], spread_cp: float) -> str:
    # Clamped, so a mate score does not make every other move impossible: a
    # 1100 misses mates.
    evals = [max(-1000.0, min(1000.0, float(row["eval"]))) for row in top_moves]
    weights = [math.exp((value - max(evals)) / spread_cp) for value in evals]
    return str(random.choices(top_moves, weights=weights, k=1)[0]["move"])


# Long-lived lc0 processes keyed by Maia rating. Spawning lc0 (and reloading
# the weight file) for every playout/reply move took multiple seconds per ply;
# reusing one process per rating makes moves near-instant after warmup.
_PERSISTENT_LOCK = threading.Lock()
_PERSISTENT_ENGINES: dict[int, chess.engine.SimpleEngine] = {}
_watching_exit = False


def _persistent_engine_locked(rating: int) -> chess.engine.SimpleEngine | None:
    global _watching_exit
    engine = _PERSISTENT_ENGINES.get(rating)
    if engine is not None:
        return engine
    weight_path = _resolved_weight_path(rating)
    if weight_path is None:
        return None
    command = [_resolved_lc0_command(), f"--weights={weight_path}"]
    if not _watching_exit:
        _watching_exit = True
        when_the_program_ends(_close_persistent_engines, "maia-exit")
    try:
        engine = chess.engine.SimpleEngine.popen_uci(command)
    except (chess.engine.EngineError, OSError, ValueError):
        logger.exception("could not start lc0 for Maia %s", rating)
        return None
    if "VerboseMoveStats" in engine.options:
        engine.configure({"VerboseMoveStats": True})
    _PERSISTENT_ENGINES[rating] = engine
    return engine


def _drop_persistent_engine_locked(rating: int) -> None:
    engine = _PERSISTENT_ENGINES.pop(rating, None)
    if engine is not None:
        try:
            engine.quit()
        except Exception:  # noqa: BLE001 — best-effort teardown
            pass


def _close_persistent_engines() -> None:
    with _PERSISTENT_LOCK:
        for rating in list(_PERSISTENT_ENGINES):
            _drop_persistent_engine_locked(rating)


def net_policy(fen: str, rating: int, moves: list[chess.Move]) -> dict[chess.Move, float]:
    """How likely the Maia-1 net of exactly ``rating`` is to play each move; empty
    without that net. It has the shape of :data:`core.findability.PolicyFn`."""

    with _PERSISTENT_LOCK:
        engine = _persistent_engine_locked(rating)
        policy = _policy_from_engine(engine, chess.Board(fen)) if engine else {}
    return {move: policy.get(move.uci(), 0.0) for move in moves} if policy else {}


_MAIA3_LOCK = threading.Lock()
_MAIA3_POLICY: Any = None


def _maia3_policy() -> Any:
    global _MAIA3_POLICY
    with _MAIA3_LOCK:
        if _MAIA3_POLICY is None:
            from core.human import Maia3Policy

            _MAIA3_POLICY = Maia3Policy()
        return _MAIA3_POLICY


def _best_move_maia3(fen: str, maia_rating: int) -> str | None:
    board = chess.Board(fen)
    moves = list(board.legal_moves)
    if not moves:
        return None
    try:
        dist = _maia3_policy()(fen, maia_rating, moves)
    except Exception:  # noqa: BLE001 — caller falls back to the Stockfish stand-in
        logger.exception("Maia-3 %s failed", maia_rating)
        return None
    policy = {move.uci(): p for move, p in dist.items() if p > 0}
    return _sample_policy(policy) if policy else None


def _best_move_maia(fen: str, maia_rating: int) -> str | None:
    if maia_rating in MAIA3_RATINGS:
        return _best_move_maia3(fen, maia_rating)
    board = chess.Board(fen)
    with _PERSISTENT_LOCK:
        for _attempt in range(2):
            engine = _persistent_engine_locked(maia_rating)
            if engine is None:
                return None
            try:
                policy = _policy_from_engine(engine, board)
                if policy:
                    return _sample_policy(policy)
                # No policy output from this lc0 build: play its own choice.
                result = engine.play(board, chess.engine.Limit(nodes=MAIA_NODES))
                return result.move.uci() if result.move is not None else None
            except Exception:  # noqa: BLE001 — engine died mid-request; restart once
                logger.exception("Maia %s failed; restarting lc0", maia_rating)
                _drop_persistent_engine_locked(maia_rating)
    return None


# lc0 with VerboseMoveStats prints one line per move:
#   e2e4  (322 ) N:       0 (+ 0) (P: 47.12%) (WL:  -.-----) ...
_POLICY_LINE = re.compile(r"^([a-h][1-8][a-h][1-8][qrbn]?)\s.*\(P:\s*([0-9.]+)%\)")


def _policy_from_engine(
    engine: chess.engine.SimpleEngine, board: chess.Board
) -> dict[str, float]:
    """Move probabilities from lc0's policy head; empty when it prints none."""

    policy: dict[str, float] = {}
    with engine.analysis(board, chess.engine.Limit(nodes=MAIA_NODES)) as analysis:
        for info in analysis:
            match = _POLICY_LINE.match(str(info.get("string", "")))
            if match is None:
                continue
            try:
                move = board.parse_uci(match.group(1))
            except ValueError:
                continue
            policy[move.uci()] = float(match.group(2))
    return policy


def _sample_policy(policy: dict[str, float]) -> str:
    floor = max(policy.values()) * POLICY_FLOOR
    kept = {uci: p for uci, p in policy.items() if p >= floor}
    if sum(kept.values()) <= 0:
        return max(policy, key=lambda uci: policy[uci])
    return random.choices(list(kept), weights=list(kept.values()), k=1)[0]
