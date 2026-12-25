"""When a game was played, and what hour that was for the player.

Stored times are always UTC, ``YYYY-MM-DDTHH:MM:SSZ``. Only a player's own time
zone turns one into "late evening", so hours are computed at read time.
"""

from __future__ import annotations

import re
from datetime import datetime, timezone, tzinfo
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

_TAG_RE = re.compile(r'^\[(\w+)\s+"([^"]*)"\]', re.MULTILINE)
_TIME_RE = re.compile(r"(\d{1,2}):(\d{2}):(\d{2})")


def iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _combine(day: str, clock: str) -> datetime | None:
    match = _TIME_RE.search(clock or "")
    if match is None:
        return None
    try:
        date = datetime.strptime(day.strip()[:10].replace(".", "-"), "%Y-%m-%d")
        return date.replace(
            hour=int(match[1]), minute=int(match[2]), second=int(match[3]), tzinfo=timezone.utc
        )
    except ValueError:
        return None


def from_pgn(pgn: str) -> datetime | None:
    """End time when the headers carry one (chess.com), else the UTC start."""

    tags = dict(_TAG_RE.findall(pgn or ""))
    end = tags.get("EndTime", "")
    # Some older exports write a local zone here ("12:34:56 PDT").
    in_utc = not re.search(r"[A-Za-z]", end) or re.search(r"UTC|GMT(\+0+)?$", end)
    return (
        (_combine(tags.get("EndDate", ""), end) if in_utc else None)
        or _combine(tags.get("UTCDate", ""), tags.get("UTCTime", ""))
    )


def _day_only(value: object) -> str | None:
    text = str(value or "").strip()[:10].replace(".", "-")
    try:
        return datetime.strptime(text, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return None


def played_at(meta: dict[str, Any], pgn: str) -> str | None:
    """The most exact time known. A date alone stays a date, never midnight."""

    end = meta.get("end_time")
    if isinstance(end, (int, float)) and end > 0:
        return iso(datetime.fromtimestamp(float(end), tz=timezone.utc))
    moment = from_pgn(pgn)
    if moment is not None:
        return iso(moment)
    tags = dict(_TAG_RE.findall(pgn or ""))
    return (
        _day_only(meta.get("date"))
        or _day_only(tags.get("UTCDate"))
        or _day_only(tags.get("Date"))
    )


def parse(value: Any) -> datetime | None:
    """A stored time. ``None`` for a bare date: its hour is not known."""

    text = str(value or "").strip()
    if len(text) < 19:
        return None
    try:
        return _combine(text[:10], text[11:])
    except ValueError:
        return None


def zone(name: Any) -> tzinfo:
    try:
        return ZoneInfo(str(name)) if name else timezone.utc
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return timezone.utc


__all__ = ["from_pgn", "iso", "parse", "played_at", "zone"]
