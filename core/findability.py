"""Findability: how humanly possible was the engine's best move to find?

Game Review 2.0 spec §3. Findability is **not a number, it is a curve** over
rating. For a position we evaluate a rating-conditioned human model at a grid of
ratings, producing two monotone curves:

    C_star(r) — P(a player rated r plays the engine move m*)
    C_A(r)    — P(a player rated r plays *any* acceptable move) — the headline

The human prior is reweighted by :func:`core.features.visibility` before the
curves are built, and each curve is passed through PAVA isotonic regression so
we never inherit local zigzag from an incoherent model (spec §3.6). The raw
curve is then run through :class:`Calibration`, which reads a **difficulty
rating** ``D`` off it — the strength at which about half of players find an
acceptable move, on the same scale as a Lichess puzzle rating — and replaces
the curve with the Elo expectancy for ``D``. Every scalar the UI shows is a
functional of that:

    r_find                            = D
    findability (0-100, rating-free)  = 100 * mean over the grid of
                                        1 / (1 + 10 ** ((D - r) / 400))
    personal    (needs user_rating)   = that same expectancy at R_user,
                                        odds scaled by the time modifier
    alternate move                    = argmax pi_tilde(m) over A, when m* is
                                        effectively unfindable for the user

The pre-calibration forms (``score_mode`` ``"mean_ca"`` / ``"rfind"``, on the
old ``calc`` reweight) are kept so the Phase 3 harness can still measure them.

This module is **pure** given a ``policy_fn`` — inject a fake in tests, wire
:func:`core.human.best_available_policy` in production.
"""

from __future__ import annotations

import json
import math
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

import chess

from core.acceptable import acceptable_set, tau_for
from core.evaluation import clamp_mate_cp, delta_w, win_prob, win_prob_cp
from core.features import (
    MoveEval,
    VisibilityWeights,
    centered,
    compute_features,
    reweight,
    visibility,
)

# ``policy_fn(fen, rating, moves) -> {move: P(move | position, rating)}`` for the
# requested moves only. See :func:`core.human.uniform_policy` for the contract.
PolicyFn = Callable[[str, int, list[chess.Move]], dict[chess.Move, float]]

_CONSTANTS_PATH = Path(__file__).resolve().parent / "constants" / "findability.json"


# --------------------------------------------------------------------------- #
# Calibration                                                                  #
# --------------------------------------------------------------------------- #


def _logit(p: float, eps: float = 1e-4) -> float:
    p = max(eps, min(1.0 - eps, p))
    return math.log(p / (1.0 - p))


def _sigmoid(x: float) -> float:
    if x >= 0.0:
        return 1.0 / (1.0 + math.exp(-min(x, 60.0)))
    e = math.exp(max(x, -60.0))
    return e / (1.0 + e)


#: Logit points per 400 Elo — the constant that converts between a probability
#: and a rating difference under the Elo expectancy curve.
ELO_LOGIT_SCALE: float = 400.0 / math.log(10.0)


