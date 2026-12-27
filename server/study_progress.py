"""Following a study plan: save it, tick sessions off, see what moved.

One plan is active per player. It is stored as it was shown, so a later report
cannot quietly change what was promised. Drills are counted from the records the
training modes already keep; nothing here has to be told that a drill was done.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from typing import Any

from server.insights_trend import MIN_NEW_GAMES
from server.study_plan import build_study_plan, clean_focus, program, target_value

#: Where the answers for each block end up: table, time column, extra condition.
_PRACTICE = "card_id IN (SELECT id FROM practice_cards WHERE kind = '{}')"
ACTIVITY: dict[str, tuple[tuple[str, str, str], ...]] = {
    "mistakes": (("practice_reviews", "answered_at", _PRACTICE.format("mistake")),),
    "losses": (("practice_reviews", "answered_at", _PRACTICE.format("review")),
               ("debrief_moments", "answered_at", "reason IS NOT NULL")),
    "openings": (("repertoire_attempts", "timestamp", "1"),),
    "tactics": (
        ("attempts", "timestamp", "1"),
        ("practice_reviews", "answered_at",
         "card_id IN (SELECT c.id FROM practice_cards c JOIN mistake_puzzles m "
         "ON c.ref = CAST(m.id AS TEXT) WHERE c.kind = 'mistake' "
         "AND m.tactic IN ('allowed', 'missed'))"),
        ("safe_answers", "answered_at", "1"),
    ),
    "endgames": (("endgame_results", "created_at", "clock_seconds IS NULL"),),
    "clock": (("endgame_results", "created_at", "clock_seconds IS NOT NULL"),),
    "middlegame": (("hold_results", "timestamp", "mode = 'evalhold'"), ("plan_answers", "answered_at", "1")),
    "calculation": (("forced_attempts", "timestamp", "1"),),
}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")


def active(connection: sqlite3.Connection, user_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM study_plans WHERE user_id = ? AND status = 'active'", (user_id,)
    ).fetchone()


def start(
    connection: sqlite3.Connection, user_id: int, run_id: str, plan: dict[str, Any]
) -> int:
    """Make this the active plan. Whatever was active is kept as replaced."""

    now = _now()
    with connection:
        connection.execute(
            "UPDATE study_plans SET status = 'replaced', ended_at = ? "
            "WHERE user_id = ? AND status = 'active'",
            (now, user_id),
        )
        return int(connection.execute(
            "INSERT INTO study_plans (user_id, run_id, hours_per_week, weeks, plan, started_at) "
            "VALUES (?, ?, ?, ?, ?, ?) RETURNING id",
            (user_id, run_id, plan["hours_per_week"], plan["weeks"], json.dumps(plan), now),
        ).fetchone()[0])


def focus_of(connection: sqlite3.Connection, user_id: int) -> dict[str, str]:
    """How much of each part this player wants."""

    row = connection.execute("SELECT study_focus FROM users WHERE id = ?", (user_id,)).fetchone()
    return clean_focus(json.loads(row["study_focus"]) if row and row["study_focus"] else None)


def set_focus(connection: sqlite3.Connection, user_id: int, focus: dict[str, str]) -> None:
    """Save it, and rebuild the plan being followed from the same report.

    Sessions already ticked stay ticked. Raises ``ValueError`` when the plan
    cannot be rebuilt, and then nothing is saved.
    """

    focus = clean_focus({**focus_of(connection, user_id), **focus})
    row = active(connection, user_id)
    plan = None
    if row is not None:
        from server.insights_metrics import current_metrics

        run = connection.execute(
            "SELECT * FROM insight_runs WHERE run_id = ?", (row["run_id"],)
        ).fetchone()
        metrics = None if run is None else current_metrics(connection, run)
        if metrics is None:
            raise ValueError(
                "The report behind this plan is gone. Make a new report and start its plan."
            )
        plan = build_study_plan(
            metrics, hours_per_week=row["hours_per_week"], weeks=row["weeks"], focus=focus
        )
        if not plan["available"]:
            raise ValueError(plan["reason"])
    with connection:
        connection.execute(
            "UPDATE users SET study_focus = ? WHERE id = ?", (json.dumps(focus), user_id)
        )
        if plan is not None:
            connection.execute(
                "UPDATE study_plans SET plan = ? WHERE id = ?", (json.dumps(plan), row["id"])
            )
            connection.execute(
                "DELETE FROM study_sessions WHERE plan_id = ? AND session > ?",
                (row["id"], len(plan["schedule"])),
            )


def stop(connection: sqlite3.Connection, user_id: int) -> bool:
    with connection:
        return connection.execute(
            "UPDATE study_plans SET status = 'stopped', ended_at = ? "
            "WHERE user_id = ? AND status = 'active'",
            (_now(), user_id),
        ).rowcount > 0


def set_session(
    connection: sqlite3.Connection, row: sqlite3.Row, week: int, session: int, done: bool
) -> None:
    sessions = len(json.loads(row["plan"]).get("schedule") or [])
    if not (1 <= week <= int(row["weeks"]) and 1 <= session <= sessions):
        raise ValueError("no such session in this plan")
    with connection:
        if done:
            connection.execute(
                "INSERT OR IGNORE INTO study_sessions (plan_id, week, session, done_at) "
                "VALUES (?, ?, ?, ?)",
                (row["id"], week, session, _now()),
            )
        else:
            connection.execute(
                "DELETE FROM study_sessions WHERE plan_id = ? AND week = ? AND session = ?",
                (row["id"], week, session),
            )


def week_of(row: sqlite3.Row) -> int:
    """The week of the plan it is now, from 1. Past the last one when it is over."""

    begun = datetime.strptime(row["started_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    return (datetime.now(timezone.utc) - begun).days // 7 + 1


def next_session(connection: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    """The first session of this week that is not done, with its exact drills.

    ``None`` without a plan, when the week is finished, or when the plan is over.
    """

    row = active(connection, user_id)
    if row is None:
        return None
    plan, week = json.loads(row["plan"]), week_of(row)
    schedule = plan.get("schedule") or []
    if week > int(row["weeks"]) or not schedule:
        return None
    done = {
        int(r[0]) for r in connection.execute(
            "SELECT session FROM study_sessions WHERE plan_id = ? AND week = ?", (row["id"], week)
        )
    }
    number = next((n for n in range(1, len(schedule) + 1) if n not in done), None)
    if number is None:
        return None
    blocks = {b["id"]: b for b in plan["blocks"]}
    picks = (plan.get("program") or program(plan))[week - 1][number - 1]
    return {
        "plan_id": int(row["id"]), "week": week, "weeks": int(row["weeks"]),
        "session": number, "sessions": len(schedule),
        "items": [
            {
                "block": item["block"], "title": item["title"], "minutes": item["minutes"],
                **{
                    k: blocks[item["block"]]["drills"][pick].get(k)
                    for k in ("label", "detail", "route", "game_id", "ply")
                },
            }
            for item, pick in zip(schedule[number - 1]["items"], picks, strict=True)
        ],
        "rules": rules(plan),
    }


def rules(plan: dict[str, Any]) -> list[dict[str, str]]:
    """What to keep in mind while playing: the first rule of each block, the clock first."""

    blocks = [*(plan.get("blocks") or []), *(plan.get("habits") or [])]
    blocks.sort(key=lambda b: b["id"] != "clock")
    firsts = [next((d for d in b["drills"] if d["kind"] == "rule"), None) for b in blocks]
    return [{"label": d["label"], "detail": d["detail"]} for d in firsts if d]


def drill_count(connection: sqlite3.Connection, user_id: int, block: str, since: str) -> int | None:
    """Answers given since the plan began, or ``None`` where nothing counts them."""

    sources = ACTIVITY.get(block)
    if sources is None:
        return None
    return sum(
        int(connection.execute(
            # The modes write times in two formats; datetime() reads both.
            f"SELECT COUNT(*) FROM {table} WHERE user_id = ? AND {condition} "
            f"AND datetime({column}) >= datetime(?)",
            (user_id, since),
        ).fetchone()[0])
        for table, column, condition in sources
    )


def _later_report(
    connection: sqlite3.Connection, row: sqlite3.Row
) -> tuple[sqlite3.Row, dict[str, Any]] | None:
    """The newest report made after the plan began, with the same settings."""

    later = connection.execute(
        "SELECT n.* FROM insight_runs n JOIN insight_runs o ON o.run_id = ? "
        "WHERE n.user_id = ? AND n.status = 'complete' AND n.metrics IS NOT NULL "
        "AND n.run_id != o.run_id AND n.created_at > ? "
        "AND lower(n.chesscom_handle) = lower(o.chesscom_handle) "
        "AND COALESCE(n.source, 'chesscom') = COALESCE(o.source, 'chesscom') "
        "AND n.time_class = o.time_class AND n.window_days = o.window_days "
        "AND n.rated_only = o.rated_only "
        "ORDER BY n.created_at DESC LIMIT 1",
        (row["run_id"], row["user_id"], row["started_at"]),
    ).fetchone()
    if later is None:
        return None
    return later, json.loads(later["metrics"])


def _new_reviews(connection: sqlite3.Connection, row: sqlite3.Row, metrics: dict[str, Any]) -> list[str]:
    """Exclude rolling-window overlap, late imports and games of unknown date."""
    original = connection.execute(
        "SELECT metrics FROM insight_runs WHERE run_id = ? AND user_id = ?",
        (row["run_id"], row["user_id"]),
    ).fetchone()
    if original is None:
        return []
    baseline = json.loads(original["metrics"] or "{}").get("game_explorer") or []
    if not baseline:
        return []
    ids = {g["game_id"] for g in metrics.get("game_explorer") or []}
    ids.difference_update(g["game_id"] for g in baseline)
    if not ids:
        return []
    marks = ",".join("?" for _ in ids)
    return [r[0] for r in connection.execute(
        "SELECT r.review_id FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        f"WHERE r.user_id = ? AND g.game_id IN ({marks}) AND datetime(g.played_at) > datetime(?)",
        (row["user_id"], *ids, row["started_at"]),
    )]


def _target(target: dict[str, Any], metrics: dict[str, Any] | None) -> dict[str, Any]:
    now = None if metrics is None else target_value(metrics, target["key"])
    start_value, goal = target.get("start"), target.get("goal")
    status = "waiting"
    if now is not None and start_value is not None and goal is not None:
        sign = 1 if target["better"] == "higher" else -1
        if (now - goal) * sign >= 0:
            status = "reached"
        else:
            status = "closer" if (now - start_value) * sign > 0 else "not_yet"
    return {**target, "now": now, "status": status}


def progress(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    plan = json.loads(row["plan"])
    done = [
        {"week": r["week"], "session": r["session"], "done_at": r["done_at"]}
        for r in connection.execute(
            "SELECT * FROM study_sessions WHERE plan_id = ? ORDER BY week, session", (row["id"],)
        )
    ]
    report = _later_report(connection, row)
    reviews = _new_reviews(connection, row, report[1]) if report else []
    comparison = None
    if len(reviews) >= MIN_NEW_GAMES:
        from server.insights_metrics import compute_tier1_metrics

        comparison = compute_tier1_metrics(connection, review_ids=reviews)
    week = week_of(row)
    if not plan.get("program"):  # saved before drills were named per session
        plan["program"] = program(plan)
    return {
        "id": row["id"], "run_id": row["run_id"], "started_at": row["started_at"],
        "week": min(int(row["weeks"]), week), "over": week > int(row["weeks"]),
        "sessions_done": done, "sessions_total": len(plan.get("schedule") or []) * int(row["weeks"]),
        "blocks": [
            {
                "id": block["id"],
                "drills_done": drill_count(
                    connection, int(row["user_id"]), block["id"], row["started_at"]
                ),
                "target": _target(block["target"], comparison),
            }
            for block in (plan.get("blocks") or []) + (plan.get("habits") or [])
        ],
        "new_games": len(reviews), "minimum_games": MIN_NEW_GAMES,
        "compared_with": None if comparison is None else {
            "run_id": report[0]["run_id"], "created_at": report[0]["created_at"],
        },
        "plan": plan,
    }


__all__ = [
    "active", "drill_count", "focus_of", "next_session", "progress", "rules", "set_focus",
    "set_session", "start", "stop",
]
