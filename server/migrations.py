"""Numbered schema migrations.

``db.APP_SCHEMA`` creates what a *new* database needs. ``CREATE TABLE IF NOT
EXISTS`` never touches an existing table, so every later change to one goes here
as the next numbered step. Steps run once, in order, and are recorded in
``schema_version``; they must also be harmless on a fresh database, where the
schema already has the change.

Add a step at the end. Never edit or renumber one that has shipped.
"""

from __future__ import annotations

import logging
import sqlite3
from collections.abc import Callable

import chess

logger = logging.getLogger(__name__)


def columns(connection: sqlite3.Connection, table: str) -> set[str]:
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def add_columns(
    connection: sqlite3.Connection, table: str, wanted: tuple[tuple[str, str], ...]
) -> None:
    existing = columns(connection, table)
    if not existing:
        return
    for name, declaration in wanted:
        if name not in existing:
            connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {declaration}")


def _accounts_and_insight_stage(connection: sqlite3.Connection) -> None:
    """Everything the pre-numbering ``_migrate_add_columns`` used to add."""

    # SQLite can't ALTER ADD COLUMN with UNIQUE, so email uniqueness is an index
    # (NULLs stay distinct, so the legacy null-email 'default' row is fine).
    add_columns(connection, "users", (
        ("chesscom_username", "TEXT"), ("email", "TEXT"),
        ("password_hash", "TEXT"), ("password_salt", "TEXT"),
    ))
    connection.execute("CREATE UNIQUE INDEX IF NOT EXISTS idx_users_email ON users(email)")
    add_columns(connection, "insight_runs", (
        ("source", "TEXT NOT NULL DEFAULT 'chesscom'"),
        ("stage", "TEXT"), ("stage_detail", "TEXT"),
        ("games_total", "INTEGER DEFAULT 0"),
    ))


def _puzzle_identity(connection: sqlite3.Connection) -> None:
    add_columns(connection, "positions", (("source_id", "TEXT"),))
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_positions_source_id "
        "ON positions(source, source_id) WHERE source_id IS NOT NULL"
    )


def _rated_attempts(connection: sqlite3.Connection) -> None:
    add_columns(connection, "attempts", (("rated", "INTEGER NOT NULL DEFAULT 1"),))
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_attempts_user_position "
        "ON attempts(user_id, position_id)"
    )


def _win_probability_thresholds(connection: sqlite3.Connection) -> None:
    add_columns(connection, "hold_sessions", (("threshold_win", "REAL"),))


def _playouts_from_any_position(connection: sqlite3.Connection) -> None:
    """Let a playout start from a position that is not in the bank."""

    for table in ("playouts", "playout_sessions"):
        row = connection.execute(
            "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = ?", (table,)
        ).fetchone()
        if row is None or "position_id INTEGER NOT NULL" not in row[0]:
            continue
        sql = row[0].replace("position_id INTEGER NOT NULL", "position_id INTEGER")
        names = ", ".join(sorted(columns(connection, table)))
        connection.execute(sql.replace(table, f"{table}_new", 1))
        connection.execute(f"INSERT INTO {table}_new ({names}) SELECT {names} FROM {table}")
        connection.execute(f"DROP TABLE {table}")
        connection.execute(f"ALTER TABLE {table}_new RENAME TO {table}")
    connection.execute("CREATE INDEX IF NOT EXISTS idx_playouts_user ON playouts(user_id)")
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_playout_sessions_user_status "
        "ON playout_sessions(user_id, status)"
    )


def _profile(connection: sqlite3.Connection) -> None:
    add_columns(connection, "users", (
        ("lichess_username", "TEXT"), ("timezone", "TEXT"), ("settings", "TEXT"),
        ("is_dev", "INTEGER NOT NULL DEFAULT 0"),
    ))


