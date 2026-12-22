"""Guess the Eval — what is specific to it: positions with a real evaluation.

Every answer is Stockfish's, in centipawns **from White's side**, which is what
the slider asks for. The bundled set comes from
``python -m scripts.generate_eval_positions``; do not type numbers into it by
hand, the previous hand-written set was wrong by several pawns. The pool then
grows from the puzzle bank while people play.

Matchmaking, scoring and the record are shared with the other game in
:mod:`server.duels`.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from pathlib import Path

import chess
from fastapi import FastAPI

from server import db
from server.duels import DuelKind, pool_size
from server.engine import analyze, background_work
from server.position_bank import AnalysisFn, random_positions

logger = logging.getLogger(__name__)

EVAL_MIN = -1000
EVAL_MAX = 1000
BUNDLED = Path(__file__).resolve().parents[1] / "core" / "constants" / "eval_positions.json"

POOL_TARGET = 400
GROW_BATCH = 4
GROW_DEPTH = 18

KIND = DuelKind(
    key="eval",
    duels="eval_duels",
    pool="eval_positions",
    item_column="position_id",
    truth_column="true_eval_cp",
    seconds=60,
    guess_min=EVAL_MIN,
    guess_max=EVAL_MAX,
    points_scale=120.0,
    bot_sigma=120.0,
    bot_step=10,
    playable="retired = 0",
    describe=lambda position: {"fen": position["fen"]},
    reveal=lambda position: {"best_line": position["fen_san_history"]},
    empty_message="No positions are available.",
)


def ensure_pool(conn: sqlite3.Connection) -> None:
    """Load the bundled positions once."""

    if conn.execute(
        "SELECT 1 FROM eval_positions WHERE source = 'bundled' LIMIT 1"
    ).fetchone():
        return
    rows = json.loads(BUNDLED.read_text(encoding="utf-8"))["positions"]
    conn.executemany(
        "INSERT INTO eval_positions (fen, true_eval_cp, fen_san_history, source) "
        "VALUES (?, ?, ?, 'bundled')",
        [(row["fen"], row["white_cp"], row["line"]) for row in rows],
    )
    conn.commit()


def white_eval(fen: str, analyzer: AnalysisFn, depth: int) -> tuple[int, str] | None:
    """Stockfish's (centipawns from White, best line in SAN) for a position.

    ``None`` when it falls off the slider: a mate or a +15 has no fair guess.
    """

    board = chess.Board(fen)
    top = analyzer(fen, depth=depth, multipv=1).get("top_moves", [])
    if not top:
        return None
    cp = int(top[0]["eval"]) * (1 if board.turn == chess.WHITE else -1)
    if not EVAL_MIN < cp < EVAL_MAX:
        return None
    line = board.variation_san([chess.Move.from_uci(uci) for uci in top[0]["pv"]])
    return cp, line


def grow_pool(
    conn: sqlite3.Connection, analyzer: AnalysisFn = analyze, *, batch: int = GROW_BATCH
) -> int:
    """Measure a few bank positions and add them to the pool."""

    if pool_size(conn, KIND) >= POOL_TARGET:
        return 0
    added = 0
    for row in random_positions(
        conn, "fen NOT IN (SELECT fen FROM eval_positions)", limit=batch
    ):
        measured = white_eval(str(row["fen"]), analyzer, GROW_DEPTH)
        if measured is None:
            continue
        conn.execute(
            "INSERT INTO eval_positions (fen, true_eval_cp, fen_san_history, source) "
            "VALUES (?, ?, ?, 'measured')",
            (row["fen"], *measured),
        )
        conn.commit()
        added += 1
    return added


def grow_pool_in_background(app: FastAPI) -> None:
    connection = db.connect(app.state.db_path)
    try:
        with background_work():
            grow_pool(connection, app.state.analyze_fn)
    except Exception:  # noqa: BLE001 - growing the pool must never reach a player
        logger.exception("could not measure new positions for Guess the Eval")
    finally:
        connection.close()


__all__ = [
    "EVAL_MAX", "EVAL_MIN", "KIND", "ensure_pool", "grow_pool",
    "grow_pool_in_background", "white_eval",
]