@dataclass(frozen=True)
class Calibration:
    """Turns the raw ``C_A`` curve into a **difficulty rating** and a solve curve.

    Maia's policy head answers "what does a player of this rating *play*, in one
    forward pass" — roughly a one-second blitz move. Read as a probability of
    *finding* something, it is both too low (a player sitting on a position
    calculates) and too flat across rating.

    The Lichess puzzle database supplies the missing ground truth in a specific
    shape: a puzzle rated ``D`` is solved by a player rated ``r`` with
    probability ``1 / (1 + 10 ** ((D - r) / 400))``. So rather than bending the
    curve with a free affine map — which fit the rated-puzzle sample but then
    *lowered* the score on easy positions it had never seen, because a slope
    below 1 in logit space extrapolates the wrong way — we invert that formula.
    Each grid rating implies its own difficulty ``D_r = r - k * logit(C_A(r))``;
    ``D`` is their mean, and the calibrated curve is the Elo expectancy for
    ``D``. That guarantees the right shape at both ends and makes ``r_find`` and
    a puzzle rating literally the same unit.

    ``c0``/``c1`` are the residual affine correction on ``D``. Fitted so the
    *product over a puzzle's whole solution line* reproduces the expectancy,
    they come out at ``0`` and ``1.028`` — the raw curve is already on the
    Lichess rating scale to within 3%, which is the strongest evidence that the
    reweighted human model is measuring the right thing.
    """

    enabled: bool = True
    c0: float = 0.0
    c1: float = 1.0
    clamp: float = 0.002
    """Floor/ceiling on ``C_A`` before inverting. Bounds how far ``D`` can run
    past the grid: 0.002 caps it near 2600, so an unfindable move bottoms out at
    a score of ~3 rather than a spurious 0."""

    def difficulty(self, curve: list[float], grid: list[int]) -> float:
        """Rating at which about half of players find an acceptable move."""
        implied = [
            rating - ELO_LOGIT_SCALE * _logit(value, self.clamp)
            for value, rating in zip(curve, grid, strict=True)
        ]
        mean = sum(implied) / len(implied)
        return mean if not self.enabled else self.c0 + self.c1 * mean

    def apply(self, difficulty: float, rating: float) -> float:
        """Elo expectancy: P(a player rated ``rating`` finds it)."""
        return 1.0 / (1.0 + 10.0 ** ((difficulty - rating) / 400.0))