def _duel_modes(connection: sqlite3.Connection) -> None:
    for table in ("elo_duels", "eval_duels"):
        add_columns(connection, table, (
            ("mode", "TEXT NOT NULL DEFAULT 'duel'"), ("day", "TEXT"),
            ("started_ts", "REAL"), ("guessed_a_ts", "REAL"), ("guessed_b_ts", "REAL"),
        ))
        connection.execute(
            f"CREATE UNIQUE INDEX IF NOT EXISTS idx_{table}_daily "
            f"ON {table}(player_a, day) WHERE mode = 'daily'"
        )
    add_columns(connection, "eval_positions", (("retired", "INTEGER NOT NULL DEFAULT 0"),))
    # Copied from the import's placeholder 0.00, or written by hand and wrong.
    # Kept for the duels already played on them, never dealt again.
    connection.execute(
        "UPDATE eval_positions SET retired = 1 "
        "WHERE source = 'positions_db' OR source LIKE 'curated%'"
    )


def _review_store(connection: sqlite3.Connection) -> None:
    """Grading version, one-review-per-game view, and exact playing times."""

    from server import when

    add_columns(connection, "reviews", (("grading_version", "INTEGER"),))
    connection.execute(BEST_REVIEWS_VIEW)
    updates = []
    for row in connection.execute("SELECT game_id, pgn, played_at FROM games").fetchall():
        if when.parse(row[2]) is not None:
            continue
        exact = when.played_at({"date": row[2]}, row[1])
        if exact and exact != row[2]:
            updates.append((exact, row[0]))
    connection.executemany("UPDATE games SET played_at = ? WHERE game_id = ?", updates)


def _daily_active_phase(connection: sqlite3.Connection) -> None:
    add_columns(connection, "daily_sessions", (("active_phase", "TEXT"),))
    connection.execute(
        "UPDATE daily_sessions SET active_phase = (SELECT phase FROM daily_phase_runs p "
        "WHERE p.session_id = daily_sessions.id AND p.status = 'active' LIMIT 1) "
        "WHERE active_phase IS NULL"
    )


def _mistake_source(connection: sqlite3.Connection) -> None:
    add_columns(
        connection, "mistake_runs", (("source", "TEXT NOT NULL DEFAULT 'chesscom'"),)
    )


