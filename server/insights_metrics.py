"""Insights metrics over persisted ``review_moves`` rows (Tier 1–3 + advanced).

The professional layer on top of this catalogue — headline KPIs, move quality,
critical moments, opening tree — lives in :mod:`server.insights_pro`. What sets
the player apart, and how sure that is, lives in :mod:`server.findings`; plain
facts about the games in :mod:`server.insights_games`.
"""

from __future__ import annotations

import json
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any

from core.evaluation import cp_for_win_prob
from core.grading import MISTAKE_MIN, is_blunder
from server import insights_games, threats, when
from server.findings import tactic_label
from server.game_identity import game_url
from server.reviews import ensure_graded
from server.insights_answers import build_answers
from server.insights_narrative import build_narrative, ensure_narrative
from server.study_plan import build_study_plan, ensure_study_plan
from server.insights_trend import compute_run_trend, record
from server.insights_pro import (
    castle_side as _castle_side,
    compute_pro_metrics,
    parse_detail as _parse_detail,
    user_won as _user_won,
)

#: Raise this whenever a stored report would come out differently. A run made by
#: an older version is measured again, from its stored reviews, when it is opened.
METRICS_VERSION = 9

PRACTICE_DELTA_W = MISTAKE_MIN
PRACTICE_FINDABILITY_MIN = 60
#: Positions one report keeps of each kind (tactics allowed, tactics missed, others).
PRACTICE_SET = 40


def load_run_rows(
    connection: Any, review_ids: list[str]
) -> tuple[list[Any], dict[str, list[Any]]]:
    """``(one row per game, moves by review id)`` for these reviews.

    Reviews graded under older rules are brought up to date first, so one report
    never mixes two meanings of "blunder".
    """

    if not review_ids:
        return [], {}
    ensure_graded(connection, review_ids)
    placeholders = ",".join("?" for _ in review_ids)
    game_rows = connection.execute(
        f"""
        SELECT r.review_id, r.game_id, r.user_color, r.accuracy, r.loss_type, r.depth_tier,
               r.total_loss, r.fixable_loss, r.created_at, g.source, g.result,
               g.white_name, g.black_name, g.white_rating, g.black_rating,
               g.eco, g.opening_name, g.played_at, g.time_class, g.time_control, g.pgn,
               AVG(m.volatility) AS mean_vol, COUNT(m.ply) AS ply_count
        FROM reviews r
        JOIN games g ON g.game_id = r.game_id
        LEFT JOIN review_moves m ON m.review_id = r.review_id
        WHERE r.review_id IN ({placeholders})
        GROUP BY r.review_id
        """,
        review_ids,
    ).fetchall()
    moves_by_review: dict[str, list[Any]] = defaultdict(list)
    for m in connection.execute(
        f"SELECT review_id, ply, san, phase, is_book, is_user_move, win_prob, delta_w, "
        f"volatility, time_spent, clock_remaining, classification, findability, detail, "
        f"tactic_tags FROM review_moves WHERE review_id IN ({placeholders}) "
        f"ORDER BY review_id, ply",
        review_ids,
    ):
        moves_by_review[str(m["review_id"])].append(m)
    return game_rows, moves_by_review


