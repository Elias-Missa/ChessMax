"""Professional-tier Insights metrics.

``insights_metrics`` owns the Tier 1–3 catalogue from ``Insights.md``. This
module adds the layer a player actually reads first: headline KPIs, move-quality
mix, critical-moment performance, rating/accuracy timelines, an opening tree,
endgame conversion, resilience and blunder timing. What any of it says about the
*player* - leaks, strengths, how sure - is decided in ``server/findings.py``.

Everything here is pure over already-persisted rows — no engine, no network — so
it re-runs for free whenever a run is recomputed.

Units, once, so nothing below has to restate them:

* ``review_moves.delta_w`` is an expected-points loss in **win% points (0–100)**.
* ``review_moves.win_prob`` is expected points **before** the move in ``[0, 1]``.
* ``reviews.accuracy`` is the user's CAPS2-style game accuracy in ``[0, 100]``.
"""

from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from datetime import timedelta, timezone, tzinfo
from statistics import fmean, median, pstdev
from typing import Any

from chess_vol.game_review import move_accuracy
from core.clocks import low_clock_seconds, parse_time_control
from core.evaluation import win_prob_cp
from core.grading import INACCURACY_MIN, MISTAKE_MIN, is_blunder
from server import when
from server.findings import (
    CRITICAL_VOLATILITY, MOVE_WINDOWS, QUIET_VOLATILITY, WINNING_WIN_PROB, Game, Move,
    build_findings, by_id, daypart, leaks, read_moves, strengths,
)
from server.game_shape import game_shape, lost_on_time
from server.insights_games import slide_start

# ── Thresholds ────────────────────────────────────────────────────────────────
# One place, so the UI copy and the maths can never drift apart.

#: A critical move is "handled" when it leaks less than this much win%.
CRITICAL_HANDLED_DELTA_W = 5.0

LOSING_WIN_PROB = 0.30
DECISIVE_WIN_PROB = 0.85

#: Games closer together than this belong to one sitting.
SESSION_GAP = timedelta(hours=2)
#: A named variation stands on its own from this many games, else it is counted
#: with the rest of its opening.
VARIATION_MIN_GAMES = 5
#: Added to a family's name for the games outside its big lines.
OTHER_LINES = ", other lines"

# Opening ROI: which line is worth practising *next* (see ``compute_opening_roi``).
#: Shrinkage prior. One game lost in a line is not a 100%-deficit repertoire hole.
ROI_PRIOR_GAMES = 4.0
#: Rare lines are shrunk, not hidden — a once-a-season disaster is real, just small.
ROI_MIN_GAMES = 1
#: ``attribution`` is a priority multiplier, never a licence to invent points.
ROI_ATTRIBUTION_FLOOR = 0.4
ROI_ATTRIBUTION_CEIL = 1.6
#: Accuracy points (0-100) that move attribution by a full 1.0.
ROI_ACCURACY_SCALE = 10.0
#: Par is clamped away from the ends; nobody's realistic target is 0% or 100%.
ROI_PAR_FLOOR = 0.05
ROI_PAR_CEIL = 0.95

_CASTLE_RE = re.compile(r"^(O-O-O|O-O|0-0-0|0-0)")


# ── Shared row helpers ────────────────────────────────────────────────────────
# ``insights_metrics`` imports these; the dependency runs one way only
# (insights_metrics → insights_pro) so there is no import cycle.


def user_won(result: str | None, user_color: str) -> bool:
    if result == "1-0":
        return user_color == "white"
    if result == "0-1":
        return user_color == "black"
    return False


def user_drew(result: str | None) -> bool:
    return result == "1/2-1/2"


def user_points(result: str | None, user_color: str) -> float | None:
    """Actual score for the user: 1 / 0.5 / 0, or ``None`` for unfinished games."""

    if user_drew(result):
        return 0.5
    if result in ("1-0", "0-1"):
        return 1.0 if user_won(result, user_color) else 0.0
    return None


def parse_detail(raw: Any) -> dict[str, Any]:
    if not raw:
        return {}
    if isinstance(raw, dict):
        return raw
    try:
        data = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


_FAMILY = re.compile(
    r".*?\b(?:Defense|Game|Opening|Gambit|System|Attack|Lopez)\b(?: (?:Declined|Accepted))?"
)


def opening_family(name: str) -> str:
    """``Sicilian Defense: Najdorf Variation, English Attack`` -> ``Sicilian Defense``."""

    if ":" in name:
        return name.split(":", 1)[0].strip()
    # Chess.com's names come from an address and have no colon.
    named = _FAMILY.match(name)
    return named[0] if named else opening_variation(name)


def opening_variation(name: str) -> str:
    """The same name without its sub-variations."""

    return re.split(r",|\.\.\.", name, maxsplit=1)[0].strip()


def group_opening_names(facts: list[dict[str, Any]]) -> None:
    """Name each game's opening at the finest level that has enough games.

    Folding every Sicilian into one line hides which one goes wrong; keeping
    every sub-variation leaves lines of one game each. What is left of a family
    after its big lines were taken out is "other lines", never the family's own
    name: that would read as all of it. ``opening_full`` keeps the exact name,
    ``opening_family`` the family.
    """

    counts = Counter(
        (f["user_color"], opening_variation(f["opening_full"])) for f in facts
    )
    split = set()
    for f in facts:
        variation, family = opening_variation(f["opening_full"]), opening_family(f["opening_full"])
        enough = counts[f["user_color"], variation] >= VARIATION_MIN_GAMES
        f["opening_family"] = family
        f["opening_name"] = variation if enough else family
        if enough and variation != family:
            split.add((f["user_color"], family))
    for f in facts:
        if f["opening_name"] == f["opening_family"] and (f["user_color"], f["opening_family"]) in split:
            f["opening_name"] += OTHER_LINES


def _mark_sessions(facts: list[dict[str, Any]]) -> None:
    """Number the games of each sitting, oldest first.

    Only games with an exact time count. A bare date does not say which of two
    games came first, so "the game after a loss" cannot be known from it.
    """

    previous: dict[str, Any] | None = None
    moment = None
    session = 0
    for f in sorted((f for f in facts if f["timestamp"]), key=lambda f: f["timestamp"]):
        now = when.parse(f["timestamp"])
        same = previous is not None and now - moment <= SESSION_GAP
        session += not same
        f["session"] = session
        f["session_index"] = previous["session_index"] + 1 if same else 1
        f["after_loss"] = same and previous["outcome"] == "loss"
        previous, moment = f, now