def _insights_over_time(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS insight_history ("
        "run_id TEXT PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), "
        "source TEXT NOT NULL DEFAULT 'chesscom', handle TEXT NOT NULL, "
        "window_days INTEGER NOT NULL, time_class TEXT NOT NULL, "
        "created_at TIMESTAMP, summary TEXT NOT NULL)"
    )
    connection.execute(
        "CREATE INDEX IF NOT EXISTS idx_insight_history_user "
        "ON insight_history(user_id, created_at)"
    )


def _saved_study_plans(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS study_plans ("
        "id INTEGER PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES users(id), "
        "run_id TEXT, status TEXT NOT NULL DEFAULT 'active', "
        "hours_per_week REAL NOT NULL, weeks INTEGER NOT NULL, plan TEXT NOT NULL, "
        "started_at TIMESTAMP NOT NULL, ended_at TIMESTAMP)"
    )
    connection.execute(
        "CREATE UNIQUE INDEX IF NOT EXISTS idx_study_plans_active "
        "ON study_plans(user_id) WHERE status = 'active'"
    )
    connection.execute(
        "CREATE TABLE IF NOT EXISTS study_sessions ("
        "plan_id INTEGER NOT NULL REFERENCES study_plans(id) ON DELETE CASCADE, "
        "week INTEGER NOT NULL, session INTEGER NOT NULL, done_at TIMESTAMP NOT NULL, "
        "PRIMARY KEY (plan_id, week, session))"
    )


def _puzzle_hints(connection: sqlite3.Connection) -> None:
    add_columns(connection, "puzzle_progress", (("hinted", "INTEGER NOT NULL DEFAULT 0"),))


def _unknown_dates(connection: sqlite3.Connection) -> None:
    """PGNs write an unknown date as ``????.??.??``, which sorted above every real one."""

    connection.execute("UPDATE games SET played_at = NULL WHERE played_at LIKE '%?%'")
    connection.execute(
        "UPDATE games SET played_at = REPLACE(played_at, '.', '-') "
        "WHERE played_at LIKE '____.__.__'"
    )


def _daily_plan(connection: sqlite3.Connection) -> None:
    add_columns(connection, "daily_sessions", (
        ("plan", "TEXT"), ("phases_total", "INTEGER NOT NULL DEFAULT 5"),
    ))


def _daily_study(connection: sqlite3.Connection) -> None:
    add_columns(connection, "daily_sessions", (("study", "TEXT"),))


def _rated_reports(connection: sqlite3.Connection) -> None:
    for table in ("insight_runs", "insight_history"):
        add_columns(connection, table, (("rated_only", "INTEGER NOT NULL DEFAULT 0"),))


def _arena_clock(connection: sqlite3.Connection) -> None:
    """A game on the clock: what it began with, what is left, and since when it runs."""

    add_columns(connection, "endgame_sessions", (
        ("clock_seconds", "INTEGER"), ("clock_left", "REAL"), ("clock_since", "REAL"),
    ))
    add_columns(connection, "endgame_results", (
        ("clock_seconds", "INTEGER"), ("clock_left", "REAL"),
    ))


def _own_tactics(connection: sqlite3.Connection) -> None:
    """Which mistakes were tactics, missed or allowed, and what the player studies."""

    add_columns(connection, "mistake_puzzles", (
        ("tactic", "TEXT"), ("threat", "TEXT"), ("standing", "TEXT"),
    ))
    add_columns(connection, "users", (("study_focus", "TEXT"),))


def _even_trades(connection: sqlite3.Connection) -> None:
    """Taking back in an even trade was read as winning a piece. Sort those again."""

    connection.execute(
        "UPDATE mistake_puzzles SET tactic = NULL, threat = NULL, standing = NULL "
        "WHERE tactic = 'allowed'"
    )


def _unusable_rows(connection: sqlite3.Connection) -> None:
    """Free the space of a cache and an index that nothing can use any more."""

    # Saved without the engine's version, so they could be anybody's answers.
    connection.execute("DELETE FROM position_cache WHERE engine_version = 'stockfish'")
    # Themes are searched in the middle of the text, where no index helps.
    connection.execute("DROP INDEX IF EXISTS idx_positions_themes")


#: A game reviewed quickly and then in full has two rows in ``reviews``. Anything
#: that adds games up reads this view, which keeps the deeper one.
BEST_REVIEWS_VIEW = """
CREATE VIEW IF NOT EXISTS best_reviews AS
SELECT * FROM (
    SELECT r.*, ROW_NUMBER() OVER (
        PARTITION BY r.user_id, r.game_id
        ORDER BY (r.depth_tier = 'full') DESC, r.created_at DESC
    ) AS tier_rank
    FROM reviews r WHERE r.status = 'complete'
) WHERE tier_rank = 1
"""


def _repertoire_links(connection: sqlite3.Connection) -> None:
    """Each repertoire move remembers the position it leads to."""

    add_columns(connection, "opening_edges", (("child_key", "TEXT"),))
    if "child_key" not in columns(connection, "opening_edges"):
        return
    for row in connection.execute(
        "SELECT e.id, e.uci, n.fen FROM opening_edges e "
        "JOIN opening_nodes n ON n.id = e.node_id WHERE e.child_key IS NULL"
    ).fetchall():
        try:
            board = chess.Board(row[2])
            board.push_uci(row[1])
        except ValueError:
            continue
        connection.execute(
            "UPDATE opening_edges SET child_key = ? WHERE id = ?", (board.epd(), row[0])
        )


def _training_results(connection: sqlite3.Connection) -> None:
    add_columns(connection, "attempts", (("solved", "INTEGER"), ("win_loss", "REAL")))
    add_columns(connection, "practice_cards", (("muted", "INTEGER NOT NULL DEFAULT 0"),))


def _answer_sources(connection: sqlite3.Connection) -> None:
    """Say where each practice answer came from, for old ones only where it is certain."""

    add_columns(connection, "practice_reviews", (("source", "TEXT"),))
    # Misses saved by the feed and by a review have no move. A repertoire move may
    # have been played in a synced game, so those stay unknown.
    connection.execute(
        "UPDATE practice_reviews SET source = 'practice' WHERE source IS NULL "
        "AND move IS NOT NULL AND card_id IN "
        "(SELECT id FROM practice_cards WHERE kind != 'repertoire')"
    )
    # Removing a card from Practice used to retire it as well, which also took a
    # repertoire move out of the Openings drill.
    connection.execute("UPDATE practice_cards SET retired = 0 WHERE muted = 1")


def _ideas(connection: sqlite3.Connection) -> None:
    """Name mistakes by idea, and let their cards ask for the whole line that wins."""

    from server.ideas import lesson_line

    add_columns(connection, "mistake_puzzles", (("idea", "TEXT"),))
    for card_id, fen, line, solution in connection.execute(
        "SELECT c.id, c.fen, c.line, m.solution_moves FROM practice_cards c "
        "JOIN mistake_puzzles m ON c.ref = CAST(m.id AS TEXT) AND c.user_id = m.user_id "
        "WHERE c.kind = 'mistake' AND m.solution_moves IS NOT NULL"
    ).fetchall():
        try:
            asked = lesson_line(fen, solution.split())
        except ValueError:
            continue
        # Only ever longer: the first move stays what the player already learned.
        if len(asked) > 1 and asked[0] == line:
            connection.execute(
                "UPDATE practice_cards SET line = ?, step = 0 WHERE id = ?", (" ".join(asked), card_id)
            )


def _one_session(connection: sqlite3.Connection) -> None:
    add_columns(connection, "mistake_puzzles", (
        ("reach_rating", "INTEGER"), ("reach_now", "REAL"), ("reach_next", "REAL"),
    ))
    add_columns(connection, "daily_sessions", (("minutes", "INTEGER"), ("focus", "TEXT")))


MIGRATIONS: tuple[tuple[int, str, Callable[[sqlite3.Connection], None]], ...] = (
    (1, "accounts and insight stages", _accounts_and_insight_stage),
    (2, "stable puzzle ids", _puzzle_identity),
    (3, "rated and unrated attempts", _rated_attempts),
    (4, "win probability thresholds for hold modes", _win_probability_thresholds),
    (5, "playouts from any position", _playouts_from_any_position),
    (6, "profile fields", _profile),
    (7, "duel modes and retired eval positions", _duel_modes),
    (8, "one review per game, graded by version, with exact times", _review_store),
    (9, "running daily phase kept apart from its status", _daily_active_phase),
    (10, "mistake scans from either site", _mistake_source),
    (11, "numbers kept from every report", _insights_over_time),
    (12, "saved study plans", _saved_study_plans),
    (13, "puzzle hints", _puzzle_hints),
    (14, "unknown game dates", _unknown_dates),
    (15, "chosen daily phases", _daily_plan),
    (16, "engine cache by version", _unusable_rows),
    (17, "where each repertoire move leads", _repertoire_links),
    (18, "daily sessions from the study plan", _daily_study),
    (19, "reports on rated games only", _rated_reports),
    (20, "arena games on the clock", _arena_clock),
    (21, "own tactics and study focus", _own_tactics),
    (22, "even trades are not tactics", _even_trades),
    (23, "saved puzzle decisions and practice removals", _training_results),
    (24, "where practice answers come from", _answer_sources),
    (25, "ideas behind mistakes, and cards that ask for the whole line", _ideas),
    (26, "one session a day with a focus", _one_session),
)


def migrate(connection: sqlite3.Connection) -> None:
    connection.execute(
        "CREATE TABLE IF NOT EXISTS schema_version ("
        "version INTEGER PRIMARY KEY, name TEXT NOT NULL, "
        "applied_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP)"
    )
    done = {int(row[0]) for row in connection.execute("SELECT version FROM schema_version")}
    connection.commit()
    pending = [step for step in MIGRATIONS if step[0] not in done]
    if not pending:
        return
    # Rebuilding a table that others reference needs foreign keys off, which
    # SQLite only allows outside a transaction.
    enforced = connection.execute("PRAGMA foreign_keys").fetchone()[0]
    connection.execute("PRAGMA foreign_keys = OFF")
    try:
        for version, name, step in pending:
            with connection:
                connection.execute("BEGIN")
                step(connection)
                connection.execute(
                    "INSERT INTO schema_version (version, name) VALUES (?, ?)", (version, name)
                )
            logger.info("applied schema migration %s: %s", version, name)
    finally:
        connection.execute(f"PRAGMA foreign_keys = {'ON' if enforced else 'OFF'}")


__all__ = ["MIGRATIONS", "add_columns", "columns", "migrate"]