# --------------------------------------------------------------------------- #
# Constants                                                                    #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class FindabilityConstants:
    """The placeholder constants of spec §3.3, loaded from JSON so Phase 3
    refitting never requires a code change."""

    tau: float = 2.5
    score_mode: str = "calibrated"
    """How the 0-100 score is derived from the C_A curve.

    ``"calibrated"`` (shipped) — reweight by :func:`core.features.visibility`,
    then map the raw curve through :meth:`Calibration.apply` onto the Lichess
    solve-probability scale, and take 100·mean over the grid. ``"mean_ca"`` and
    ``"rfind"`` are the pre-calibration forms, kept so the Phase 3 harness can
    still measure them; both use the old ``calc`` reweight. ``r_find`` is
    reported either way."""
    tau_volatility_enabled: bool = False
    tau_volatility_min: float = 1.0
    tau_volatility_max: float = 6.0
    beta: float = 1.2
    """Reweight strength for the legacy ``calc`` term (``mean_ca`` / ``rfind``)."""
    vis_beta: float = 2.2
    """Reweight strength for :func:`core.features.visibility` (``calibrated``)."""
    vis: VisibilityWeights = field(default_factory=VisibilityWeights)
    calibration: Calibration = field(default_factory=Calibration)
    w_dep: float = 0.45
    w_forc: float = 0.35
    w_narr: float = 0.20
    q_weight: float = 0.6
    dep_offset: int = 1
    dep_span: int = 14
    forc_plies: int = 4
    narr_opponent_nodes: int = 3
    q_min_pv_ply: int = 3
    q_delta_mult: float = 3.0
    multipv: int = 8
    nodes: int = 2_500_000
    rating_grid: tuple[int, ...] = (800, 1100, 1400, 1700, 2000, 2300, 2600)
    gate_win_prob_high: float = 0.97
    gate_win_prob_low: float = 0.03
    score_floor_rating: int = 600
    score_span: int = 2000
    alt_cstar_max: float = 0.15
    alt_pi_floor: float = 0.20
    alt_pi_mult: float = 3.0
    t_mod_min: float = 0.5
    t_mod_max: float = 1.3
    bands: tuple[tuple[int, str], ...] = (
        (90, "Obvious"),
        (70, "Natural"),
        (45, "Needs thought"),
        (20, "Hard"),
        (0, "Engine-only"),
    )

    @classmethod
    def from_dict(cls, data: dict[str, object]) -> "FindabilityConstants":
        weights = data.get("calc_weights", {}) or {}
        engine = data.get("engine", {}) or {}
        bands_raw = data.get("bands") or []
        bands = tuple(
            (int(b["min"]), str(b["label"]))
            for b in sorted(bands_raw, key=lambda b: int(b["min"]), reverse=True)
        ) or cls.bands
        base = cls()
        tau_vol = data.get("tau_volatility", {}) or {}
        vis_raw = data.get("visibility", {}) or {}
        vis = VisibilityWeights(
            check=float(vis_raw.get("check", base.vis.check)),
            capture=float(vis_raw.get("capture", base.vis.capture)),
            promotion=float(vis_raw.get("promotion", base.vis.promotion)),
            forcing=float(vis_raw.get("forcing", base.vis.forcing)),
            deep_quiet=float(vis_raw.get("deep_quiet", base.vis.deep_quiet)),
            deep_quiet_ply=int(vis_raw.get("deep_quiet_ply", base.vis.deep_quiet_ply)),
        )
        cal_raw = data.get("calibration", {}) or {}
        calibration = Calibration(
            enabled=bool(cal_raw.get("enabled", base.calibration.enabled)),
            c0=float(cal_raw.get("c0", base.calibration.c0)),
            c1=float(cal_raw.get("c1", base.calibration.c1)),
            clamp=float(cal_raw.get("clamp", base.calibration.clamp)),
        )
        return cls(
            tau=float(data.get("tau", base.tau)),
            score_mode=str(data.get("score_mode", base.score_mode)),
            vis_beta=float(vis_raw.get("beta", base.vis_beta)),
            vis=vis,
            calibration=calibration,
            tau_volatility_enabled=bool(tau_vol.get("enabled", base.tau_volatility_enabled)),
            tau_volatility_min=float(tau_vol.get("tau_min", base.tau_volatility_min)),
            tau_volatility_max=float(tau_vol.get("tau_max", base.tau_volatility_max)),
            beta=float(data.get("beta", base.beta)),
            w_dep=float(weights.get("dep", base.w_dep)),
            w_forc=float(weights.get("forc", base.w_forc)),
            w_narr=float(weights.get("narr", base.w_narr)),
            q_weight=float(data.get("q_weight", base.q_weight)),
            dep_offset=int(data.get("dep_offset", base.dep_offset)),
            dep_span=int(data.get("dep_span", base.dep_span)),
            forc_plies=int(data.get("forc_plies", base.forc_plies)),
            narr_opponent_nodes=int(data.get("narr_opponent_nodes", base.narr_opponent_nodes)),
            q_min_pv_ply=int(data.get("q_min_pv_ply", base.q_min_pv_ply)),
            q_delta_mult=float(data.get("q_delta_mult", base.q_delta_mult)),
            multipv=int(engine.get("multipv", base.multipv)),
            nodes=int(engine.get("nodes", base.nodes)),
            rating_grid=tuple(int(r) for r in data.get("rating_grid", base.rating_grid)),
            gate_win_prob_high=float(data.get("gate_win_prob_high", base.gate_win_prob_high)),
            gate_win_prob_low=float(data.get("gate_win_prob_low", base.gate_win_prob_low)),
            score_floor_rating=int(data.get("score_floor_rating", base.score_floor_rating)),
            score_span=int(data.get("score_span", base.score_span)),
            alt_cstar_max=float(data.get("alt_cstar_max", base.alt_cstar_max)),
            alt_pi_floor=float(data.get("alt_pi_floor", base.alt_pi_floor)),
            alt_pi_mult=float(data.get("alt_pi_mult", base.alt_pi_mult)),
            t_mod_min=float(data.get("t_mod_min", base.t_mod_min)),
            t_mod_max=float(data.get("t_mod_max", base.t_mod_max)),
            bands=bands,
        )

    @classmethod
    def load(cls, path: str | Path | None = None) -> "FindabilityConstants":
        target = Path(path) if path is not None else _CONSTANTS_PATH
        with open(target, encoding="utf-8") as handle:
            return cls.from_dict(json.load(handle))


