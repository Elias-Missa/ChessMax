import json
import sqlite3
import sys
from pathlib import Path

import chess
import pytest

from pipeline import seed_demo
from pipeline.seed_demo import DEMO_POSITIONS, QUIET, add_bundled_quiet, seed_demo_positions
from server import db


def test_seed_demo_positions_is_idempotent() -> None:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row

    first = seed_demo_positions(connection)
    second = seed_demo_positions(connection)

    assert first == len(DEMO_POSITIONS)
    assert second == len(DEMO_POSITIONS)

    rows = connection.execute(
        """
        SELECT classification, COUNT(*) AS count
        FROM positions
        WHERE source = 'demo_seed'
        GROUP BY classification
        ORDER BY classification
        """
    ).fetchall()
    assert [(row["classification"], row["count"]) for row in rows] == [
        ("quiet", 5),
        ("tactical", 3),
    ]


def test_seed_demo_positions_are_selectable() -> None:
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row

    seed_demo_positions(connection)

    quiet = connection.execute(
        "SELECT * FROM positions WHERE classification = 'quiet' AND opening_tag IS NULL"
    ).fetchall()
    tactical = connection.execute(
        """
        SELECT *
        FROM positions
        WHERE classification = 'tactical'
          AND rating BETWEEN 1300 AND 1700
        """
    ).fetchall()

    assert len(quiet) == 5
    assert len(tactical) == 3


def test_the_quiet_positions_are_added_once_and_make_sense() -> None:
    connection = db.connect(":memory:")
    rows = json.loads(QUIET.read_text(encoding="utf-8"))["positions"]

    assert add_bundled_quiet(connection) == len(rows) >= 100
    assert add_bundled_quiet(connection) == 0
    for row in rows:
        board = chess.Board(row["fen"])
        assert chess.Move.from_uci(row["best"]) in board.legal_moves
        assert abs(row["cp"]) <= 100  # server.engine.is_quiet_position
    side, best_eval = connection.execute(
        "SELECT side_to_move, best_eval FROM positions WHERE fen = ?", (rows[0]["fen"],)
    ).fetchone()
    assert (side, best_eval) == (rows[0]["fen"].split()[1], rows[0]["cp"])


def test_running_it_on_a_database_in_use_keeps_the_answers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "t.db"
    monkeypatch.setattr(sys, "argv", ["seed_demo", "--db", str(path)])
    seed_demo._main()
    connection = db.connect(path)
    user = connection.execute("INSERT INTO users (username) VALUES ('one')").lastrowid
    demo = connection.execute("SELECT id FROM positions WHERE source = 'demo_seed'").fetchone()[0]
    connection.execute(
        "INSERT INTO forced_attempts (user_id, position_id, user_line, expected_line, matched_plies, total_plies, passed) "
        "VALUES (?, ?, 'd8h4', 'd8h4', 1, 1, 1)", (user, demo),
    )
    connection.commit()

    seed_demo._main()
    assert "Seeded 0 demo positions, 0 Lichess puzzles and 0 quiet positions" in capsys.readouterr().out
    assert connection.execute("SELECT COUNT(*) FROM forced_attempts").fetchone()[0] == 1