def castle_side(moves: list[Any]) -> str | None:
    for m in moves:
        san = (m["san"] or "").replace("0", "O")
        match = _CASTLE_RE.match(san)
        if match:
            return "queenside" if match.group(1) == "O-O-O" else "kingside"
    return None


def accuracy_for_delta_w(delta_w: float | None, *, is_book: bool = False) -> float:
    """Per-move accuracy from a win%-point loss.

    Delegates to ``chess_vol.game_review.move_accuracy`` so the review tab and
    Insights can never disagree about what "accuracy" means.
    """

    if is_book:
        return 100.0
    return move_accuracy(max(0.0, float(delta_w or 0.0)) / 100.0)


def _mean(xs: list[float]) -> float | None:
    return fmean(xs) if xs else None


def _rate(hits: float, total: float) -> float:
    return (hits / total) if total else 0.0


def _score_pct(score: float, decided: int) -> float | None:
    """Score fraction in ``[0, 1]``; ``None`` when nothing was decided."""

    return (score / decided) if decided else None


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None else None
    except (TypeError, ValueError):
        return None


# ── Elo maths ─────────────────────────────────────────────────────────────────


def expected_score(user_rating: int | None, opp_rating: int | None) -> float | None:
    """Standard Elo expectancy for one game."""

    if user_rating is None or opp_rating is None:
        return None
    return 1.0 / (1.0 + 10 ** ((opp_rating - user_rating) / 400.0))


def rating_difference(score_fraction: float) -> float:
    """FIDE ``dp``: the rating gap a given score fraction implies.

    Clamped to ±800 because a clean sweep is mathematically infinite and
    a headline number of "+∞" helps nobody.
    """

    p = min(0.999, max(0.001, float(score_fraction)))
    return max(-800.0, min(800.0, -400.0 * math.log10(1.0 / p - 1.0)))


def performance_rating(
    opponent_ratings: list[int], score: float, games: int
) -> int | None:
    """Average-opponent performance rating over the window."""

    if not opponent_ratings or games <= 0:
        return None
    return int(round(fmean(opponent_ratings) + rating_difference(score / games)))


# ── Per-game fact table ───────────────────────────────────────────────────────