def compute_tier1_metrics(
    connection: Any,
    *,
    review_ids: list[str],
) -> dict[str, Any]:
    """Aggregate Tier 1–3 metrics plus steering and practice flags."""

    empty = {
        "version": METRICS_VERSION,
        "total_loss": 0.0,
        "fixable_loss": None,
        "fixable_sample_size": 0,
        "loss_taxonomy": {"counts": {}},
        "time_vs_criticality": {},
        "volatility_profile": {"buckets": []},
        "games": 0,
        "tier2": {},
        "tier3": {},
        "volatility_steering": {},
        "practice_flags": {"count": 0, "full_tier_sample": 0, "items": []},
        "missed_tactics": {},
        "time_scramble_decay": {"buckets": []},
        "maia_naturalness": {},
        "game_explorer": [],
        "ai_coach_takeaways": [],
        "narrative": {},
        "study_plan": {},
        "answers": None,
        "pro": {
            "headline": {},
            "move_quality": {},
            "critical_moments": {},
            "timeline": {"points": []},
            "openings": {"rows": []},
            "endgame": {},
            "resilience": {},
            "blunder_timing": {"buckets": []},
            "findings": [],
            "leaks": [],
            "strengths": [],
        },
        "games_view": {},
    }
    if not review_ids:
        empty["narrative"] = build_narrative(empty)
        empty["study_plan"] = build_study_plan(empty)
        return empty

    game_rows, moves_by_review = load_run_rows(connection, review_ids)
    reviews = game_rows
    moves = [m for rows in moves_by_review.values() for m in rows]

    total_loss = sum(float(r["total_loss"] or 0) for r in reviews)
    full_reviews = [r for r in reviews if r["depth_tier"] == "full"]
    # A review made without the human model has no value; it must not hide the others.
    known_loss = [float(r["fixable_loss"]) for r in full_reviews if r["fixable_loss"] is not None]
    fixable_loss = sum(known_loss) if known_loss else None

    tax_counts: dict[str, int] = defaultdict(int)
    for r in reviews:
        if r["loss_type"]:  # only lost games have one
            tax_counts[str(r["loss_type"])] += 1

    high_vol_times: list[float] = []
    low_vol_times: list[float] = []
    for m in moves:
        if not m["is_user_move"]:
            continue
        if m["time_spent"] is None or m["volatility"] is None:
            continue
        if float(m["volatility"]) >= 60:
            high_vol_times.append(float(m["time_spent"]))
        elif float(m["volatility"]) <= 30:
            low_vol_times.append(float(m["time_spent"]))

    def _avg(xs: list[float]) -> float | None:
        return sum(xs) / len(xs) if xs else None

    buckets = {
        "low": {"label": "Calm", "wins": 0, "n": 0},
        "mid": {"label": "In between", "wins": 0, "n": 0},
        "high": {"label": "Sharp", "wins": 0, "n": 0},
    }
    for row in game_rows:
        mv = float(row["mean_vol"] or 0)
        key = "low" if mv < 35 else "high" if mv > 60 else "mid"
        buckets[key]["n"] += 1
        if _user_won(row["result"], row["user_color"]):
            buckets[key]["wins"] += 1

    profile = []
    for key in ("low", "mid", "high"):
        b = buckets[key]
        n = b["n"]
        profile.append({
            "label": b["label"],
            "n": n,
            "win_rate": (b["wins"] / n) if n else 0.0,
        })

    owner = connection.execute(
        "SELECT u.id, u.timezone FROM reviews r JOIN users u ON u.id = r.user_id "
        "WHERE r.review_id = ?", (review_ids[0],),
    ).fetchone()
    pro, game_facts, games = compute_pro_metrics(
        game_rows,
        moves_by_review,
        total_loss=total_loss,
        fixable_loss=fixable_loss,
        zone=when.zone(owner["timezone"] if owner else None),
    )
    tier2 = _compute_tier2(game_rows, moves_by_review, game_facts)
    tier3 = _compute_tier3(game_facts)
    practice = _compute_practice_flags(game_rows, moves_by_review)

    time_vs_crit = {
        "avg_time_high_vol": _avg(high_vol_times),
        "avg_time_low_vol": _avg(low_vol_times),
        "n_high": len(high_vol_times),
        "n_low": len(low_vol_times),
    }

    payload = {
        "version": METRICS_VERSION,
        "timezone": owner["timezone"] if owner else None,
        "total_loss": total_loss,
        "fixable_loss": fixable_loss,
        "fixable_sample_size": len(known_loss),
        "loss_taxonomy": {"counts": dict(tax_counts)},
        "time_vs_criticality": time_vs_crit,
        "volatility_profile": {"buckets": profile},
        "volatility_steering": insights_games.steering(games),
        "games": len(reviews),
        "tier2": tier2,
        "tier3": tier3,
        "practice_flags": practice,
        "missed_tactics": _compute_missed_tactics(moves_by_review),
        "time_scramble_decay": _compute_time_scramble_decay(moves_by_review),
        "maia_naturalness": _compute_maia_naturalness(moves_by_review),
        # One per-game fact table, used both as the Game Explorer source and as
        # the client's substrate for re-aggregating the dashboard under filters.
        "game_explorer": game_facts,
        "ai_coach_takeaways": _takeaways(pro["leaks"]),
        "games_view": {
            "first_slips": insights_games.first_slips(games),
            "time_use": insights_games.time_use(games),
            "clock_race": insights_games.clock_race(games),
            "tactics": insights_games.tactics(games),
            "missed_chances": insights_games.missed_chances(games),
            "pieces": insights_games.piece_habits(games),
            "repeats": insights_games.repeats(games),
            "recurring": insights_games.recurring(games),
            "free_points": insights_games.free_points(
                games, pro["headline"]["elo_left_on_board"]
            ),
            "repertoire": insights_games.repertoire_gap(
                connection, owner["id"] if owner else None, games
            ),
        },
        "pro": pro,
    }
    payload["narrative"] = build_narrative(payload)
    # The plan reads `pro`, `narrative` and `game_explorer`, so it is built last
    # and stored at the default budget. The dedicated endpoint rebuilds it for
    # any other hours/weeks the player picks — same function, no re-analysis.
    payload["study_plan"] = build_study_plan(payload)
    payload["answers"] = build_answers(payload)
    return payload


