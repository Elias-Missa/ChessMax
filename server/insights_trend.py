"""Reports over time: this one against the last, and all of them in a row.

Two reports of the same player usually share games, and totals grow with the
number of games. So a comparison here is per game, between the games that are
*new* since the last report and the games that were only in the last one, and it
says whether the change is bigger than that player's games normally vary.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Sequence
from statistics import fmean
from typing import Any

from server.evidence import CLEAR, compare_groups, with_levels
from server.findings import residual

MIN_NEW_GAMES = 5

#: key, label, unit, whether lower is better, value for one game.
SERIES = (
    ("accuracy", "Accuracy", "%", False, lambda f: f.get("accuracy")),
    ("blunders", "Blunders a game", "", True, lambda f: f.get("blunders")),
    ("loss", "Winning chances given away a game", " points", True,
     lambda f: f.get("total_delta_w")),
    ("result", "Results against rating expectation", "", False, residual),
)


def _load(raw: Any) -> dict[str, Any] | None:
    try:
        value = json.loads(raw) if raw else None
    except (TypeError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def compute_run_trend(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    run_id: str,
    handle: str,
    window_days: int,
    time_class: str,
    source: str = "chesscom",
    rated_only: bool = False,
    current_metrics: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Compare with the previous complete run that had the same settings."""

    prior = connection.execute(
        """
        SELECT run_id, metrics, created_at, games_analyzed
        FROM insight_runs
        WHERE user_id = ? AND chesscom_handle = ? AND window_days = ?
          AND time_class = ? AND COALESCE(source, 'chesscom') = ? AND rated_only = ?
          AND status = 'complete' AND run_id != ? AND metrics IS NOT NULL
          AND created_at <= COALESCE(
              (SELECT created_at FROM insight_runs WHERE run_id = ?), CURRENT_TIMESTAMP)
        ORDER BY created_at DESC
        LIMIT 1
        """,
        (user_id, handle, window_days, time_class, source, int(rated_only), run_id, run_id),
    ).fetchone()
    previous = _load(prior["metrics"]) if prior is not None else None
    if previous is None:
        return None
    return {
        "previous_run_id": prior["run_id"],
        "previous_created_at": prior["created_at"],
        "previous_games_analyzed": prior["games_analyzed"],
        **compare_games(
            (current_metrics or {}).get("game_explorer") or [],
            previous.get("game_explorer") or [],
        ),
    }


def compare_games(
    now: Sequence[dict[str, Any]], before: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    now_ids, before_ids = {f["game_id"] for f in now}, {f["game_id"] for f in before}
    new = [f for f in now if f["game_id"] not in before_ids]
    old = [f for f in before if f["game_id"] not in now_ids]
    if len(old) < MIN_NEW_GAMES:
        # The new report still covers all of the old games: compare with those.
        old = list(before)
    out: dict[str, Any] = {
        "new_games": len(new), "compared_with": len(old), "rows": [], "highlights": [],
    }
    if len(new) < MIN_NEW_GAMES or len(old) < MIN_NEW_GAMES:
        out["highlights"] = [
            f"{len(new)} new game{'' if len(new) == 1 else 's'} since the last report, too few "
            "to compare yet."
        ]
        return out

    picked = []
    for key, label, unit, lower, value in SERIES:
        a = [float(v) for f in new if (v := value(f)) is not None]
        b = [float(v) for f in old if (v := value(f)) is not None]
        estimate = compare_groups(a, b)
        if estimate is not None:
            picked.append((key, label, unit, lower, fmean(a), fmean(b), estimate))
    levels = with_levels([p[-1] for p in picked])
    for (key, label, unit, lower, current, previous, _), estimate in zip(
        picked, levels, strict=True
    ):
        better = (estimate.value < 0) == lower
        out["rows"].append({
            "key": key, "label": label, "unit": unit, "lower_is_better": lower,
            "current": round(current, 3), "previous": round(previous, 3),
            "delta": round(estimate.value, 3), "better": better,
            "level": estimate.level, "p": round(estimate.p, 5),
        })
        if estimate.level == CLEAR:
            out["highlights"].append(
                f"{label} {'improved' if better else 'got worse'}: "
                f"{previous:.1f}{unit} to {current:.1f}{unit}. "
                "That is more than your games normally vary."
            )
    if not out["highlights"]:
        out["highlights"] = [
            "Nothing changed by more than your games normally vary."
        ]
    return out


# ── History ──────────────────────────────────────────────────────────────────


def summary(metrics: dict[str, Any]) -> dict[str, Any]:
    """The few numbers kept after a run itself has been trimmed."""

    head = (metrics.get("pro") or {}).get("headline") or {}
    record, rates = head.get("record") or {}, head.get("error_rates") or {}
    return {
        "games": record.get("games") or 0,
        "score_pct": record.get("score_pct"),
        "accuracy": (head.get("accuracy") or {}).get("mean"),
        "blunders_per_100": rates.get("blunders_per_100"),
        "loss_per_game": (head.get("loss") or {}).get("total_per_game"),
        "rating": (head.get("rating") or {}).get("end"),
        "performance_rating": head.get("performance_rating"),
        "clear": [
            {"id": f["id"], "kind": f["kind"], "title": f["title"], "value": f["value"]}
            for f in (metrics.get("pro") or {}).get("findings") or [] if f["level"] == CLEAR
        ],
    }


def record(connection: sqlite3.Connection, run_id: str, metrics: dict[str, Any]) -> None:
    connection.execute(
        "INSERT INTO insight_history (run_id, user_id, source, handle, window_days, "
        "time_class, rated_only, created_at, summary) "
        "SELECT run_id, user_id, source, chesscom_handle, window_days, time_class, rated_only, created_at, ? "
        "FROM insight_runs WHERE run_id = ? "
        "ON CONFLICT(run_id) DO UPDATE SET summary = excluded.summary",
        (json.dumps(summary(metrics)), run_id),
    )


def history(
    connection: sqlite3.Connection, user_id: int, *, handle: str | None = None,
    window_days: int | None = None, time_class: str | None = None,
) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM insight_history WHERE user_id = ? "
        "AND (? IS NULL OR lower(handle) = lower(?)) AND (? IS NULL OR window_days = ?) "
        "AND (? IS NULL OR time_class = ?) ORDER BY created_at LIMIT 400",
        (user_id, handle, handle, window_days, window_days, time_class, time_class),
    ).fetchall()
    return [
        {
            "run_id": r["run_id"], "source": r["source"], "handle": r["handle"],
            "window_days": r["window_days"], "time_class": r["time_class"],
            "rated_only": bool(r["rated_only"]),
            "created_at": r["created_at"], **(_load(r["summary"]) or {}),
        }
        for r in rows
    ]


__all__ = ["compare_games", "compute_run_trend", "history", "record", "summary"]