def build_game_facts(
    game_rows: list[Any],
    moves_by_review: dict[str, list[Any]],
    zone: tzinfo,
    read: dict[str, list[Move]],
) -> list[dict[str, Any]]:
    """One rich row per analyzed game. ``read`` holds its moves (``read_moves``).

    This is the client's filtering substrate: every dashboard aggregate that can
    be recomputed at game granularity is derived from these rows, so the
    colour/outcome/opponent filters re-aggregate the whole page instead of only
    the game list.
    """

    enriched: list[dict[str, Any]] = []
    for row in game_rows:
        rid = str(row["review_id"])
        color = row["user_color"] or "white"
        result = row["result"]
        points = user_points(result, color)
        outcome = (
            "win" if points == 1.0 else "draw" if points == 0.5 else
            "loss" if points == 0.0 else "unfinished"
        )

        all_moves = moves_by_review.get(rid, [])
        user_moves = [m for m in all_moves if m["is_user_move"]]
        opp_moves = [m for m in all_moves if not m["is_user_move"]]

        low_clock = low_clock_seconds(row["time_control"])
        phase_loss: dict[str, float] = defaultdict(float)
        phase_moves: dict[str, int] = defaultdict(int)
        phase_acc: dict[str, list[float]] = defaultdict(list)
        counts: dict[str, int] = defaultdict(int)
        accuracies: list[float] = []
        total_delta_w = 0.0
        blunders = mistakes = inaccuracies = 0
        critical_moves = 0
        critical_delta_w = 0.0
        critical_handled = 0
        quiet_moves = 0
        quiet_acc: list[float] = []
        crit_acc: list[float] = []
        scramble_moves = 0
        scramble_delta_w = 0.0
        blunder_delta_w = 0.0
        findable_delta_w = 0.0
        findable_moves = 0
        deviation_ply: int | None = None
        first_error_move: int | None = None
        worst: dict[str, Any] | None = None
        crit_times: list[float] = []
        quiet_times: list[float] = []

        for m in user_moves:
            dw = float(m["delta_w"] or 0.0)
            is_book = bool(m["is_book"])
            phase = str(m["phase"] or "middlegame")
            acc = accuracy_for_delta_w(dw, is_book=is_book)
            ply = int(m["ply"] or 0)
            move_no = (ply + 1) // 2

            total_delta_w += dw
            accuracies.append(acc)
            phase_loss[phase] += dw
            phase_moves[phase] += 1
            phase_acc[phase].append(acc)
            counts[str(m["classification"] or "unclassified")] += 1

            if is_blunder(dw):
                blunders += 1
                blunder_delta_w += dw
            elif dw > MISTAKE_MIN:
                mistakes += 1
            elif dw > INACCURACY_MIN:
                inaccuracies += 1

            if not is_book and deviation_ply is None:
                deviation_ply = ply
            if first_error_move is None and dw >= MISTAKE_MIN:
                first_error_move = move_no

            vol = m["volatility"]
            if vol is not None:
                v = float(vol)
                if v >= CRITICAL_VOLATILITY:
                    critical_moves += 1
                    critical_delta_w += dw
                    crit_acc.append(acc)
                    if dw < CRITICAL_HANDLED_DELTA_W:
                        critical_handled += 1
                    if m["time_spent"] is not None:
                        crit_times.append(float(m["time_spent"]))
                elif v <= QUIET_VOLATILITY:
                    quiet_moves += 1
                    quiet_acc.append(acc)
                    if m["time_spent"] is not None:
                        quiet_times.append(float(m["time_spent"]))

            clock = m["clock_remaining"]
            if clock is not None and float(clock) < low_clock:
                scramble_moves += 1
                scramble_delta_w += dw

            findability = m["findability"]
            if findability is not None:
                findable_moves += 1
                if int(findability) > 60:
                    findable_delta_w += dw

            if worst is None or dw > worst["delta_w"]:
                detail = parse_detail(m["detail"])
                lines = detail.get("top_lines") or []
                worst = {
                    "ply": ply,
                    "move_no": move_no,
                    "san": m["san"],
                    "delta_w": dw,
                    "findability": _int_or_none(findability),
                    "volatility": float(vol) if vol is not None else None,
                    "fen": detail.get("fen_before"),
                    "move_uci": detail.get("move_uci"),
                    "best_uci": (lines[0] or {}).get("uci") if lines else None,
                    "best_san": (lines[0] or {}).get("san") if lines else None,
                }

        win_probs = [
            float(m["win_prob"]) for m in user_moves if m["win_prob"] is not None
        ]
        # `review_moves.win_prob` is *mover-relative*, so walking every ply
        # straight out of the table alternates perspective move by move. The
        # resulting curve oscillates around 0.5 and averages to a flat line —
        # which is what the eval spine and the trajectory overlay were drawing.
        # Normalize to White here, reading the mover from whose move it was (a
        # set-up position can start with Black); `_user_curve`
        # already flips the whole curve for a Black player.
        traj = [
            float(m["win_prob"])
            if bool(m["is_user_move"]) == (color == "white")
            else 1.0 - float(m["win_prob"])
            for m in all_moves
            if m["win_prob"] is not None
        ]
        # How it stood in the final position: after the last move, not before it.
        ended = traj[-1] if traj else None
        last_eval = parse_detail(all_moves[-1]["detail"]).get("eval_after_cp") if all_moves else None
        if last_eval is not None:
            ended = win_prob_cp(int(last_eval))
        if len(traj) > 20:
            step = len(traj) / 20.0
            sparkline = [round(traj[int(i * step)], 3) for i in range(20)]
        else:
            sparkline = [round(v, 3) for v in traj]

        user_rating = _int_or_none(
            row["white_rating"] if color == "white" else row["black_rating"]
        )
        opp_rating = _int_or_none(
            row["black_rating"] if color == "white" else row["white_rating"]
        )
        opp_name = (row["black_name"] if color == "white" else row["white_name"]) or "Opponent"

        gap = None if (user_rating is None or opp_rating is None) else opp_rating - user_rating
        band = (
            "unknown" if gap is None
            else "lower" if gap <= -100
            else "higher" if gap >= 100
            else "similar"
        )

        mine = castle_side(user_moves)
        theirs = castle_side(opp_moves)
        moment = when.parse(row["played_at"])
        hour = moment.astimezone(zone).hour if moment else None
        slide = slide_start(read[rid]) if outcome == "loss" else None

        # What kind of position was this? The centre the middlegame was played
        # in and the endgame it turned into are the two axes a study plan can
        # name study material for; everything else here measures move quality
        # rather than position type. Both are None when the game never reached
        # the phase, so a bucket never silently absorbs games it does not own.
        first_mid = next(
            (int(m["ply"]) for m in all_moves if str(m["phase"] or "") == "middlegame"),
            None,
        )
        first_end = next(
            (int(m["ply"]) for m in all_moves if str(m["phase"] or "") == "endgame"),
            None,
        )
        # What the player had when the opening was over: whether the opening or
        # what came after it cost the game.
        after_opening = next((
            float(m["win_prob"]) if m["is_user_move"] else 1.0 - float(m["win_prob"])
            for m in all_moves
            if first_mid is not None and int(m["ply"]) >= first_mid and m["win_prob"] is not None
        ), None)
        shape = game_shape(row["pgn"], middlegame_ply=first_mid, endgame_ply=first_end)

        enriched.append({
            "review_id": rid,
            "game_id": row["game_id"],
            "played_at": row["played_at"],
            "timestamp": when.iso(moment) if moment else None,
            "hour": hour,
            "daypart": daypart(hour),
            "session": None,
            "session_index": None,
            "after_loss": None,
            "user_color": color,
            "time_class": row["time_class"],
            "starting_time": parse_time_control(row["time_control"])[0],
            "opponent": opp_name,
            "opponent_rating": opp_rating,
            "user_rating": user_rating,
            "rating_band": band,
            "rating_gap": gap,
            "result": result,
            "outcome": outcome,
            "points": points,
            "lost_on_time": outcome == "loss" and lost_on_time(row["pgn"]),
            "end_win_prob": None if ended is None else ended if color == "white" else 1.0 - ended,
            "expected_points": expected_score(user_rating, opp_rating),
            "accuracy": float(row["accuracy"]) if row["accuracy"] is not None else _mean(accuracies),
            "eco": (row["eco"] or "").strip() or "Unknown",
            "opening_full": (row["opening_name"] or "").strip() or "Unknown opening",
            "ply_count": int(row["ply_count"] or 0),
            "user_moves": len(user_moves),
            "after_opening": after_opening,
            "mean_volatility": float(row["mean_vol"]) if row["mean_vol"] is not None else None,
            "total_delta_w": total_delta_w,
            "findable_delta_w": findable_delta_w if findable_moves else None,
            "findable_moves": findable_moves,
            "blunders": blunders,
            "blunder_delta_w": blunder_delta_w,
            "mistakes": mistakes,
            "inaccuracies": inaccuracies,
            "classification_counts": dict(counts),
            "phase_delta_w": {k: v for k, v in phase_loss.items()},
            "phase_moves": {k: v for k, v in phase_moves.items()},
            "phase_accuracy": {k: fmean(v) for k, v in phase_acc.items() if v},
            "critical_moves": critical_moves,
            "critical_delta_w": critical_delta_w,
            "critical_handled": critical_handled,
            "critical_accuracy": _mean(crit_acc),
            "quiet_moves": quiet_moves,
            "quiet_accuracy": _mean(quiet_acc),
            "critical_time": _mean(crit_times),
            "quiet_time": _mean(quiet_times),
            "scramble_moves": scramble_moves,
            "scramble_delta_w": scramble_delta_w,
            "castle_side": mine,
            "opponent_castle_side": theirs,
            "centre": shape["centre"],
            "endgame_type": shape["endgame_type"],
            "castle_relation": (
                None if mine is None or theirs is None
                else "same_side" if mine == theirs
                else "opposite_side"
            ),
            "peak_win_prob": max(win_probs) if win_probs else None,
            "trough_win_prob": min(win_probs) if win_probs else None,
            "deviation_ply": deviation_ply,
            "first_error_move": first_error_move,
            "slide_ply": slide.ply if slide else None,
            "biggest_miss": worst,
            "sparkline": sparkline,
            "loss_type": (
                str(row["loss_type"])
                if "loss_type" in row.keys() and row["loss_type"]
                else None
            ),
        })

    group_opening_names(enriched)
    _mark_sessions(enriched)
    enriched.sort(key=lambda r: r.get("timestamp") or r.get("played_at") or "", reverse=True)
    return enriched