def _compute_time_scramble_decay(moves_by_review: dict[str, list[Any]]) -> dict[str, Any]:
    buckets: dict[str, dict[str, Any]] = {
        "deep": {"label": ">60s clock", "loss_sum": 0.0, "moves": 0, "blunders": 0},
        "medium": {"label": "30–60s clock", "loss_sum": 0.0, "moves": 0, "blunders": 0},
        "low": {"label": "10–30s clock", "loss_sum": 0.0, "moves": 0, "blunders": 0},
        "scramble": {"label": "<10s clock", "loss_sum": 0.0, "moves": 0, "blunders": 0},
    }
    for moves in moves_by_review.values():
        for m in moves:
            if not m["is_user_move"]:
                continue
            # sqlite3.Row has no ``.get`` — indexing is the only accessor, and
            # probing for one silently emptied every bucket.
            clock = m["clock_remaining"]
            if clock is None:
                continue
            try:
                clk = float(clock)
            except (TypeError, ValueError):
                continue
            dw = float(m["delta_w"] or 0)
            key = "scramble" if clk < 10 else "low" if clk < 30 else "medium" if clk < 60 else "deep"
            buckets[key]["loss_sum"] += dw
            buckets[key]["moves"] += 1
            if is_blunder(dw):
                buckets[key]["blunders"] += 1

    rows = []
    for key in ("deep", "medium", "low", "scramble"):
        b = buckets[key]
        n = b["moves"]
        rows.append({
            "key": key,
            "label": b["label"],
            "moves": n,
            "delta_w_per_move": (b["loss_sum"] / n) if n else 0.0,
            "blunder_rate": (b["blunders"] / n) if n else 0.0,
        })
    return {"buckets": rows}


def _compute_maia_naturalness(moves_by_review: dict[str, list[Any]]) -> dict[str, Any]:
    matched = 0
    total = 0
    for moves in moves_by_review.values():
        for m in moves:
            if not m["is_user_move"]:
                continue
            findability = m["findability"]
            if findability is not None:
                total += 1
                if int(findability) >= 50:
                    matched += 1
    rate = (matched / total) if total else None
    return {
        "naturalness_rate": rate,
        "sample_size": total,
        "label": (
            "High intuition" if rate and rate >= 0.7
            else "Mixed intuition" if rate and rate >= 0.45
            else "Low intuition (engine-dependent / unorthodox)" if rate is not None
            else "Needs full tier review for Maia intuition"
        )
    }


def _takeaways(leaks: list[dict[str, Any]]) -> list[str]:
    """The top of the leak board as sentences, worded as surely as it is known."""

    out = [
        f"{leak['title']}. {leak['detail']}" if leak["level"] == "clear"
        else f"Too early to be sure: {leak['title'][0].lower()}{leak['title'][1:]}. {leak['detail']}"
        for leak in leaks[:3]
    ]
    return out or [
        "Nothing here is outside what chance would produce. Analyze more games for a "
        "sharper read."
    ]