# --------------------------------------------------------------------------- #
# Results                                                                      #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Alternate:
    """The strongest move a human could realistically have played instead."""

    uci: str
    san: str
    delta_w: float
    pi: float


@dataclass(frozen=True)
class PositionFindability:
    """Findability verdict for one position (spec §7 ``findability`` payload)."""

    score: int
    """0-100, rating-free, time-free. Under the calibrated mode it is a
    probability: the share of players across the rating grid who find an
    acceptable move. 100 = obvious, single digits = engine-only."""
    r_find: int | None
    """Difficulty rating — the strength at which about half of players find an
    acceptable move, on the same scale as a Lichess puzzle rating. ``None`` for
    a forced position (and, in the legacy ``rfind`` mode, when the curve never
    crosses 0.5)."""
    band: str
    personal: float | None
    """C_A(R_user) with its odds scaled by the time modifier, always in
    ``[0, 1]``; ``None`` when no user rating supplied."""
    personal_star: float | None
    """C_star(R_user) — drives the alternate-move test; ``None`` without a rating."""
    curve: list[tuple[int, float]]
    """(rating, C_A) pairs after isotonic regression — the graph."""
    star_curve: list[tuple[int, float]] = field(default_factory=list)
    alternate: Alternate | None = None
    forced: bool = False


# --------------------------------------------------------------------------- #
# Monotone-curve utilities                                                     #
# --------------------------------------------------------------------------- #


def pava(values: list[float], weights: list[float] | None = None) -> list[float]:
    """Pool-Adjacent-Violators isotonic regression (non-decreasing).

    Returns the monotone-increasing least-squares fit to ``values``. Real
    players improve monotonically with rating, so this guarantees the curve
    does too (spec §3.6).
    """
    n = len(values)
    if n == 0:
        return []
    w = list(weights) if weights is not None else [1.0] * n
    v_stack: list[float] = []
    w_stack: list[float] = []
    count_stack: list[int] = []
    for i in range(n):
        v = values[i]
        wt = w[i]
        count = 1
        while v_stack and v_stack[-1] > v:
            pv = v_stack.pop()
            pw = w_stack.pop()
            pc = count_stack.pop()
            v = (pv * pw + v * wt) / (pw + wt)
            wt = pw + wt
            count += pc
        v_stack.append(v)
        w_stack.append(wt)
        count_stack.append(count)
    out: list[float] = []
    for value, count in zip(v_stack, count_stack, strict=True):
        out.extend([value] * count)
    return out


def invert_monotone(grid: list[int], values: list[float], target: float) -> float | None:
    """Smallest ``x`` where a non-decreasing ``values`` crosses ``target``.

    Linear interpolation between the two bracketing grid points. Returns
    ``None`` when the curve never reaches ``target`` within the grid — the
    spec's "do not extrapolate beyond the model's trained range" rule. When the
    curve is already ``>= target`` at the first grid point, returns that point.
    """
    if not grid or values[-1] < target:
        return None
    if values[0] >= target:
        return float(grid[0])
    for i in range(len(grid) - 1):
        lo, hi = values[i], values[i + 1]
        if lo < target <= hi:
            if hi == lo:
                return float(grid[i + 1])
            frac = (target - lo) / (hi - lo)
            return grid[i] + frac * (grid[i + 1] - grid[i])
    return float(grid[-1])


def interp_at(grid: list[int], values: list[float], x: float) -> float:
    """Linear interpolation of ``values`` over ``grid`` at ``x`` (clamped to range)."""
    if not grid:
        return 0.0
    if x <= grid[0]:
        return values[0]
    if x >= grid[-1]:
        return values[-1]
    for i in range(len(grid) - 1):
        if grid[i] <= x <= grid[i + 1]:
            span = grid[i + 1] - grid[i]
            if span == 0:
                return values[i]
            frac = (x - grid[i]) / span
            return values[i] + frac * (values[i + 1] - values[i])
    return values[-1]