# ── Headline KPIs ─────────────────────────────────────────────────────────────


def compute_headline(
    facts: list[dict[str, Any]],
    *,
    total_loss: float,
    fixable_loss: float | None,
) -> dict[str, Any]:
    """The six numbers a player wants before they read anything else."""

    decided = [f for f in facts if f["points"] is not None]
    n = len(decided)
    score = sum(f["points"] for f in decided)
    wins = sum(1 for f in decided if f["points"] == 1.0)
    draws = sum(1 for f in decided if f["points"] == 0.5)
    losses = sum(1 for f in decided if f["points"] == 0.0)

    ratings = [f["user_rating"] for f in facts if f["user_rating"] is not None]
    # ``facts`` is newest-first; the timeline reads oldest-first.
    chrono = list(reversed(facts))
    chrono_ratings = [f["user_rating"] for f in chrono if f["user_rating"] is not None]
    opp_ratings = [f["opponent_rating"] for f in facts if f["opponent_rating"] is not None]
    # Opponents and score have to come from the same games.
    performed = [f for f in decided if f["opponent_rating"] is not None]

    accuracies = [f["accuracy"] for f in facts if f["accuracy"] is not None]
    expected = [f["expected_points"] for f in decided if f["expected_points"] is not None]

    user_moves = sum(f["user_moves"] for f in facts)
    blunders = sum(f["blunders"] for f in facts)
    mistakes = sum(f["mistakes"] for f in facts)
    inaccuracies = sum(f["inaccuracies"] for f in facts)

    best_moves = sum(
        f["classification_counts"].get("best", 0)
        + f["classification_counts"].get("brilliant", 0)
        + f["classification_counts"].get("great", 0)
        for f in facts
    )

    elo = _elo_left_on_board(decided, fixable_loss=fixable_loss, total_loss=total_loss)

    return {
        "record": {
            "games": len(facts),
            "decided": n,
            "wins": wins,
            "draws": draws,
            "losses": losses,
            "score": score,
            "score_pct": _score_pct(score, n),
        },
        "rating": {
            "start": chrono_ratings[0] if chrono_ratings else None,
            "end": chrono_ratings[-1] if chrono_ratings else None,
            "delta": (
                chrono_ratings[-1] - chrono_ratings[0] if len(chrono_ratings) >= 2 else None
            ),
            "peak": max(ratings) if ratings else None,
            "floor": min(ratings) if ratings else None,
            "mean": _mean([float(r) for r in ratings]),
        },
        "opponents": {
            "mean_rating": _mean([float(r) for r in opp_ratings]),
            "toughest": max(opp_ratings) if opp_ratings else None,
            "n_rated": len(opp_ratings),
        },
        "performance_rating": performance_rating(
            [f["opponent_rating"] for f in performed],
            sum(f["points"] for f in performed), len(performed),
        ),
        "expectancy": _expectancy(decided, expected, score),
        "accuracy": {
            "mean": _mean(accuracies),
            "median": median(accuracies) if accuracies else None,
            "best": max(accuracies) if accuracies else None,
            "worst": min(accuracies) if accuracies else None,
            "stdev": pstdev(accuracies) if len(accuracies) >= 2 else None,
            "consistency": _consistency_label(accuracies),
            "n": len(accuracies),
        },
        "volume": {
            "user_moves": user_moves,
            "moves_per_game": _rate(user_moves, len(facts)) if facts else 0.0,
        },
        "error_rates": {
            "blunders": blunders,
            "mistakes": mistakes,
            "inaccuracies": inaccuracies,
            "blunders_per_100": 100 * _rate(blunders, user_moves),
            "mistakes_per_100": 100 * _rate(mistakes, user_moves),
            "inaccuracies_per_100": 100 * _rate(inaccuracies, user_moves),
            "best_move_rate": _rate(best_moves, user_moves),
            "clean_game_rate": _rate(
                sum(1 for f in facts if f["blunders"] == 0), len(facts)
            ),
            "moves_per_blunder": (user_moves / blunders) if blunders else None,
        },
        "loss": {
            "total": total_loss,
            "fixable": fixable_loss,
            "total_per_game": (total_loss / len(facts)) if facts else 0.0,
            "fixable_per_game": (
                (fixable_loss / len(facts)) if fixable_loss is not None and facts else None
            ),
        },
        "elo_left_on_board": elo,
    }


def _expectancy(
    decided: list[dict[str, Any]], expected: list[float], score: float
) -> dict[str, Any]:
    """Actual score against what the rating gaps predicted."""

    rated = [f for f in decided if f["expected_points"] is not None]
    if not rated:
        return {"expected": None, "actual": None, "delta": None, "n": 0, "note": None}
    actual = sum(f["points"] for f in rated)
    exp = sum(expected)
    delta = actual - exp
    note = None
    if abs(delta) >= 1.0:
        note = (
            f"{abs(delta):.1f} points {'above' if delta > 0 else 'below'} "
            f"what the rating gaps predicted"
        )
    return {
        "expected": exp,
        "actual": actual,
        "delta": delta,
        "per_game": delta / len(rated),
        "n": len(rated),
        "note": note,
    }


def _consistency_label(accuracies: list[float]) -> str | None:
    if len(accuracies) < 3:
        return None
    spread = pstdev(accuracies)
    if spread < 6:
        return "Very consistent"
    if spread < 10:
        return "Consistent"
    if spread < 15:
        return "Streaky"
    return "Volatile — your floor is the problem, not your ceiling"


