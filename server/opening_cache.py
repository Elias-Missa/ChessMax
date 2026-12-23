"""Cached Lichess explorer lookups.

The explorer is a public endpoint with a soft rate limit, and the builder hits
one position per click, so every answer is cached in SQLite and asked again only
after ``MAX_AGE_DAYS``. Two consequences that matter more than the speed:

* **A warmed position works with no network.** The box this was developed on
  cannot reach lichess.org at all; once a cache row exists the builder is fully
  functional against it, which is also what makes the feature testable.
* **A cache miss with no network is not an error.** It degrades to
  ``None`` — the results dot goes unknown (grey), the ranking falls back to its
  neutral 0.5, and the builder still works. Refusing to show candidates because
  a third-party statistics service is unreachable would be the wrong trade.

Cached by position, not by user: the explorer's answer is a property of the
position and the query, exactly like ``server/position_cache.py``'s reasoning
about engine analyses.
"""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from collections.abc import Callable
from typing import Any, Mapping, Sequence

from core.repertoire import position_key
from pipeline import lichess_explorer
from pipeline.lichess_explorer import (
    DEFAULT_SPEEDS,
    LICHESS,
    MASTERS,
)

#: Module-level seam, monkey-patched in tests exactly like
#: ``chess_vol.server.ENGINE_FACTORY``. Signature matches
#: ``lichess_explorer.fetch_position``'s ``fetch_json``.
FETCH_JSON: Any = None

#: Opening fashion moves slowly; a season-old answer is worth asking again.
MAX_AGE_DAYS = 90

#: How long to leave Lichess alone after it could not be reached. Without this
#: every click offline waits for two timeouts.
RETRY_SECONDS = 60.0

#: The fetcher that failed last, and when.
_failed: tuple[Any, float] = (None, float("-inf"))
#: Why it failed, in words for the page.
_reason = ""


def problem() -> str | None:
    """Why Lichess is not being asked just now, or ``None`` when it is."""

    if _failed[0] is FETCH_JSON and time.monotonic() - _failed[1] < RETRY_SECONDS:
        return _reason
    return None


def params_key(
    *, ratings: Sequence[int] | None, speeds: Sequence[str] | None
) -> str:
    """Stable cache discriminator for the query knobs that change the answer.

    Sorted and joined rather than a dict repr so the same query always produces
    the same key regardless of argument order.
    """

    rating_part = ",".join(str(int(r)) for r in sorted(ratings or ()))
    speed_part = ",".join(sorted(speeds or ()))
    return f"r={rating_part}|s={speed_part}"


def read_cache(
    connection: sqlite3.Connection,
    *,
    database: str,
    fen: str,
    params: str,
) -> tuple[dict[str, Any], bool] | None:
    """``(answer, is_fresh)``, or ``None`` when this was never answered."""

    row = connection.execute(
        """
        SELECT payload, fetched_at >= datetime('now', ?) AS fresh FROM explorer_cache
        WHERE database = ? AND fen_key = ? AND params = ?
        """,
        (f"-{MAX_AGE_DAYS} days", database, position_key(fen), params),
    ).fetchone()
    return (json.loads(row["payload"]), bool(row["fresh"])) if row else None


def write_cache(
    connection: sqlite3.Connection,
    *,
    database: str,
    fen: str,
    params: str,
    payload: Mapping[str, Any],
) -> None:
    try:
        connection.execute(
            """
            INSERT INTO explorer_cache (database, fen_key, params, payload)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(database, fen_key, params) DO UPDATE SET
                payload = excluded.payload,
                fetched_at = CURRENT_TIMESTAMP
            """,
            (database, position_key(fen), params, json.dumps(payload)),
        )
        connection.commit()
    except sqlite3.Error:
        # A cache that cannot be written is a slow cache, not a broken feature.
        pass


def _fetch(fen: str, database: str, options: Mapping[str, Any]) -> dict[str, Any] | None:
    """Ask Lichess, or answer ``None`` at once while it is known to be unreachable."""

    global _failed, _reason
    fetcher = FETCH_JSON
    if _failed[0] is fetcher and time.monotonic() - _failed[1] < RETRY_SECONDS:
        return None
    try:
        return lichess_explorer.fetch_position(
            fen, database=database, fetch_json=fetcher, **options
        )
    except Exception as exc:  # noqa: BLE001
        # An injected fetcher may raise anything, and a statistics service must
        # never take the panel down. A refused question says nothing about the
        # next one; a dead line or a rate limit does.
        if getattr(exc, "kind", "unavailable") != "error":
            _failed = (fetcher, time.monotonic())
            _reason = (
                str(exc) if getattr(exc, "kind", "") in ("needs_token", "rate_limited")
                else "Lichess could not be reached."
            )
        return None


def begin(
    connection: sqlite3.Connection,
    fen: str,
    databases: Sequence[str] = (MASTERS, LICHESS),
    *,
    ratings: Sequence[int] | None = None,
    speeds: Sequence[str] | None = DEFAULT_SPEEDS,
    moves: int = lichess_explorer.DEFAULT_MOVES,
    allow_network: bool = True,
) -> Callable[[], dict[str, tuple[dict[str, Any] | None, str]]]:
    """Start the lookups and return the function that waits for them.

    The caller can ask the engine in the meantime. What is missing is asked in
    one thread, one question after the other, because Lichess wants a client to
    make one request at a time. The database stays on the caller's thread.

    Each answer is ``(payload or None, source)`` with ``source`` one of
    ``cache`` / ``network`` / ``unavailable`` / ``off``, so the page can tell "no
    games here" from "we could not ask". An answer past its age is refreshed,
    and still used when that fails.
    """

    options = {
        name: {"moves": moves, "ratings": None, "speeds": ()} if name == MASTERS
        else {"moves": moves, "ratings": ratings, "speeds": tuple(speeds or ())}
        for name in databases
    }
    params = {
        name: params_key(ratings=o["ratings"], speeds=o["speeds"]) for name, o in options.items()
    }
    known = {
        name: read_cache(connection, database=name, fen=fen, params=params[name])
        for name in databases
    }
    wanted = [n for n in databases if allow_network and not (known[n] and known[n][1])]
    fetched: dict[str, dict[str, Any] | None] = {}
    worker = threading.Thread(
        target=lambda: fetched.update({n: _fetch(fen, n, options[n]) for n in wanted}), daemon=True
    )
    if wanted:
        worker.start()

    def finish() -> dict[str, tuple[dict[str, Any] | None, str]]:
        if wanted:
            worker.join()
        answers: dict[str, tuple[dict[str, Any] | None, str]] = {}
        for name in databases:
            new, old = fetched.get(name), known[name]
            if new is not None:
                write_cache(connection, database=name, fen=fen, params=params[name], payload=new)
                answers[name] = (new, "network")
            elif old:
                answers[name] = (old[0], "cache")
            else:
                answers[name] = (None, "unavailable" if allow_network else "off")
        return answers

    return finish


def lookup(
    connection: sqlite3.Connection, fen: str, *, database: str = LICHESS, **options: Any
) -> tuple[dict[str, Any] | None, str]:
    """One database, waited for: ``(payload or None, source)``."""

    return begin(connection, fen, (database,), **options)()[database]


__all__ = ["FETCH_JSON", "begin", "lookup", "params_key", "problem", "read_cache", "write_cache"]
