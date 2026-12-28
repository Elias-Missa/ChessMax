"""The calendar: which days had a session, and the run of days it makes.

**The day is the player's day, not the server's.** The page sends its local date,
because only it knows the time zone. It is held to one day around UTC, so a wrong
clock cannot make a week of streak.
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta, timezone
from typing import Any


def normalize_day(raw: str | None) -> str:
    """The client's local date, clamped to ±1 day of UTC today.

    Without the clamp a stale or wrong clock writes sessions into arbitrary
    dates and the calendar stops describing anything. Without *accepting* the
    client's date at all, anyone west of UTC starts a new day mid-evening.
    """

    today = datetime.now(timezone.utc).date()
    if not raw:
        return today.isoformat()
    try:
        parsed = date.fromisoformat(str(raw).strip()[:10])
    except ValueError:
        return today.isoformat()
    low, high = today - timedelta(days=1), today + timedelta(days=1)
    return min(max(parsed, low), high).isoformat()


def month_bounds(month: str | None) -> tuple[str, str, str]:
    """``(month, first_day, last_day)`` for a ``YYYY-MM`` string."""

    today = datetime.now(timezone.utc).date()
    try:
        year, mon = (int(part) for part in str(month).split("-")[:2])
        first = date(year, mon, 1)
    except (ValueError, TypeError):
        first = date(today.year, today.month, 1)
    nxt = date(first.year + (first.month == 12), (first.month % 12) + 1, 1)
    last = nxt - timedelta(days=1)
    return (f"{first.year:04d}-{first.month:02d}", first.isoformat(), last.isoformat())


def month_days(
    connection: sqlite3.Connection, user_id: int, month: str | None
) -> dict[str, Any]:
    """Every day of one month with practice in it."""

    label, first, last = month_bounds(month)
    return {
        "month": label, "first_day": first, "last_day": last,
        "days": [
            {
                "day": str(row["day"]), "seconds": int(row["seconds_total"] or 0),
                "complete": row["completed_at"] is not None,
            }
            for row in connection.execute(
                "SELECT day, seconds_total, completed_at FROM daily_sessions "
                "WHERE user_id = ? AND day BETWEEN ? AND ? "
                "AND (seconds_total > 0 OR completed_at IS NOT NULL) ORDER BY day",
                (int(user_id), first, last),
            )
        ],
    }


def streaks(
    connection: sqlite3.Connection, user_id: int, today: str
) -> dict[str, Any]:
    """Runs of completed days, where one missed day a week is forgiven.

    A single bad day should not undo a month. Today is never counted as missed:
    it is not over. A forgiven day keeps the run but does not add to it.
    """

    complete = {
        str(r["day"])
        for r in connection.execute(
            "SELECT day FROM daily_sessions WHERE user_id = ? AND completed_at IS NOT NULL",
            (int(user_id),),
        )
    }
    last = date.fromisoformat(today)
    run = best = 0
    free_used: set[tuple[int, int]] = set()
    forgiven: list[str] = []
    day = date.fromisoformat(min(complete)) if complete else last
    while day <= last:
        week = day.isocalendar()[:2]
        if day.isoformat() in complete:
            run += 1
            best = max(best, run)
        elif day == last:
            pass
        elif run and week not in free_used:
            free_used.add(week)
            forgiven.append(day.isoformat())
        else:
            run = 0
        day += timedelta(days=1)
    return {
        "current": run,
        "best": best,
        "total_days": len(complete),
        "free_day_left": last.isocalendar()[:2] not in free_used,
        "forgiven_days": forgiven,
    }


__all__ = ["month_bounds", "month_days", "normalize_day", "streaks"]