def _elo_left_on_board(
    decided: list[dict[str, Any]],
    *,
    fixable_loss: float | None,
    total_loss: float,
) -> dict[str, Any]:
    """Translate recoverable win% into rating points.

    The model, stated plainly because the number is only worth showing if the
    assumption behind it is visible: 100 win% points recovered inside one game is
    worth at most one full game point, and never more than the game actually
    lost. Recovered points lift the score fraction; the rating gap implied by the
    lift (FIDE ``dp``) is the estimate.

    Per game the recoverable pool is the findability-weighted loss when that game
    has full-tier data, and the loss from outright blunders otherwise. ``basis``
    reports which of the two actually drove the number — ``mixed`` when the run
    spans both, since most runs are shallow with a handful of upgrades.
    """

    if not decided:
        return {"points": None, "basis": None, "recoverable_score": None}

    use_findability = fixable_loss is not None
    full_tier = 0
    recovered = 0.0
    for f in decided:
        has_full = use_findability and f["findable_delta_w"] is not None
        if has_full:
            full_tier += 1
        dropped = 1.0 - float(f["points"])
        if dropped <= 0:
            continue
        pool = (
            f["findable_delta_w"] if has_full
            else f["blunder_delta_w"]
        )
        recovered += min(dropped, float(pool or 0.0) / 100.0)

    n = len(decided)
    basis = (
        "findability" if full_tier == n
        else "blunders" if full_tier == 0
        else "mixed"
    )
    actual = sum(f["points"] for f in decided) / n
    potential = min(0.999, actual + recovered / n)
    points = rating_difference(potential) - rating_difference(actual)
    return {
        "points": round(points),
        "basis": basis,
        "full_tier_games": full_tier,
        "games": n,
        "recoverable_score": recovered,
        "actual_score_pct": actual,
        "potential_score_pct": potential,
        "recoverable_win_pct": fixable_loss if basis == "findability" else total_loss,
        "model": (
            "Recovered win% capped by the result actually dropped, converted to "
            "rating via the FIDE score-to-difference curve."
        ),
    }


# ── Move quality ──────────────────────────────────────────────────────────────

CLASSIFICATION_ORDER = (
    "brilliant", "great", "best", "excellent", "good", "book",
    "inaccuracy", "mistake", "miss", "blunder",
)


def compute_move_quality(moves_by_review: dict[str, list[Any]]) -> dict[str, Any]:
    """Classification mix plus accuracy attribution per phase."""

    counts: dict[str, int] = defaultdict(int)
    total = 0
    phase: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"moves": 0, "acc": [], "loss": 0.0, "blunders": 0, "counts": defaultdict(int)}
    )
    accuracies: list[float] = []

    for moves in moves_by_review.values():
        for m in moves:
            if not m["is_user_move"]:
                continue
            total += 1
            label = str(m["classification"] or "unclassified")
            counts[label] += 1
            dw = float(m["delta_w"] or 0.0)
            acc = accuracy_for_delta_w(dw, is_book=bool(m["is_book"]))
            accuracies.append(acc)
            key = str(m["phase"] or "middlegame")
            bucket = phase[key]
            bucket["moves"] += 1
            bucket["acc"].append(acc)
            bucket["loss"] += dw
            bucket["counts"][label] += 1
            if is_blunder(dw):
                bucket["blunders"] += 1

    mix = [
        {
            "label": label,
            "n": counts.get(label, 0),
            "rate": _rate(counts.get(label, 0), total),
        }
        for label in CLASSIFICATION_ORDER
        if counts.get(label, 0)
    ]
    unclassified = counts.get("unclassified", 0)
    if unclassified:
        mix.append({
            "label": "unclassified",
            "n": unclassified,
            "rate": _rate(unclassified, total),
        })

    by_phase = []
    for key in ("opening", "middlegame", "endgame"):
        b = phase.get(key)
        if not b or not b["moves"]:
            continue
        by_phase.append({
            "phase": key,
            "moves": b["moves"],
            "accuracy": fmean(b["acc"]),
            "delta_w_per_move": b["loss"] / b["moves"],
            "total_delta_w": b["loss"],
            "blunder_rate": _rate(b["blunders"], b["moves"]),
        })

    weakest = min(by_phase, key=lambda p: p["accuracy"]) if by_phase else None
    return {
        "total_moves": total,
        "mix": mix,
        "mean_accuracy": _mean(accuracies),
        "by_phase": by_phase,
        "weakest_phase": weakest["phase"] if weakest else None,
    }


# ── Critical moments ──────────────────────────────────────────────────────────


def compute_critical_moments(moves_by_review: dict[str, list[Any]]) -> dict[str, Any]:
    """Performance on the moves that actually decide games.

    Everybody is less accurate in sharp positions, so the gap on its own says
    nothing about a player; ``findings`` compares it with the opponents' gap.

    A 92% average accuracy means nothing if every point of the missing 8% lands
    on the handful of moves where the position was genuinely balanced on a knife
    edge. This splits by volatility and reports the gap.
    """

    buckets = {
        "critical": {"label": f"Critical (V ≥ {CRITICAL_VOLATILITY:.0f})", "acc": [], "loss": 0.0, "n": 0, "handled": 0, "times": [], "blunders": 0},
        "tense": {"label": "Tense (V 35–60)", "acc": [], "loss": 0.0, "n": 0, "handled": 0, "times": [], "blunders": 0},
        "quiet": {"label": f"Quiet (V ≤ {QUIET_VOLATILITY:.0f})", "acc": [], "loss": 0.0, "n": 0, "handled": 0, "times": [], "blunders": 0},
    }

    for moves in moves_by_review.values():
        for m in moves:
            if not m["is_user_move"] or m["volatility"] is None:
                continue
            v = float(m["volatility"])
            key = (
                "critical" if v >= CRITICAL_VOLATILITY
                else "quiet" if v <= QUIET_VOLATILITY
                else "tense"
            )
            b = buckets[key]
            dw = float(m["delta_w"] or 0.0)
            b["n"] += 1
            b["loss"] += dw
            b["acc"].append(accuracy_for_delta_w(dw, is_book=bool(m["is_book"])))
            if dw < CRITICAL_HANDLED_DELTA_W:
                b["handled"] += 1
            if is_blunder(dw):
                b["blunders"] += 1
            if m["time_spent"] is not None:
                b["times"].append(float(m["time_spent"]))

    rows = []
    for key in ("critical", "tense", "quiet"):
        b = buckets[key]
        rows.append({
            "key": key,
            "label": b["label"],
            "moves": b["n"],
            "accuracy": _mean(b["acc"]),
            "delta_w_per_move": (b["loss"] / b["n"]) if b["n"] else 0.0,
            "total_delta_w": b["loss"],
            "handled_rate": _rate(b["handled"], b["n"]),
            "blunder_rate": _rate(b["blunders"], b["n"]),
            "mean_time": _mean(b["times"]),
        })

    crit = rows[0]
    quiet = rows[2]
    gap = None
    if crit["accuracy"] is not None and quiet["accuracy"] is not None:
        gap = quiet["accuracy"] - crit["accuracy"]

    return {
        "buckets": rows,
        "criticality_gap": gap,
        "critical_conversion": crit["handled_rate"],
        "critical_moves": crit["moves"],
    }


# ── Timelines ─────────────────────────────────────────────────────────────────