# --------------------------------------------------------------------------- #
# The score                                                                    #
# --------------------------------------------------------------------------- #


def _move_win_prob(me: MoveEval) -> float:
    if me.wdl is not None:
        return win_prob(me.wdl)
    return win_prob_cp(clamp_mate_cp(me.cp, me.mate))


def band_for(score: float, constants: FindabilityConstants) -> str:
    for minimum, label in constants.bands:  # sorted high -> low
        if score >= minimum:
            return label
    return constants.bands[-1][1]


def gate_reason(move_evals: list[MoveEval], constants: FindabilityConstants) -> str | None:
    """Return ``"forced"`` / ``"decided"`` / ``None`` (spec §3.3 Step 1).

    ``forced``: a single candidate move (findability is 100). ``decided``: both
    the best and second-best sit above ``gate_win_prob_high`` or below
    ``gate_win_prob_low`` — no real decision exists, so findability is *not
    scored* (the API emits ``null``, never ``0``). Opening-book gating is the
    caller's responsibility (it needs move history, not just the position).
    """
    if len(move_evals) <= 1:
        return "forced"
    probs = sorted((_move_win_prob(me) for me in move_evals), reverse=True)
    best_wp, second_wp = probs[0], probs[1]
    hi, lo = constants.gate_win_prob_high, constants.gate_win_prob_low
    both_won = best_wp > hi and second_wp > hi
    both_lost = best_wp < lo and second_wp < lo
    if both_won or both_lost:
        return "decided"
    return None


def _time_modifier(
    t_spent: float | None,
    t_expected: float | None,
    constants: FindabilityConstants,
) -> float:
    """``clamp(log2(t_spent/t_expected + 1), t_mod_min, t_mod_max)``.

    Base 2, so that a move at the usual pace changes nothing. The spec's natural
    logarithm gave 0.69 there, which marked every ordinary move down.
    """
    if not t_spent or not t_expected or t_expected <= 0:
        return 1.0
    raw = math.log2(t_spent / t_expected + 1.0)
    return max(constants.t_mod_min, min(constants.t_mod_max, raw))


def _apply_time(probability: float, t_mod: float) -> float:
    """Scale the *odds* by the time modifier, so the result stays under 100%.

    Under the calibrated mode this is the same as moving the player's rating:
    more time counts as playing a little above it, less time a little below.
    """
    if probability <= 0.0 or probability >= 1.0:
        return probability
    odds = probability / (1.0 - probability) * t_mod
    return odds / (1.0 + odds)


def unlisted_acceptable_share(
    probs: list[float], tau: float, unlisted: int
) -> float:
    """Of the legal moves the engine did not list, how many are probably fine?

    The lines are sorted, so once the worst listed move already costs more than
    ``tau`` nothing below it can be acceptable: the answer is exactly 0, which
    is the case for nearly every tactical position. When the worst listed move
    is *still* acceptable, the position has more good moves than lines, and
    counting the rest as failures made quiet positions look hard. The loss is
    then assumed to keep growing by the same step per move.
    """
    if unlisted <= 0 or len(probs) < 2:
        return 0.0
    ranked = sorted(probs, reverse=True)
    worst_loss = (ranked[0] - ranked[-1]) * 100.0
    if worst_loss > tau:
        return 0.0
    step = worst_loss / (len(ranked) - 1)
    if step <= 1e-9:
        return 1.0
    return max(0.0, min(1.0, (tau - worst_loss) / step / unlisted))


