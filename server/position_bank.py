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
#: Below this many ids, reading every match is quick (about 20 ms) and exactly even.
READ_ALL = 200_000
#: Above it, stretches of the bank are read, each twice as long as the last.
FIRST_STRETCH = 1_000
LAST_STRETCH = 256_000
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
    classification: str | None = None,
) -> list[sqlite3.Row]:
    """Sample without replacement, independent of gaps between matching IDs.

    Try exact random rowids first for dense banks. A sparse filter reads every
    match of a small bank. In a large one it reads stretches from random places,
    longer each time, and the whole bank only when those hold too few matches:
    a full pass over millions of puzzles is felt on every click.
    """
    if limit < 1:
        return []
    draw = (rng or random).random
    values = tuple(params)
    query = f"SELECT id FROM positions WHERE ({where})"
    # For the mixed feed, bound probes to the chosen class. The classification
    # index contains rowids in order, even with all quiet rows appended last.
    bounds = " WHERE classification = ?" if classification else ""
    low, high = connection.execute(
        f"SELECT (SELECT MIN(id) FROM positions{bounds}), "
        f"(SELECT MAX(id) FROM positions{bounds})",
        (classification, classification) if classification else (),
    ).fetchone()
    if low is None:
        return []
    size = high - low + 1
    ids: dict[int, None] = {}
    if size > 2048:
        for _ in range(4):
            probes = list(dict.fromkeys(low + int(draw() * size) for _ in range(max(64, limit * 2))))
            marks = ",".join("?" for _ in probes)
            matches = {r[0] for r in connection.execute(
                f"SELECT id FROM positions NOT INDEXED WHERE id IN ({marks}) AND ({where})",
                (*probes, *values),
            )}
            ids.update(dict.fromkeys(i for i in probes if i in matches))
            if len(ids) >= limit:
                break
    if len(ids) < limit and size > READ_ALL:
        stretch = FIRST_STRETCH
        while len(ids) < limit and stretch <= LAST_STRETCH:
            # Starting before the first id gives the ends the same chance.
            start = low - stretch + 1 + int(draw() * (size + stretch - 1))
            found = [r[0] for r in connection.execute(
                f"SELECT id FROM positions NOT INDEXED WHERE id BETWEEN ? AND ? AND ({where})",
                (start, start + stretch - 1, *values),
            )]
            while found and len(ids) < limit:
                ids[found.pop(int(draw() * len(found)))] = None
            stretch *= 2
    if len(ids) >= limit:
        picked = list(ids)[:limit]
    elif size <= 2048:
        # Small or demo banks need just one query for the eligible IDs.
        matches = [row[0] for row in connection.execute(query, values)]
        picked = []
        while matches and len(picked) < limit:
            picked.append(matches.pop(int(draw() * len(matches))))
    else:
        # Only a handful of matches in the entire bank, or a bank small enough.
        # Reservoir sampling needs a single pass and O(limit) memory.
        picked = []
        for count, row in enumerate(connection.execute(query, values), start=1):
            if count <= limit:
                picked.insert(int(draw() * count), row[0])
            else:
                slot = int(draw() * count)
                if slot < limit:
                    picked[slot] = row[0]
    if not picked:
        return []
    marks = ",".join("?" for _ in picked)
    rows = {r["id"]: r for r in connection.execute(
        f"SELECT * FROM positions WHERE id IN ({marks})", picked
    )}
    return [rows[i] for i in picked if i in rows]


__all__ = ["EVAL_DEPTH", "cached_eval", "position_eval", "random_positions"]