def _compute_tier2(
    game_rows: list[Any],
    moves_by_review: dict[str, list[Any]],
    facts: list[dict[str, Any]],
) -> dict[str, Any]:
    hours = {f["review_id"]: f["hour"] for f in facts}
    phase_loss: dict[str, float] = defaultdict(float)
    phase_moves: dict[str, int] = defaultdict(int)

    leave_book_plies: list[int] = []
    post_book_deltas: list[float] = []

    conversion = {"wins": 0, "n": 0}
    comeback = {"wins": 0, "n": 0}

    castle_stats = {
        "kingside": {"wins": 0, "n": 0},
        "queenside": {"wins": 0, "n": 0},
        "never": {"wins": 0, "n": 0},
        "same_side": {"wins": 0, "n": 0},
        "opposite_side": {"wins": 0, "n": 0},
    }

    opp_bands: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"wins": 0, "n": 0, "phase_loss": defaultdict(float), "phase_moves": defaultdict(int)}
    )

    missed_wins: list[dict[str, Any]] = []

    by_color = {"white": {"wins": 0, "n": 0}, "black": {"wins": 0, "n": 0}}
    by_eco: dict[str, dict[str, Any]] = defaultdict(lambda: {"wins": 0, "n": 0})
    length_buckets = {
        "short": {"label": "<40 plies", "n": 0, "wins": 0},
        "medium": {"label": "40–80 plies", "n": 0, "wins": 0},
        "long": {"label": ">80 plies", "n": 0, "wins": 0},
    }
    accuracy_over_time: list[dict[str, Any]] = []
    by_hour: dict[int, dict[str, Any]] = defaultdict(lambda: {"wins": 0, "n": 0})

    for row in game_rows:
        rid = str(row["review_id"])
        color = row["user_color"] or "white"
        won = _user_won(row["result"], color)
        result = row["result"]
        game_moves = moves_by_review.get(rid, [])
        user_moves = [m for m in game_moves if m["is_user_move"]]

        # Phase attribution
        for m in user_moves:
            phase = str(m["phase"] or "middlegame")
            phase_loss[phase] += float(m["delta_w"] or 0)
            phase_moves[phase] += 1

        # Repertoire depth — first non-book user move after any book
        book_seen = False
        leave_ply = None
        for m in user_moves:
            if m["is_book"]:
                book_seen = True
                continue
            if book_seen or (leave_ply is None and m["ply"] and int(m["ply"]) <= 20):
                leave_ply = int(m["ply"])
                break
        # Prefer first user move that isn't book
        if leave_ply is None:
            for m in user_moves:
                if not m["is_book"]:
                    leave_ply = int(m["ply"])
                    break
        if leave_ply is not None:
            leave_book_plies.append(leave_ply)
            following = [
                float(m["delta_w"] or 0)
                for m in user_moves
                if int(m["ply"]) >= leave_ply
            ][:5]
            if following:
                post_book_deltas.append(sum(following) / len(following))

        # Conversion / comeback
        if any((m["win_prob"] or 0) > 0.7 for m in user_moves):
            conversion["n"] += 1
            if won:
                conversion["wins"] += 1
        if any((m["win_prob"] or 0) < 0.3 for m in user_moves):
            comeback["n"] += 1
            if won:
                comeback["wins"] += 1

        # Castling
        user_castle = _castle_side(user_moves)
        opp_moves = [m for m in game_moves if not m["is_user_move"]]
        opp_castle = _castle_side(opp_moves)
        if user_castle is None:
            castle_stats["never"]["n"] += 1
            if won:
                castle_stats["never"]["wins"] += 1
        else:
            castle_stats[user_castle]["n"] += 1
            if won:
                castle_stats[user_castle]["wins"] += 1
            if opp_castle is not None:
                key = "opposite_side" if opp_castle != user_castle else "same_side"
                castle_stats[key]["n"] += 1
                if won:
                    castle_stats[key]["wins"] += 1

        # Opponent-relative (banded vs this game's own rating)
        opp_rating = (
            row["black_rating"] if color == "white" else row["white_rating"]
        )
        self_rating = (
            row["white_rating"] if color == "white" else row["black_rating"]
        )
        try:
            center = int(self_rating) if self_rating is not None else None
        except (TypeError, ValueError):
            center = None
        band = _rating_band(opp_rating, center=center)
        opp_bands[band]["n"] += 1
        if won:
            opp_bands[band]["wins"] += 1
        for m in user_moves:
            phase = str(m["phase"] or "middlegame")
            opp_bands[band]["phase_loss"][phase] += float(m["delta_w"] or 0)
            opp_bands[band]["phase_moves"][phase] += 1

        # Missed wins
        peak = None
        peak_ply = None
        for m in user_moves:
            wp = m["win_prob"]
            if wp is not None and float(wp) > 0.85:
                if peak is None or float(wp) > peak:
                    peak = float(wp)
                    peak_ply = int(m["ply"])
        if peak is not None and not won and result not in (None, "*", "1/2-1/2"):
            slip = None
            slip_san = None
            slip_dw = -1.0
            for m in user_moves:
                if peak_ply is not None and int(m["ply"]) < peak_ply:
                    continue
                dw = float(m["delta_w"] or 0)
                if dw > slip_dw:
                    slip_dw = dw
                    slip = int(m["ply"])
                    slip_san = m["san"]
            missed_wins.append({
                "game_id": row["game_id"],
                "peak_win_prob": peak,
                "peak_ply": peak_ply,
                "slip_ply": slip,
                "slip_san": slip_san,
                "slip_delta_w": slip_dw if slip_dw >= 0 else None,
                "opponent": row["black_name"] if color == "white" else row["white_name"],
            })

        # Standard set
        by_color[color]["n"] += 1
        if won:
            by_color[color]["wins"] += 1
        eco = (row["eco"] or "unknown").strip() or "unknown"
        by_eco[eco]["n"] += 1
        if won:
            by_eco[eco]["wins"] += 1
        if row["accuracy"] is not None:
            accuracy_over_time.append({
                "played_at": row["played_at"],
                "accuracy": float(row["accuracy"]),
                "game_id": row["game_id"],
            })
        plies = int(row["ply_count"] or 0)
        lk = "short" if plies < 40 else "long" if plies > 80 else "medium"
        length_buckets[lk]["n"] += 1
        if won:
            length_buckets[lk]["wins"] += 1
        hour = hours.get(rid)
        if hour is not None:
            by_hour[hour]["n"] += 1
            if won:
                by_hour[hour]["wins"] += 1

    phase_attribution = []
    for phase in ("opening", "middlegame", "endgame"):
        n = phase_moves.get(phase, 0)
        loss = phase_loss.get(phase, 0.0)
        phase_attribution.append({
            "phase": phase,
            "total_delta_w": loss,
            "moves": n,
            "delta_w_per_move": (loss / n) if n else 0.0,
        })

    def _rate(bucket: dict[str, Any]) -> dict[str, Any]:
        n = int(bucket["n"])
        return {
            "n": n,
            "wins": int(bucket["wins"]),
            "win_rate": (bucket["wins"] / n) if n else 0.0,
        }

    opp_relative = []
    for band in ("lower", "similar", "higher", "unknown"):
        b = opp_bands.get(band)
        if not b:
            continue
        phases = []
        for phase in ("opening", "middlegame", "endgame"):
            n = int(b["phase_moves"].get(phase, 0))
            loss = float(b["phase_loss"].get(phase, 0.0))
            phases.append({
                "phase": phase,
                "delta_w_per_move": (loss / n) if n else 0.0,
                "moves": n,
            })
        opp_relative.append({
            "band": band,
            **_rate(b),
            "phase_attribution": phases,
        })

    eco_rows = [
        {"eco": eco, **_rate(stats)}
        for eco, stats in sorted(by_eco.items(), key=lambda kv: -kv[1]["n"])[:12]
    ]

    hour_rows = [
        {"hour": h, **_rate(by_hour[h])}
        for h in sorted(by_hour)
    ]

    accuracy_over_time.sort(key=lambda x: x.get("played_at") or "")

    return {
        "phase_attribution": phase_attribution,
        "repertoire_depth": {
            "mean_leave_book_ply": (
                sum(leave_book_plies) / len(leave_book_plies) if leave_book_plies else None
            ),
            "mean_delta_w_next_5": (
                sum(post_book_deltas) / len(post_book_deltas) if post_book_deltas else None
            ),
            "n": len(leave_book_plies),
        },
        "conversion": _rate(conversion),
        "comeback": _rate(comeback),
        "castling": {k: _rate(v) for k, v in castle_stats.items()},
        "opponent_relative": opp_relative,
        "missed_wins": {
            "count": len(missed_wins),
            "examples": missed_wins[:10],
        },
        "standard": {
            "by_color": {k: _rate(v) for k, v in by_color.items()},
            "by_eco": eco_rows,
            "accuracy_over_time": accuracy_over_time[-40:],
            "by_hour": hour_rows,
            "game_length": [
                {"key": k, "label": v["label"], **_rate(v)}
                for k, v in length_buckets.items()
            ],
        },
    }