def score_position(
    fen: str,
    move_evals: list[MoveEval],
    policy_fn: PolicyFn,
    constants: FindabilityConstants,
    *,
    m_star: chess.Move | None = None,
    user_rating: int | None = None,
    t_spent: float | None = None,
    t_expected: float | None = None,
    volatility: float | None = None,
) -> PositionFindability | None:
    """Compute findability for the position ``fen`` given its MultiPV moves.

    Returns ``None`` when the position is gated out as *decided* (spec §7: the
    payload is ``null``, not ``0``). A *forced* (single-move) position returns a
    result with ``score = 100`` and ``forced = True``.

    ``volatility`` (0-100) feeds the Phase 4 ``tau = f(volatility)`` mapping; it
    is a no-op unless ``constants.tau_volatility_enabled`` is set.
    """
    reason = gate_reason(move_evals, constants)
    if reason == "decided":
        return None
    if reason == "forced":
        return PositionFindability(
            score=100,
            r_find=None,
            band="Forced",
            personal=1.0 if user_rating is not None else None,
            personal_star=1.0 if user_rating is not None else None,
            curve=[(r, 1.0) for r in constants.rating_grid],
            star_curve=[(r, 1.0) for r in constants.rating_grid],
            alternate=None,
            forced=True,
        )

    board = chess.Board(fen)
    moves = [me.move for me in move_evals]
    probs = {me.move: _move_win_prob(me) for me in move_evals}
    if m_star is None:
        m_star = max(move_evals, key=_move_win_prob).move
    best_prob = probs[m_star]

    tau = tau_for(
        volatility,
        base=constants.tau,
        enabled=constants.tau_volatility_enabled,
        tau_min=constants.tau_volatility_min,
        tau_max=constants.tau_volatility_max,
    )
    acceptable = acceptable_set(probs, tau)
    tail_ok = unlisted_acceptable_share(
        list(probs.values()), tau, board.legal_moves.count() - len(moves)
    )

    # Reweight ingredients are rating-independent — compute once. The shipped
    # mode reweights by centred visibility; the legacy modes keep the ``calc``
    # term so the Phase 3 harness can still measure the pre-calibration model.
    calibrated_mode = constants.score_mode == "calibrated"
    if calibrated_mode:
        weight_by_move = centered(
            {me.move: visibility(me, board, constants.vis) for me in move_evals}
        )
        beta = constants.vis_beta
    else:
        weight_by_move = {
            me.move: compute_features(
                me,
                board,
                dep_offset=constants.dep_offset,
                dep_span=constants.dep_span,
                forc_plies=constants.forc_plies,
                w_dep=constants.w_dep,
                w_forc=constants.w_forc,
                w_narr=constants.w_narr,
                q_weight=constants.q_weight,
            ).calc
            for me in move_evals
        }
        beta = constants.beta

    def curves_at(rating: int) -> tuple[dict[chess.Move, float], float, float]:
        pi = policy_fn(fen, rating, moves)
        pi_tilde = reweight(pi, weight_by_move, beta=beta)
        c_star = pi_tilde.get(m_star, 0.0)
        c_a = sum(pi_tilde.get(m, 0.0) for m in acceptable)
        c_a += tail_ok * max(0.0, 1.0 - sum(pi_tilde.values()))
        return pi_tilde, c_star, c_a

    grid = list(constants.rating_grid)
    c_star_raw: list[float] = []
    c_a_raw: list[float] = []
    for rating in grid:
        _pi_tilde, c_star, c_a = curves_at(rating)
        c_star_raw.append(c_star)
        c_a_raw.append(c_a)

    difficulty: float | None = None
    star_difficulty: float | None = None
    if calibrated_mode:
        cal = constants.calibration
        # PAVA first: the difficulty is read off the *monotone* curve, so an
        # incoherent wiggle in the human model cannot leak into it.
        c_a_raw = [max(0.0, min(1.0, v)) for v in pava(c_a_raw)]
        c_star_raw = [max(0.0, min(1.0, v)) for v in pava(c_star_raw)]
        difficulty = cal.difficulty(c_a_raw, grid)
        star_difficulty = cal.difficulty(c_star_raw, grid)
        c_a_raw = [cal.apply(difficulty, r) for r in grid]
        c_star_raw = [cal.apply(star_difficulty, r) for r in grid]

    c_star_iso = [max(0.0, min(1.0, v)) for v in pava(c_star_raw)]
    c_a_iso = [max(0.0, min(1.0, v)) for v in pava(c_a_raw)]

    # ``r_find`` is the rating at which half of players find a good move. Under
    # the calibrated mode it is the fitted difficulty itself — the same unit as
    # a Lichess puzzle rating, and defined even when it lands past the grid,
    # where the 0.5-crossing would have had to report "never".
    if calibrated_mode:
        r_find: float | None = difficulty
        score = round(100.0 * (sum(c_a_iso) / len(c_a_iso)))
        band = band_for(score, constants)
    else:
        r_find = invert_monotone(grid, c_a_iso, 0.5)
        if constants.score_mode == "mean_ca":
            score = round(100.0 * (sum(c_a_iso) / len(c_a_iso)))
            band = band_for(score, constants)
        elif r_find is None:
            score = 0
            band = "Engine-only"
        else:
            frac = 1.0 - (r_find - constants.score_floor_rating) / constants.score_span
            score = round(100.0 * max(0.0, min(1.0, frac)))
            band = band_for(score, constants)

    curve = list(zip(grid, c_a_iso, strict=True))
    star_curve = list(zip(grid, c_star_iso, strict=True))

    personal: float | None = None
    personal_star: float | None = None
    alternate: Alternate | None = None
    if user_rating is not None:
        pi_tilde_user, c_star_user, c_a_user = curves_at(user_rating)
        t_mod = _time_modifier(t_spent, t_expected, constants)
        # The alternate-move test compares the engine move's share against the
        # other candidates' shares, so it stays on the *raw* pi_tilde scale;
        # calibrating one side of that comparison and not the other would
        # silently retire the feature.
        alternate = _best_alternate(
            board, pi_tilde_user, acceptable, probs, best_prob, m_star, c_star_user, constants
        )
        if calibrated_mode and difficulty is not None and star_difficulty is not None:
            # The user's own rating goes straight into the same expectancy the
            # grid uses, so "personal" needs no interpolation between grid
            # points and stays meaningful outside the grid's range.
            c_a_user = constants.calibration.apply(difficulty, user_rating)
            c_star_user = constants.calibration.apply(star_difficulty, user_rating)
        personal = _apply_time(max(0.0, min(1.0, c_a_user)), t_mod)
        personal_star = c_star_user

    return PositionFindability(
        score=int(score),
        r_find=None if r_find is None else int(round(r_find)),
        band=band,
        personal=personal,
        personal_star=personal_star,
        curve=[(int(r), float(v)) for r, v in curve],
        star_curve=[(int(r), float(v)) for r, v in star_curve],
        alternate=alternate,
        forced=False,
    )