def compute_timeline(facts: list[dict[str, Any]]) -> dict[str, Any]:
    """Rating, accuracy and cumulative score over the window (oldest first)."""

    chrono = list(reversed(facts))
    points = []
    cumulative = 0.0
    for idx, f in enumerate(chrono):
        if f["points"] is not None:
            cumulative += f["points"]
        points.append({
            "index": idx + 1,
            "game_id": f["game_id"],
            "played_at": f["played_at"],
            "rating": f["user_rating"],
            "opponent_rating": f["opponent_rating"],
            "accuracy": f["accuracy"],
            "outcome": f["outcome"],
            "points": f["points"],
            "cumulative_score": cumulative,
            "total_delta_w": f["total_delta_w"],
        })

    ratings = [p["rating"] for p in points if p["rating"] is not None]
    accs = [p["accuracy"] for p in points if p["accuracy"] is not None]
    return {
        "points": points,
        "rating_trend": _linear_trend(
            [(i, float(r)) for i, r in enumerate(ratings)]
        ),
        "accuracy_trend": _linear_trend(
            [(i, float(a)) for i, a in enumerate(accs)]
        ),
    }


def _linear_trend(pairs: list[tuple[int, float]]) -> float | None:
    """Least-squares slope per game; ``None`` when there is nothing to fit."""

    n = len(pairs)
    if n < 3:
        return None
    mean_x = fmean([p[0] for p in pairs])
    mean_y = fmean([p[1] for p in pairs])
    num = sum((x - mean_x) * (y - mean_y) for x, y in pairs)
    den = sum((x - mean_x) ** 2 for x, _ in pairs)
    return (num / den) if den else None


# ── Opening tree ──────────────────────────────────────────────────────────────


def compute_opening_tree(facts: list[dict[str, Any]], *, min_games: int = 2) -> dict[str, Any]:
    """Per-opening performance, split by colour, with post-book quality."""

    groups: dict[tuple[str, str], dict[str, Any]] = defaultdict(
        lambda: {
            "n": 0, "score": 0.0, "decided": 0, "acc": [], "loss": [],
            "deviation": [], "blunders": 0, "moves": 0, "eco": "", "games": [],
            "expected": 0.0, "expected_n": 0,
        }
    )
    for f in facts:
        key = (f["user_color"], f["opening_name"])
        g = groups[key]
        g["n"] += 1
        g["eco"] = g["eco"] or f["eco"]
        if f["points"] is not None:
            g["score"] += f["points"]
            g["decided"] += 1
        if f["accuracy"] is not None:
            g["acc"].append(f["accuracy"])
        if f["points"] is not None and f["expected_points"] is not None:
            g["expected"] += f["expected_points"]
            g["expected_n"] += 1
        opening_loss = float(f["phase_delta_w"].get("opening", 0.0))
        opening_moves = int(f["phase_moves"].get("opening", 0))
        if opening_moves:
            g["loss"].append(opening_loss / opening_moves)
        if f["deviation_ply"] is not None:
            g["deviation"].append(f["deviation_ply"])
        g["blunders"] += f["blunders"]
        g["moves"] += f["user_moves"]
        g["games"].append(f["game_id"])

    rows = []
    for (color, name), g in groups.items():
        rows.append({
            "color": color,
            "opening": name,
            "eco": g["eco"],
            "n": g["n"],
            "score_pct": _score_pct(g["score"], g["decided"]),
            "expected_pct": _score_pct(g["expected"], g["expected_n"]),
            "mean_accuracy": _mean(g["acc"]),
            "opening_delta_w_per_move": _mean(g["loss"]),
            "mean_deviation_ply": _mean([float(d) for d in g["deviation"]]),
            "blunders_per_100": 100 * _rate(g["blunders"], g["moves"]),
            "game_ids": g["games"][:20],
        })
    rows.sort(key=lambda r: (-r["n"], r["opening"]))

    roi = compute_opening_roi(rows, facts)
    # One ranking for the whole app: what costs most, and what earns most.
    by_line = {(r["color"], r["opening"]): r for r in rows}
    worst = next((
        by_line[r["color"], r["opening"]] for r in roi["top"] if r["n"] >= min_games
    ), None)
    best = max((
        r for r in rows
        if r["roi"] and r["n"] >= min_games and r["score_pct"] > r["roi"]["par_pct"]
    ), key=lambda r: (
        (r["score_pct"] - r["roi"]["par_pct"]) * r["roi"]["confidence"] * r["n"]
    ), default=None)

    return {
        "rows": rows,
        "as_white": [r for r in rows if r["color"] == "white"],
        "as_black": [r for r in rows if r["color"] == "black"],
        "best": best,
        "worst": worst,
        "roi": roi,
        "min_games": min_games,
        "distinct_openings": len({r["opening"] for r in rows}),
    }


# ── Opening ROI ───────────────────────────────────────────────────────────────


def _roi_attribution(
    row: dict[str, Any],
    baseline_opening_dw: float | None,
    baseline_accuracy: float | None,
) -> tuple[float, dict[str, Any]]:
    """How much of this opening's deficit the *opening* can explain.

    A line you score badly in but play cleanly is not an opening problem — you
    lost those games somewhere else, and drilling the line returns nothing. Both
    signals are ratios against the player's **own** baseline, so a careful player
    and a wild one get the same scale.
    """

    parts: list[float] = []
    evidence: dict[str, Any] = {}

    dw = row.get("opening_delta_w_per_move")
    if dw is not None and baseline_opening_dw:
        ratio = dw / baseline_opening_dw
        evidence["opening_loss_ratio"] = round(ratio, 3)
        parts.append(ratio)

    acc = row.get("mean_accuracy")
    if acc is not None and baseline_accuracy is not None:
        gap = baseline_accuracy - acc          # positive: worse here than usual
        evidence["accuracy_gap"] = round(gap, 2)
        parts.append(1.0 + gap / ROI_ACCURACY_SCALE)

    if not parts:
        return 1.0, evidence
    value = min(max(fmean(parts), ROI_ATTRIBUTION_FLOOR), ROI_ATTRIBUTION_CEIL)
    return value, evidence