def _rating_band(opp_rating: Any, *, center: int | None = None) -> str:
    try:
        rating = int(opp_rating) if opp_rating is not None else None
    except (TypeError, ValueError):
        rating = None
    if rating is None:
        return "unknown"
    # Without a stable self-rating on the run, band relative to common gaps
    # using absolute tiers when center unknown.
    if center is None:
        if rating < 1400:
            return "lower"
        if rating > 1800:
            return "higher"
        return "similar"
    diff = rating - center
    if diff <= -100:
        return "lower"
    if diff >= 100:
        return "higher"
    return "similar"


def _compute_tier3(facts: list[dict[str, Any]]) -> dict[str, Any]:
    """Results by place in a sitting, after a loss, and by hour of the day."""

    timed = [f for f in facts if f["session"] is not None]
    lengths: dict[int, int] = defaultdict(int)
    for f in timed:
        lengths[f["session"]] += 1

    def rate(rows: list[dict[str, Any]]) -> dict[str, Any]:
        accuracies = [f["accuracy"] for f in rows if f["accuracy"] is not None]
        wins = sum(f["outcome"] == "win" for f in rows)
        return {
            "n": len(rows),
            "wins": wins,
            "win_rate": wins / len(rows) if rows else 0.0,
            "mean_accuracy": sum(accuracies) / len(accuracies) if accuracies else None,
        }

    def sized(low: int, high: int) -> dict[str, Any]:
        return rate([f for f in timed if low <= lengths[f["session"]] <= high])

    hours = sorted({f["hour"] for f in facts if f["hour"] is not None})
    return {
        "sessions": len(lengths),
        "by_session_index": [
            {"game_index": i, **rate([f for f in timed if f["session_index"] == i])}
            for i in sorted({f["session_index"] for f in timed})
        ],
        "after_loss": rate([f for f in timed if f["after_loss"]]),
        "by_session_length": {
            "short": {"label": "1–2 games", **sized(1, 2)},
            "medium": {"label": "3–5 games", **sized(3, 5)},
            "long": {"label": "6+ games", **sized(6, 10_000)},
        },
        "accuracy_by_hour": [
            {"hour": hour, **rate([f for f in facts if f["hour"] == hour])} for hour in hours
        ],
    }