def _best_alternate(
    board: chess.Board,
    pi_tilde_user: dict[chess.Move, float],
    acceptable: set[chess.Move],
    probs: dict[chess.Move, float],
    best_prob: float,
    m_star: chess.Move,
    c_star_user: float,
    constants: FindabilityConstants,
) -> Alternate | None:
    """Recommend a different move iff the engine move is effectively unfindable
    for the user yet an acceptable move is realistically playable (spec §3.3 Step 8)."""
    if c_star_user >= constants.alt_cstar_max:
        return None
    threshold = max(constants.alt_pi_floor, constants.alt_pi_mult * c_star_user)
    candidates = [
        (m, pi_tilde_user.get(m, 0.0))
        for m in acceptable
        if m != m_star and pi_tilde_user.get(m, 0.0) >= threshold
    ]
    if not candidates:
        return None
    move, pi = max(candidates, key=lambda pair: pair[1])
    try:
        san = board.san(move)
    except (ValueError, AssertionError):
        san = move.uci()
    return Alternate(
        uci=move.uci(),
        san=san,
        delta_w=delta_w(best_prob, probs.get(move, best_prob)),
        pi=pi,
    )


__all__ = [
    "Alternate",
    "Calibration",
    "FindabilityConstants",
    "PolicyFn",
    "PositionFindability",
    "band_for",
    "gate_reason",
    "interp_at",
    "invert_monotone",
    "pava",
    "score_position",
]