def compute_opening_roi(
    rows: list[dict[str, Any]],
    facts: list[dict[str, Any]],
    *,
    min_games: int = ROI_MIN_GAMES,
) -> dict[str, Any]:
    """Rank openings by what practising them would actually return.

    A raw loss rate is the wrong ranking. Three corrections, in order of how
    badly each one misleads without it:

    1. **Exposure.** A line you meet once in a hundred games cannot cost you
       much however badly it goes; one you meet every twentieth game can. Every
       number below is multiplied by ``n / games``, so the ranking is in points
       lost *per 100 games played*, not per game of that opening.
    2. **Par, not 50%.** Scoring 50% against equal opposition is the expected
       result, not a leak — ranking on win rate alone promotes every line the
       player happens to meet strong opponents in. Par is the mean Elo
       expectancy of the actual opponents faced in that line, shifted by however
       much the player beats their rating **in their other games**, so a line is
       only underwater relative to the rest of that player's results.
    3. **Attribution.** Underperforming a line you nonetheless play accurately
       is not fixed by studying it (see ``_roi_attribution``).

    Small samples are shrunk toward zero (``ROI_PRIOR_GAMES``) rather than
    filtered, so a 0-for-2 disaster appears — well below a line with real
    evidence behind it.

    ``points_per_100_games`` is the honest size of the hole and is in the leak
    board's unit (win% per game); ``roi_score`` folds in ``attribution`` and is
    the ranking key — a priority, not a quantity.
    """

    n_games = len(facts)
    params = {
        "prior_games": ROI_PRIOR_GAMES,
        "min_games": min_games,
        "accuracy_scale": ROI_ACCURACY_SCALE,
        "attribution_range": [ROI_ATTRIBUTION_FLOOR, ROI_ATTRIBUTION_CEIL],
    }
    if not rows or not n_games:
        return {"rows": [], "top": [], "n_games": n_games, "baseline": {}, "params": params}

    decided = [f for f in facts if f["points"] is not None]
    rated = [f for f in decided if f["expected_points"] is not None]
    # The player's own par: expectancy plus however much they habitually beat it.
    # Measured **leave-one-out** — over every game *except* the line being
    # scored — because a repertoire staple that is 60% of the window would
    # otherwise set the baseline it is judged against and score a flat zero.
    rated_total = (
        sum(f["points"] for f in rated),
        sum(f["expected_points"] for f in rated),
        len(rated),
    )
    rated_by_line: dict[tuple[str, str], tuple[float, float, int]] = defaultdict(
        lambda: (0.0, 0.0, 0)
    )
    for f in rated:
        key = (f["user_color"], f["opening_name"])
        pts, exp, n = rated_by_line[key]
        rated_by_line[key] = (pts + f["points"], exp + f["expected_points"], n + 1)

    def _shift(key: tuple[str, str]) -> float:
        pts, exp, n = rated_total
        own_pts, own_exp, own_n = rated_by_line.get(key, (0.0, 0.0, 0))
        rest = n - own_n
        return ((pts - own_pts) - (exp - own_exp)) / rest if rest else 0.0

    overall_score = _score_pct(sum(f["points"] for f in decided), len(decided))
    baseline_opening_dw = _mean([
        float(f["phase_delta_w"].get("opening", 0.0)) / int(f["phase_moves"]["opening"])
        for f in facts
        if int(f["phase_moves"].get("opening", 0) or 0)
    ])
    baseline_accuracy = _mean([f["accuracy"] for f in facts if f["accuracy"] is not None])

    ranked: list[dict[str, Any]] = []
    for row in rows:
        score_pct = row.get("score_pct")
        if score_pct is None or row["n"] < min_games:
            row["roi"] = None
            continue

        expected_pct = row.get("expected_pct")
        shift = _shift((row["color"], row["opening"]))
        par = (
            expected_pct + shift
            if expected_pct is not None
            else (overall_score if overall_score is not None else 0.5)
        )
        par = min(max(par, ROI_PAR_FLOOR), ROI_PAR_CEIL)

        exposure = row["n"] / n_games
        deficit = max(0.0, par - score_pct)
        confidence = row["n"] / (row["n"] + ROI_PRIOR_GAMES)
        points_per_100 = exposure * deficit * 100.0 * confidence
        attribution, evidence = _roi_attribution(row, baseline_opening_dw, baseline_accuracy)

        entry = {
            "color": row["color"],
            "opening": row["opening"],
            "eco": row["eco"],
            "n": row["n"],
            "share": round(exposure, 4),
            "score_pct": score_pct,
            "expected_pct": expected_pct,
            "par_pct": round(par, 4),
            "expectancy_shift": round(shift, 4),
            "deficit_per_game": round(deficit, 4),
            "confidence": round(confidence, 3),
            "attribution": round(attribution, 3),
            "points_per_100_games": round(points_per_100, 2),
            "roi_score": round(points_per_100 * attribution, 2),
            "mean_accuracy": row.get("mean_accuracy"),
            "opening_delta_w_per_move": row.get("opening_delta_w_per_move"),
            "game_ids": row.get("game_ids", [])[:10],
            **evidence,
        }
        row["roi"] = entry
        ranked.append(entry)

    ranked.sort(key=lambda r: (-r["roi_score"], -r["n"], r["opening"]))
    return {
        "rows": ranked,
        "top": [r for r in ranked if r["roi_score"] > 0][:5],
        "n_games": n_games,
        "baseline": {
            "score_pct": overall_score,
            "expectancy_shift": round(
                (rated_total[0] - rated_total[1]) / rated_total[2], 4
            ) if rated_total[2] else 0.0,
            "opening_delta_w_per_move": baseline_opening_dw,
            "accuracy": baseline_accuracy,
        },
        "params": params,
    }


# ── Endgame, resilience, blunder timing ───────────────────────────────────────