def _json_list(text: Any) -> list[str]:
    try:
        value = json.loads(text) if text else []
    except (TypeError, json.JSONDecodeError):
        return []
    return [str(v) for v in value] if isinstance(value, list) else []


def _eval_after(move: Any, detail: dict[str, Any], white_moved: bool) -> int | None:
    """Centipawns after the move, for the player who made it."""

    after = detail.get("eval_after_cp")  # stored from White's side
    if after is not None:
        return int(after) if white_moved else -int(after)
    if move["win_prob"] is None or move["delta_w"] is None:
        return None
    return cp_for_win_prob(float(move["win_prob"]) - float(move["delta_w"]) / 100.0)


def _compute_practice_flags(
    game_rows: list[Any],
    moves_by_review: dict[str, list[Any]],
) -> dict[str, Any]:
    """Costly moves worth drilling. A move known to be hard to find is left out."""

    game_meta = {str(r["review_id"]): r for r in game_rows}
    items: list[dict[str, Any]] = []
    full_sample = 0
    for rid, moves in moves_by_review.items():
        meta = game_meta.get(rid)
        if meta is None:
            continue
        for m, answer in zip(moves, [*moves[1:], None]):
            if not m["is_user_move"]:
                continue
            dw = float(m["delta_w"] or 0)
            if dw < PRACTICE_DELTA_W:
                continue
            findability = m["findability"]
            if findability is not None:
                full_sample += 1
                if int(findability) <= PRACTICE_FINDABILITY_MIN:
                    continue
                needs_full = False
            else:
                needs_full = True
            detail = _parse_detail(m["detail"])
            lines = detail.get("top_lines") or []
            best = (lines[0] or {}) if lines else {}
            best_uci = best.get("uci")
            tactic, threat = threats.of_details(
                detail, _parse_detail(answer["detail"]) if answer is not None else None
            )
            # The second look has played the line on to a quiet end.
            line = {**best, "pv_san": (detail.get("again") or {}).get("best") or best.get("pv_san")}
            played_cp = _eval_after(m, detail, meta["user_color"] == "white")
            items.append({
                "review_id": rid,
                "game_id": meta["game_id"],
                "ply": int(m["ply"]),
                "san": m["san"],
                "delta_w": dw,
                "findability": int(findability) if findability is not None else None,
                "volatility": float(m["volatility"]) if m["volatility"] is not None else None,
                "fen": detail.get("fen_before"),
                "move_uci": detail.get("move_uci"),
                "best_uci": best_uci,
                "best_san": best.get("san"),
                "line": threats.line_uci(detail.get("fen_before"), line),
                "tactic": tactic,
                "threat": threat,
                "eval_before_cp": detail.get("eval_cp"),
                "eval_played_cp": played_cp,
                "tags": _json_list(m["tactic_tags"]),
                "clock": m["clock_remaining"],
                "url": game_url(meta["pgn"]),
                "played_at": meta["played_at"],
                "time_class": meta["time_class"],
                "needs_full": needs_full,
                "opponent": (
                    meta["black_name"] if meta["user_color"] == "white" else meta["white_name"]
                ),
                "user_color": meta["user_color"],
            })

    items.sort(key=lambda x: -float(x["delta_w"]))
    room = dict.fromkeys(threats.SETS, PRACTICE_SET)
    kept = []
    for item in items:
        if room[item["tactic"]]:
            room[item["tactic"]] -= 1
            kept.append(item)
    items = kept
    return {
        "count": len(items),
        "sets": {kind: PRACTICE_SET - left for kind, left in room.items()},
        "full_tier_sample": full_sample,
        "delta_w_threshold": PRACTICE_DELTA_W,
        "findability_min": PRACTICE_FINDABILITY_MIN,
        "items": items,
    }


