"""Reading the ``positions`` bank: real evaluations and fast random picks.

``positions.best_eval`` is only meaningful for positions we analysed ourselves
(mined quiet ones, in centipawns from the side to move). The Lichess import has
no evaluation to store and writes ``0.0``, so reading that column directly makes
every imported puzzle look dead equal. :func:`position_eval` is therefore the
only reader: it returns an engine-measured value from ``position_evals`` or
measures one now, always **centipawns from the side to move**.
"""

from __future__ import annotations

import logging
import random
import sqlite3
from collections.abc import Callable, Iterable
from typing import Any

from server.evalcheck import position_eval_cp

logger = logging.getLogger(__name__)

EVAL_DEPTH = 14
AnalysisFn = Callable[..., dict[str, list[dict[str, Any]]]]


def cached_eval(connection: sqlite3.Connection, position_id: int) -> int | None:
    row = connection.execute(
        "SELECT eval_cp FROM position_evals WHERE position_id = ?", (int(position_id),)
    ).fetchone()
    return None if row is None else int(row["eval_cp"])


def position_eval(
    connection: sqlite3.Connection,
    position: sqlite3.Row,
    analyzer: AnalysisFn | None,
    *,
    depth: int = EVAL_DEPTH,
) -> int | None:
    """Side-to-move centipawns for a bank position; ``None`` when unknowable."""

    position_id = int(position["id"])
    known = cached_eval(connection, position_id)
    if known is not None:
        return known
    if analyzer is None:
        return None
    try:
        value = int(position_eval_cp(str(position["fen"]), depth=depth, analyzer=analyzer))
    except (RuntimeError, ValueError, OSError):
        logger.warning("could not evaluate position %s", position_id, exc_info=True)
        return None
    connection.execute(
        "INSERT OR REPLACE INTO position_evals (position_id, eval_cp, depth) VALUES (?, ?, ?)",
        (position_id, value, depth),
    )
    connection.commit()
    return value


def random_positions(
    connection: sqlite3.Connection,
    where: str = "1",
    params: Iterable[object] = (),
    *,
    limit: int = 1,
    rng: random.Random | None = None,
) -> list[sqlite3.Row]:
    """Up to ``limit`` random bank rows matching ``where``.

    ``ORDER BY RANDOM()`` reads and sorts every match, which on the full
    4.29-million-puzzle import is seconds per click. This starts at a random id
    and walks forward (wrapping once), so the cost is the gap to the next match.
    """

    # Two subqueries: asking for both ends in one SELECT makes SQLite read every row.
    bounds = connection.execute(
        "SELECT (SELECT MIN(id) FROM positions) AS lo, (SELECT MAX(id) FROM positions) AS hi"
    ).fetchone()
    if bounds is None or bounds["lo"] is None:
        return []
    low, high = int(bounds["lo"]), int(bounds["hi"])
    pivot = low + int((rng or random).random() * (high - low + 1))
    values = list(params)
    # NOT INDEXED keeps SQLite on the rowid: with an index it may gather every
    # match first, which is the scan this function exists to avoid.
    query = "SELECT * FROM positions NOT INDEXED WHERE ({where}) AND id {op} ? ORDER BY id LIMIT ?"
    rows = connection.execute(
        query.format(where=where, op=">="), [*values, pivot, limit]
    ).fetchall()
    if len(rows) < limit:
        rows += connection.execute(
            query.format(where=where, op="<"), [*values, pivot, limit - len(rows)]
        ).fetchall()
    return rows


__all__ = ["EVAL_DEPTH", "cached_eval", "position_eval", "random_positions"]