def compute_endgame(
    facts: list[dict[str, Any]],
    moves_by_review: dict[str, list[Any]],
) -> dict[str, Any]:
    """Do endgames get reached, and are they converted from where they start?"""

    entry_buckets = {
        "winning": {"label": "Entered winning", "n": 0, "score": 0.0, "decided": 0},
        "equal": {"label": "Entered level", "n": 0, "score": 0.0, "decided": 0},
        "losing": {"label": "Entered worse", "n": 0, "score": 0.0, "decided": 0},
    }
    reached = 0
    loss_sum = 0.0
    move_sum = 0

    for f in facts:
        moves = moves_by_review.get(f["review_id"], [])
        endgame_moves = [
            m for m in moves
            if m["is_user_move"] and str(m["phase"] or "") == "endgame"
        ]
        if not endgame_moves:
            continue
        reached += 1
        loss_sum += sum(float(m["delta_w"] or 0.0) for m in endgame_moves)
        move_sum += len(endgame_moves)

        entry = next((m["win_prob"] for m in endgame_moves if m["win_prob"] is not None), None)
        if entry is None or f["points"] is None:
            continue
        wp = float(entry)
        key = "winning" if wp > 0.6 else "losing" if wp < 0.4 else "equal"
        b = entry_buckets[key]
        b["n"] += 1
        b["score"] += f["points"]
        b["decided"] += 1

    rows = [
        {
            "key": key,
            "label": b["label"],
            "n": b["n"],
            "score_pct": _score_pct(b["score"], b["decided"]),
        }
        for key, b in entry_buckets.items()
    ]
    return {
        "reached": reached,
        "reach_rate": _rate(reached, len(facts)),
        "delta_w_per_move": (loss_sum / move_sum) if move_sum else None,
        "moves": move_sum,
        "entry": rows,
    }


def compute_resilience(facts: list[dict[str, Any]]) -> dict[str, Any]:
    """Conversion of winning positions and recovery from losing ones."""

    winning = [f for f in facts if (f["peak_win_prob"] or 0) > WINNING_WIN_PROB and f["points"] is not None]
    losing = [f for f in facts if (f["trough_win_prob"] if f["trough_win_prob"] is not None else 1) < LOSING_WIN_PROB and f["points"] is not None]
    decisive = [f for f in facts if (f["peak_win_prob"] or 0) > DECISIVE_WIN_PROB and f["points"] is not None]

    dropped = sum(1.0 - f["points"] for f in winning)
    rescued = sum(f["points"] for f in losing)

    return {
        "conversion": {
            "n": len(winning),
            "score_pct": _score_pct(sum(f["points"] for f in winning), len(winning)),
            "points_dropped": dropped,
            "threshold": WINNING_WIN_PROB,
        },
        "comeback": {
            "n": len(losing),
            "score_pct": _score_pct(rescued, len(losing)),
            "points_rescued": rescued,
            "threshold": LOSING_WIN_PROB,
        },
        "missed_wins": {
            "n": sum(1 for f in decisive if f["points"] < 1.0),
            "of": len(decisive),
            "threshold": DECISIVE_WIN_PROB,
            "games": [
                {
                    "game_id": f["game_id"],
                    "opponent": f["opponent"],
                    "peak_win_prob": f["peak_win_prob"],
                    "result": f["result"],
                    "biggest_miss": f["biggest_miss"],
                }
                for f in sorted(
                    (f for f in decisive if f["points"] < 1.0),
                    key=lambda f: -(f["peak_win_prob"] or 0),
                )[:10]
            ],
        },
    }


def compute_blunder_timing(
    facts: list[dict[str, Any]],
    moves_by_review: dict[str, list[Any]],
) -> dict[str, Any]:
    """When inside a game do things go wrong?"""

    buckets = {
        label: {"label": f"Moves {label}", "moves": 0, "blunders": 0, "loss": 0.0}
        for label, _, _ in MOVE_WINDOWS
    }
    for moves in moves_by_review.values():
        for m in moves:
            if not m["is_user_move"]:
                continue
            move_no = (int(m["ply"] or 0) + 1) // 2
            for label, lo, hi in MOVE_WINDOWS:
                if lo <= move_no <= hi:
                    b = buckets[label]
                    dw = float(m["delta_w"] or 0.0)
                    b["moves"] += 1
                    b["loss"] += dw
                    if is_blunder(dw):
                        b["blunders"] += 1
                    break

    rows = [
        {
            "key": label,
            "label": buckets[label]["label"],
            "moves": buckets[label]["moves"],
            "blunders": buckets[label]["blunders"],
            "blunder_rate": _rate(buckets[label]["blunders"], buckets[label]["moves"]),
            "delta_w_per_move": (
                buckets[label]["loss"] / buckets[label]["moves"]
                if buckets[label]["moves"] else 0.0
            ),
        }
        for label, _, _ in MOVE_WINDOWS
    ]
    first_errors = [f["first_error_move"] for f in facts if f["first_error_move"] is not None]
    worst = max((r for r in rows if r["moves"] >= 10), key=lambda r: r["blunder_rate"], default=None)
    return {
        "buckets": rows,
        "mean_first_error_move": _mean([float(x) for x in first_errors]),
        "n_first_error": len(first_errors),
        "worst_window": worst["key"] if worst else None,
    }


# ── Entry point ───────────────────────────────────────────────────────────────


def compute_pro_metrics(
    game_rows: list[Any],
    moves_by_review: dict[str, list[Any]],
    *,
    total_loss: float,
    fixable_loss: float | None,
    zone: tzinfo = timezone.utc,
) -> tuple[dict[str, Any], list[dict[str, Any]], list[Game]]:
    """Compute the whole professional layer.

    Returns ``(pro_metrics, game_facts, games)``. ``game_facts`` is returned
    separately because it doubles as the client's filtering substrate; ``games``
    pairs each fact row with its parsed moves for whoever needs both.
    """

    read = {
        str(row["review_id"]): read_moves(
            moves_by_review.get(str(row["review_id"]), []), row["user_color"] or "white"
        )
        for row in game_rows
    }
    facts = build_game_facts(game_rows, moves_by_review, zone, read)
    controls = {str(row["review_id"]): row["time_control"] for row in game_rows}
    games = [
        Game(
            fact=fact,
            moves=read[fact["review_id"]],
            low_clock=low_clock_seconds(controls.get(fact["review_id"])),
        )
        for fact in facts
    ]
    findings = build_findings(games)
    openings = compute_opening_tree(facts)
    for row in openings["rows"]:
        found = by_id(findings, f"opening:{row['color']}:{row['opening']}")
        row["level"] = found["level"] if found else None
        if row["roi"]:
            row["roi"]["level"] = row["level"]
    return (
        {
            "headline": compute_headline(facts, total_loss=total_loss, fixable_loss=fixable_loss),
            "move_quality": compute_move_quality(moves_by_review),
            "critical_moments": compute_critical_moments(moves_by_review),
            "timeline": compute_timeline(facts),
            "openings": openings,
            "endgame": compute_endgame(facts, moves_by_review),
            "resilience": compute_resilience(facts),
            "blunder_timing": compute_blunder_timing(facts, moves_by_review),
            "findings": findings,
            "leaks": leaks(findings),
            "strengths": strengths(findings),
        },
        facts,
        games,
    )