def _compute_missed_tactics(
    moves_by_review: dict[str, list[Any]],
) -> dict[str, Any]:
    """Missed-tactic taxonomy × findability (Insights.md Tier 1 [F] cross)."""

    by_tag: dict[str, dict[str, Any]] = defaultdict(
        lambda: {"n": 0, "high_find": 0, "delta_w_sum": 0.0}
    )
    for moves in moves_by_review.values():
        for m in moves:
            if not m["is_user_move"] or not m["tactic_tags"]:
                continue
            try:
                tags = json.loads(m["tactic_tags"])
            except (TypeError, json.JSONDecodeError):
                continue
            if not isinstance(tags, list):
                continue
            findability = m["findability"]
            dw = float(m["delta_w"] or 0)
            for tag in tags:
                by_tag[str(tag)]["n"] += 1
                by_tag[str(tag)]["delta_w_sum"] += dw
                if findability is not None and int(findability) > 60:
                    by_tag[str(tag)]["high_find"] += 1

    rows = []
    for tag, stats in sorted(by_tag.items(), key=lambda kv: -kv[1]["n"]):
        n = stats["n"]
        rows.append({
            "tag": tag,
            "label": tactic_label(tag),
            "n": n,
            "mean_delta_w": (stats["delta_w_sum"] / n) if n else 0.0,
            "high_findability_n": stats["high_find"],
            "high_findability_rate": (stats["high_find"] / n) if n else 0.0,
        })
    full_tier_n = sum(
        1
        for moves in moves_by_review.values()
        for m in moves
        if m["is_user_move"] and m["findability"] is not None
    )
    return {
        "tags": rows,
        "full_tier_sample_size": full_tier_n,
    }


def persist_practice_flags(
    connection: Any,
    *,
    run_id: str,
    user_id: int,
    practice: dict[str, Any],
    mistake_run_id: int | None = None,
) -> int:
    """Write ``insight_flags`` and optionally bridge into ``mistake_puzzles``.

    Returns the number of flags persisted.
    """

    connection.execute("DELETE FROM insight_flags WHERE run_id = ?", (run_id,))
    inserted = 0
    # The queue shows the newest first, so the costliest go in last.
    for item in reversed(practice.get("items") or []):
        fen = item.get("fen")
        best = item.get("best_uci")
        played = item.get("move_uci")
        side = None
        if fen:
            parts = str(fen).split()
            side = parts[1] if len(parts) > 1 else None
        puzzle_id = (
            None if mistake_run_id is None
            else insert_practice_puzzle(connection, user_id, mistake_run_id, item)
        )
        connection.execute(
            """
            INSERT INTO insight_flags (
                run_id, game_id, review_id, ply, fen, side_to_move, move_uci, best_uci,
                san, delta_w, findability, volatility, needs_full, puzzle_id
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id,
                item.get("game_id"),
                item.get("review_id"),
                int(item.get("ply") or 0),
                fen,
                side,
                played,
                best,
                item.get("san"),
                item.get("delta_w"),
                item.get("findability"),
                item.get("volatility"),
                1 if item.get("needs_full") else 0,
                puzzle_id,
            ),
        )
        inserted += 1
    connection.commit()
    return inserted


def insert_practice_puzzle(
    connection: Any, user_id: int, mistake_run_id: int, item: dict[str, Any]
) -> int | None:
    """Save a flagged move as a Your Mistakes position. ``None`` when it has no
    position to show, no known evaluation, or is already saved."""

    from server.mistakes import BUCKET_BLUNDER, BUCKET_MISSED_WIN, DECISIVE_CP, MistakePuzzle
    from server.mistakes_run import _insert_puzzle

    fen, best, played = item.get("fen"), item.get("best_uci"), item.get("move_uci")
    before, after = item.get("eval_before_cp"), item.get("eval_played_cp")
    if not (fen and best and played) or before is None or after is None:
        return None
    side = str(fen).split()[1]
    opponent = item.get("opponent") or "your opponent"
    found = item.get("findability")
    return _insert_puzzle(connection, user_id, mistake_run_id, MistakePuzzle(
        bucket=BUCKET_MISSED_WIN if before >= DECISIVE_CP else BUCKET_BLUNDER,
        fen=fen,
        side_to_move=side,
        user_color=side,
        best_move=best,
        solution_moves=" ".join(item.get("line") or [best]),
        user_actual_move=played,
        eval_before_cp=int(before),
        eval_best_cp=int(before),
        eval_played_cp=int(after),
        second_best_gap_cp=None,
        volatility=item.get("volatility"),
        maia_solution_rank=None,
        maia_best_in_top3=None if found is None else int(found > PRACTICE_FINDABILITY_MIN),
        clock_seconds=item.get("clock"),
        ply_number=int(item.get("ply") or 0),
        game_url=item.get("url"),
        game_id=item.get("game_id"),
        game_date=(item.get("played_at") or "")[:10] or None,
        time_class=item.get("time_class"),
        opponent=item.get("opponent"),
        caption=(
            f"Against {opponent} you played {item.get('san') or played}, which gave up "
            f"{float(item.get('delta_w') or 0):.0f} points of winning chances. "
            f"The move was {item.get('best_san') or best}."
        ),
        tactic=item.get("tactic"),
        threat=" ".join(item.get("threat") or []) or None,
    ))


def practice_from_reviews(
    connection: Any, *, user_id: int, review_ids: list[str], username: str, source: str
) -> int:
    """Turn the costly moves of freshly synced games into practice positions."""

    if not review_ids:
        return 0
    from server.mistakes_run import _start_run, _update_run

    game_rows, moves = load_run_rows(connection, review_ids)
    items = _compute_practice_flags(game_rows, moves)["items"]
    run_id = _start_run(connection, user_id, username, datetime.now(timezone.utc), source)
    made = sum(
        insert_practice_puzzle(connection, user_id, run_id, item) is not None
        for item in reversed(items)
    )
    _update_run(
        connection, run_id, status="done", games_scanned=len(review_ids),
        games_eligible=len(review_ids), puzzles_created=made,
    )
    return made


def current_metrics(connection: Any, run: Any) -> dict[str, Any] | None:
    """The stored report, measured again first when it is out of date.

    That is when an older version made it, or when the player's time zone has
    become known since: every hour in it was computed in the old one.
    """

    if not run["metrics"]:
        return None
    try:
        stored = json.loads(run["metrics"])
    except json.JSONDecodeError:
        return None
    zone = connection.execute(
        "SELECT timezone, study_focus FROM users WHERE id = ?", (run["user_id"],)
    ).fetchone()
    stale = stored.get("version") != METRICS_VERSION or (
        zone is not None and stored.get("timezone") != zone["timezone"]
    )
    if stale and run["status"] == "complete":
        fresh = recompute_run_metrics(connection, run["run_id"], keep=stored)
        if fresh is not None:
            stored = fresh
    if zone is not None and zone["study_focus"]:
        # The stored copy is the plan for somebody who changed nothing.
        stored["study_plan"] = build_study_plan(stored, focus=json.loads(zone["study_focus"]))
    return ensure_study_plan(ensure_narrative(stored))


def recompute_run_metrics(
    connection: Any, run_id: str, *, keep: dict[str, Any] | None = None
) -> dict[str, Any] | None:
    """Re-compute metrics for an existing run and update insight_runs table."""

    row = connection.execute(
        "SELECT user_id, chesscom_handle, source, window_days, time_class, rated_only "
        "FROM insight_runs WHERE run_id = ?",
        (run_id,),
    ).fetchone()
    if row is None:
        return None

    game_rows = connection.execute(
        "SELECT game_id FROM insight_run_games WHERE run_id = ?", (run_id,)
    ).fetchall()
    if not game_rows:
        return None

    game_ids = [g["game_id"] for g in game_rows]
    placeholders = ",".join("?" for _ in game_ids)
    review_ids = [
        str(r["review_id"]) for r in connection.execute(
            f"SELECT review_id FROM best_reviews WHERE user_id = ? AND game_id IN ({placeholders})",
            [row["user_id"], *game_ids],
        )
    ]
    if not review_ids:
        return None

    metrics = compute_tier1_metrics(connection, review_ids=review_ids)
    trend = compute_run_trend(
        connection,
        user_id=row["user_id"],
        run_id=run_id,
        handle=row["chesscom_handle"],
        window_days=row["window_days"],
        time_class=row["time_class"],
        source=row["source"] if "source" in row.keys() else "chesscom",
        rated_only=bool(row["rated_only"]),
        current_metrics=metrics,
    )
    if trend is not None:
        metrics["trend"] = trend

    if keep:
        metrics = {**{k: v for k, v in keep.items() if k in ("games_failed", "games_skipped")}, **metrics}
        flags = keep.get("practice_flags") or {}
        metrics["practice_flags"] |= {
            k: flags[k] for k in ("persisted", "full_tier_queued") if k in flags
        }
    connection.execute(
        "UPDATE insight_runs SET metrics = ?, updated_at = CURRENT_TIMESTAMP WHERE run_id = ?",
        (json.dumps(metrics), run_id),
    )
    record(connection, run_id, metrics)
    connection.commit()
    return metrics

