"""SQLite schema and connections for the FastAPI app.

``APP_SCHEMA`` is what a new database gets. Changes to a table that already
exists somewhere go in :mod:`server.migrations` as a numbered step as well.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from pathlib import Path

from pipeline.import_puzzles import ensure_positions_schema
from server.migrations import migrate


# Anchored to the repo root so the server works regardless of the CWD uvicorn
# was started from.
_REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DB_PATH = _REPO_ROOT / "data" / "trainer.db"
SINGLETON_USERNAME = "default"

APP_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    rating INTEGER DEFAULT 1500,
    selected_openings TEXT,
    chesscom_username TEXT,
    email TEXT UNIQUE,
    password_hash TEXT,
    password_salt TEXT,
    lichess_username TEXT,
    timezone TEXT,
    settings TEXT,
    study_focus TEXT,                        -- how much of each part the study plan gets
    is_dev INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS attempts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    position_id INTEGER NOT NULL,
    user_move TEXT NOT NULL,
    eval_loss REAL NOT NULL,
    solved INTEGER,
    win_loss REAL,
    grade TEXT NOT NULL,
    user_rating_before INTEGER NOT NULL,
    user_rating_after INTEGER NOT NULL,
    rated INTEGER NOT NULL DEFAULT 1,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (position_id) REFERENCES positions(id)
);
CREATE INDEX IF NOT EXISTS idx_attempts_user ON attempts(user_id);

-- Which move of a multi-move puzzle this player is allowed to answer next. The
-- client sends a step too, but trusting it let a request jump to the last move.
CREATE TABLE IF NOT EXISTS puzzle_progress (
    user_id INTEGER NOT NULL,
    position_id INTEGER NOT NULL,
    step INTEGER NOT NULL,
    PRIMARY KEY (user_id, position_id),
    FOREIGN KEY (user_id) REFERENCES users(id)
);

-- Glicko-2, one row per kind of puzzle (tactical | quiet).
CREATE TABLE IF NOT EXISTS puzzle_ratings (
    user_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    rating REAL NOT NULL,
    rd REAL NOT NULL,
    volatility REAL NOT NULL,
    games INTEGER NOT NULL DEFAULT 0,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, kind),
    FOREIGN KEY (user_id) REFERENCES users(id)
);

CREATE TABLE IF NOT EXISTS playouts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    position_id INTEGER,
    maia_rating INTEGER NOT NULL,
    result TEXT NOT NULL,
    pgn TEXT NOT NULL,
    engine TEXT NOT NULL DEFAULT 'maia',
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (position_id) REFERENCES positions(id)
);
CREATE INDEX IF NOT EXISTS idx_playouts_user ON playouts(user_id);

CREATE TABLE IF NOT EXISTS playout_sessions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    position_id INTEGER,
    maia_rating INTEGER NOT NULL,
    user_color TEXT NOT NULL,
    engine TEXT NOT NULL,
    fen TEXT NOT NULL,
    initial_fen TEXT NOT NULL,
    move_list TEXT NOT NULL DEFAULT '[]',
    eval_streak INTEGER NOT NULL DEFAULT 0,
    streak_losing_side TEXT,
    status TEXT NOT NULL DEFAULT 'active',
    result TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (position_id) REFERENCES positions(id)
);
CREATE INDEX IF NOT EXISTS idx_playout_sessions_user_status
    ON playout_sessions(user_id, status);

CREATE TABLE IF NOT EXISTS position_evals (
    position_id INTEGER PRIMARY KEY,
    eval_cp INTEGER NOT NULL,
    depth INTEGER NOT NULL,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (position_id) REFERENCES positions(id)
);

CREATE TABLE IF NOT EXISTS hold_sessions (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    mode TEXT NOT NULL,
    position_id INTEGER NOT NULL,
    user_color TEXT NOT NULL,
    maia_rating INTEGER NOT NULL,
    engine TEXT NOT NULL DEFAULT 'stockfish',
    fen TEXT NOT NULL,
    initial_fen TEXT NOT NULL,
    move_list TEXT NOT NULL DEFAULT '[]',
    target_moves INTEGER NOT NULL,
    threshold_cp INTEGER NOT NULL,
    threshold_win REAL,
    baseline_eval_cp INTEGER NOT NULL,
    moves_survived INTEGER NOT NULL DEFAULT 0,
    min_eval_cp INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    detail TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (position_id) REFERENCES positions(id)
);
CREATE INDEX IF NOT EXISTS idx_hold_sessions_user_status
    ON hold_sessions(user_id, mode, status);

CREATE TABLE IF NOT EXISTS hold_results (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    mode TEXT NOT NULL,
    position_id INTEGER NOT NULL,
    target_moves INTEGER NOT NULL,
    threshold_cp INTEGER NOT NULL,
    moves_survived INTEGER NOT NULL,
    passed INTEGER NOT NULL,
    detail TEXT,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (position_id) REFERENCES positions(id)
);
CREATE INDEX IF NOT EXISTS idx_hold_results_user_mode
    ON hold_results(user_id, mode, id);

CREATE TABLE IF NOT EXISTS guess_attempts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    position_id INTEGER,
    fen TEXT NOT NULL,
    guessed_eval_cp INTEGER NOT NULL,
    actual_eval_cp INTEGER NOT NULL,
    guessed_sharpness REAL NOT NULL,
    actual_sharpness REAL NOT NULL,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_guess_attempts_user ON guess_attempts(user_id, id);

CREATE TABLE IF NOT EXISTS forced_attempts (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    position_id INTEGER NOT NULL,
    user_line TEXT NOT NULL,
    expected_line TEXT NOT NULL,
    matched_plies INTEGER NOT NULL,
    total_plies INTEGER NOT NULL,
    passed INTEGER NOT NULL,
    timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (position_id) REFERENCES positions(id)
);
CREATE INDEX IF NOT EXISTS idx_forced_attempts_user ON forced_attempts(user_id, id);

-- "Your Mistakes": personalized puzzles mined from the user's own Chess.com games.
CREATE TABLE IF NOT EXISTS mistake_runs (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    chesscom_user TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'chesscom',
    since_date TEXT NOT NULL,
    games_scanned INTEGER NOT NULL DEFAULT 0,
    games_eligible INTEGER NOT NULL DEFAULT 0,
    puzzles_created INTEGER NOT NULL DEFAULT 0,
    status TEXT NOT NULL DEFAULT 'running',
    detail TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_mistake_runs_user ON mistake_runs(user_id, id);

CREATE TABLE IF NOT EXISTS mistake_puzzles (
    id INTEGER PRIMARY KEY,
    user_id INTEGER NOT NULL,
    run_id INTEGER NOT NULL,
    bucket TEXT NOT NULL,                    -- 'missed_win' | 'blunder'
    fen TEXT NOT NULL,
    side_to_move TEXT NOT NULL,
    user_color TEXT NOT NULL,
    best_move TEXT NOT NULL,                 -- UCI
    solution_moves TEXT,                     -- space-joined UCI PV
    user_actual_move TEXT NOT NULL,          -- UCI
    eval_before_cp INTEGER NOT NULL,         -- all evals user-POV
    eval_best_cp INTEGER NOT NULL,
    eval_played_cp INTEGER NOT NULL,
    second_best_gap_cp INTEGER,              -- Bucket A only
    volatility REAL,
    maia1900_p_solution REAL,                -- nullable (approx gate stores rank instead)
    maia_solution_rank INTEGER,
    maia_best_in_top3 INTEGER,
    clock_seconds REAL,
    ply_number INTEGER NOT NULL,
    game_url TEXT,
    game_id TEXT,                            -- end_time/url slug, dedupe key
    game_date TEXT,
    time_class TEXT,
    opponent TEXT,
    caption TEXT,
    tactic TEXT,                             -- allowed|missed|other; null until sorted
    threat TEXT,                             -- the opponent's answer, UCI, when allowed
    standing TEXT,                           -- the same threat before the move; '' for none
    idea TEXT,                               -- key of ideas.IDEAS; '' for none, null until named
    reach_rating INTEGER,                    -- the rating the next two were asked for
    reach_now REAL,                          -- how often players of that rating find best_move
    reach_next REAL,                         -- and players 200 points above it
    solved INTEGER NOT NULL DEFAULT 0,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (run_id) REFERENCES mistake_runs(id)
);
CREATE INDEX IF NOT EXISTS idx_mistake_puzzles_user
    ON mistake_puzzles(user_id, solved, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_mistake_puzzles_dedupe
    ON mistake_puzzles(user_id, fen, user_actual_move);

-- Accounts: login sessions (opaque token in an httpOnly cookie).
CREATE TABLE IF NOT EXISTS sessions (
    token TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    expires_at TEXT NOT NULL,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_sessions_user ON sessions(user_id);

-- Per-user saved analyzed games (the vol "Library", moved off browser IndexedDB).
CREATE TABLE IF NOT EXISTS vol_games (
    id TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL,
    imported_at INTEGER,
    source_name TEXT,
    pgn TEXT,
    metadata_json TEXT,
    report_json TEXT,
    derived_stats_json TEXT,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_vol_games_user ON vol_games(user_id, imported_at);

-- Guess the Elo Duels: a pool of games generated at a hidden true rating.
CREATE TABLE IF NOT EXISTS elo_games (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    true_elo INTEGER NOT NULL,
    pgn TEXT NOT NULL,
    plies INTEGER NOT NULL,
    source TEXT NOT NULL DEFAULT 'maia2_selfplay',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_elo_games_elo ON elo_games(true_elo);

-- One head-to-head duel: two players guess the same game's rating; closest wins.
-- player_b is NULL for a bot opponent (bot_guess then holds its guess).
CREATE TABLE IF NOT EXISTS elo_duels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    game_id INTEGER NOT NULL,
    true_elo INTEGER NOT NULL,
    player_a INTEGER NOT NULL,
    player_b INTEGER,
    is_bot INTEGER NOT NULL DEFAULT 0,
    guess_a INTEGER,
    guess_b INTEGER,
    deadline_ts INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    winner TEXT,
    mode TEXT NOT NULL DEFAULT 'duel',       -- duel | solo | daily
    day TEXT,
    started_ts REAL,
    guessed_a_ts REAL,
    guessed_b_ts REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (game_id) REFERENCES elo_games(id),
    FOREIGN KEY (player_a) REFERENCES users(id),
    FOREIGN KEY (player_b) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_elo_duels_players ON elo_duels(player_a, player_b, status);

-- Waiting room of both guessing duels. last_seen moves with every poll.
CREATE TABLE IF NOT EXISTS duel_queue (
    kind TEXT NOT NULL,
    user_id INTEGER NOT NULL,
    since REAL NOT NULL,
    last_seen REAL NOT NULL,
    PRIMARY KEY (kind, user_id),
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE TABLE IF NOT EXISTS duel_daily (
    kind TEXT NOT NULL,
    day TEXT NOT NULL,
    item_id INTEGER NOT NULL,
    PRIMARY KEY (kind, day)
);

-- Guess the Eval Duels: engine evaluations in centipawns from White's side.
CREATE TABLE IF NOT EXISTS eval_positions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    fen TEXT NOT NULL,
    true_eval_cp INTEGER NOT NULL,
    fen_san_history TEXT,
    source TEXT NOT NULL DEFAULT 'measured',
    retired INTEGER NOT NULL DEFAULT 0,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

-- One head-to-head eval duel: two players guess the position's eval within 1 minute; closest wins.
CREATE TABLE IF NOT EXISTS eval_duels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    position_id INTEGER NOT NULL,
    true_eval_cp INTEGER NOT NULL,
    player_a INTEGER NOT NULL,
    player_b INTEGER,
    is_bot INTEGER NOT NULL DEFAULT 0,
    guess_a INTEGER,
    guess_b INTEGER,
    deadline_ts INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'active',
    winner TEXT,
    mode TEXT NOT NULL DEFAULT 'duel',
    day TEXT,
    started_ts REAL,
    guessed_a_ts REAL,
    guessed_b_ts REAL,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (position_id) REFERENCES eval_positions(id),
    FOREIGN KEY (player_a) REFERENCES users(id),
    FOREIGN KEY (player_b) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_eval_duels_players ON eval_duels(player_a, player_b, status);

-- Insights / Game Review persistence (normalized for aggregation).
CREATE TABLE IF NOT EXISTS games (
    game_id        TEXT PRIMARY KEY,
    source         TEXT NOT NULL,
    pgn            TEXT NOT NULL,
    white_name     TEXT,
    black_name     TEXT,
    white_rating   INTEGER,
    black_rating   INTEGER,
    result         TEXT,
    time_class     TEXT,
    time_control   TEXT,
    eco            TEXT,
    opening_name   TEXT,
    played_at      TEXT,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS reviews (
    review_id          TEXT PRIMARY KEY,
    user_id            INTEGER NOT NULL,
    game_id            TEXT NOT NULL REFERENCES games(game_id),
    user_color         TEXT NOT NULL,
    user_rating        INTEGER,
    depth_tier         TEXT NOT NULL,
    status             TEXT NOT NULL,
    progress           REAL DEFAULT 0,
    engine_version     TEXT,
    maia_version       TEXT,
    constants_version  TEXT,
    grading_version    INTEGER,
    nodes              INTEGER,
    accuracy           REAL,
    fixable_loss       REAL,
    total_loss         REAL,
    loss_type          TEXT,
    detail_json        TEXT,
    created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, game_id, depth_tier),
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_reviews_user ON reviews(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS review_moves (
    review_id      TEXT NOT NULL REFERENCES reviews(review_id) ON DELETE CASCADE,
    ply            INTEGER NOT NULL,
    san            TEXT NOT NULL,
    is_user_move   INTEGER NOT NULL,
    phase          TEXT NOT NULL,
    is_book        INTEGER DEFAULT 0,
    classification TEXT,
    win_prob       REAL,
    delta_w        REAL,
    volatility     REAL,
    findability    INTEGER,
    findability_personal REAL,
    r_find         INTEGER,
    time_spent     REAL,
    clock_remaining REAL,
    tactic_tags    TEXT,
    detail         TEXT,
    PRIMARY KEY (review_id, ply)
);
CREATE INDEX IF NOT EXISTS idx_review_moves_agg
    ON review_moves(review_id, is_user_move, phase, classification);

CREATE TABLE IF NOT EXISTS insight_runs (
    run_id          TEXT PRIMARY KEY,
    user_id         INTEGER NOT NULL,
    chesscom_handle TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'chesscom',
    window_days     INTEGER NOT NULL,
    time_class      TEXT NOT NULL,
    rated_only      INTEGER NOT NULL DEFAULT 0,
    games_analyzed  INTEGER DEFAULT 0,
    games_capped    INTEGER DEFAULT 0,
    status          TEXT NOT NULL,
    progress        REAL DEFAULT 0,
    -- Narration for the generation animation: which phase of the run is live,
    -- a human-readable line about it, and the denominator progress is against.
    stage           TEXT,
    stage_detail    TEXT,
    games_total     INTEGER DEFAULT 0,
    metrics         TEXT,
    detail          TEXT,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_insight_runs_user ON insight_runs(user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS insight_run_games (
    run_id   TEXT NOT NULL REFERENCES insight_runs(run_id) ON DELETE CASCADE,
    game_id  TEXT NOT NULL REFERENCES games(game_id),
    PRIMARY KEY (run_id, game_id)
);

-- C.5: instructive positions flagged from an insights run for practice.
CREATE TABLE IF NOT EXISTS insight_flags (
    run_id       TEXT NOT NULL REFERENCES insight_runs(run_id) ON DELETE CASCADE,
    game_id      TEXT NOT NULL,
    review_id    TEXT NOT NULL,
    ply          INTEGER NOT NULL,
    fen          TEXT,
    side_to_move TEXT,
    move_uci     TEXT,
    best_uci     TEXT,
    san          TEXT,
    delta_w      REAL,
    findability  INTEGER,
    volatility   REAL,
    needs_full   INTEGER NOT NULL DEFAULT 0,
    puzzle_id    INTEGER,
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (run_id, game_id, ply)
);
CREATE INDEX IF NOT EXISTS idx_insight_flags_run ON insight_flags(run_id, delta_w DESC);

-- Endgame Arena: mined endgame positions played out against Maia. The bucket
-- (drawn / winning / losing) is snapshotted at start because it decides both
-- the opponent's level and how the finished game is graded, and the live eval
-- moves as soon as the first move is played.
CREATE TABLE IF NOT EXISTS endgame_sessions (
    id             INTEGER PRIMARY KEY,
    user_id        INTEGER NOT NULL,
    bucket         TEXT NOT NULL,
    source         TEXT NOT NULL,
    source_ref     TEXT,
    user_color     TEXT NOT NULL,
    maia_rating    INTEGER NOT NULL,
    user_rating    INTEGER,
    start_eval_cp  INTEGER,
    initial_fen    TEXT NOT NULL,
    fen            TEXT NOT NULL,
    move_list      TEXT NOT NULL DEFAULT '[]',
    draw_offers    INTEGER NOT NULL DEFAULT 0,
    takebacks      INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'active',
    result         TEXT,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    clock_seconds  INTEGER,
    clock_left     REAL,
    clock_since    REAL,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_endgame_sessions_user
    ON endgame_sessions(user_id, status);

CREATE TABLE IF NOT EXISTS endgame_results (
    id             INTEGER PRIMARY KEY,
    user_id        INTEGER NOT NULL,
    session_id     INTEGER NOT NULL,
    bucket         TEXT NOT NULL,
    source         TEXT NOT NULL,
    maia_rating    INTEGER NOT NULL,
    user_color     TEXT NOT NULL,
    start_eval_cp  INTEGER,
    end_eval_cp    INTEGER,
    result         TEXT NOT NULL,
    outcome        TEXT NOT NULL,
    passed         INTEGER NOT NULL,
    plies          INTEGER NOT NULL DEFAULT 0,
    takebacks      INTEGER NOT NULL DEFAULT 0,
    initial_fen    TEXT NOT NULL,
    pgn            TEXT,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    clock_seconds  INTEGER,
    clock_left     REAL,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (session_id) REFERENCES endgame_sessions(id)
);
CREATE INDEX IF NOT EXISTS idx_endgame_results_user
    ON endgame_results(user_id, bucket, id);

-- Dev tab: manual calibration labels over stored review positions. One row per
-- (user, review, ply); both label columns are nullable so volatility and
-- findability can be judged independently. The scores are snapshotted at
-- labelling time so a later refit can't silently reinterpret the verdict.
CREATE TABLE IF NOT EXISTS dev_labels (
    id                 INTEGER PRIMARY KEY,
    user_id            INTEGER NOT NULL,
    review_id          TEXT NOT NULL,
    ply                INTEGER NOT NULL,
    fen                TEXT,
    move_uci           TEXT,
    best_uci           TEXT,
    volatility         REAL,
    findability        INTEGER,
    volatility_label   TEXT,
    findability_label  TEXT,
    note               TEXT,
    constants_version  TEXT,
    created_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at         TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, review_id, ply),
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_dev_labels_user ON dev_labels(user_id, updated_at DESC);

-- One session per user per *local* day (server/today.py), and what it asked in
-- session_items. ``seconds_total`` is kept on the row because the calendar reads
-- a month of days at a time. Days before there were sessions had timed phases:
-- ``phases_*``, ``plan``, ``study`` and ``daily_phase_runs`` are theirs.
CREATE TABLE IF NOT EXISTS daily_sessions (
    id             INTEGER PRIMARY KEY,
    user_id        INTEGER NOT NULL,
    day            TEXT NOT NULL,              -- the player's local YYYY-MM-DD
    phases_done    INTEGER NOT NULL DEFAULT 0,
    seconds_total  INTEGER NOT NULL DEFAULT 0,
    active_phase   TEXT,                       -- whose clock is running
    plan           TEXT,                       -- JSON phase keys; NULL is all of them
    phases_total   INTEGER NOT NULL DEFAULT 5, -- how many of them that day had
    study          TEXT,                       -- of older days: the study-plan session it was
    minutes        INTEGER,                    -- how long the session is meant to be; NULL before there were any
    focus          TEXT,                       -- the skill half of it goes to (server/chooser.py)
    started_at     TIMESTAMP,
    completed_at   TIMESTAMP,
    created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, day),
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_daily_sessions_user ON daily_sessions(user_id, day);

CREATE TABLE IF NOT EXISTS session_items (
    id          INTEGER PRIMARY KEY,
    session_id  INTEGER NOT NULL REFERENCES daily_sessions(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    part        TEXT NOT NULL,               -- look|focus|mixed
    kind        TEXT NOT NULL,               -- look|lesson|card|new|twin|think
    ref         TEXT NOT NULL,               -- a game, a lesson, or a row of the table for that kind
    skill       TEXT,
    seconds     INTEGER NOT NULL DEFAULT 0,
    correct     INTEGER,                     -- null until answered, and when it was skipped
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    done_at     TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_session_items ON session_items(session_id, id);

-- What half of the practice goes to, for two weeks at a time (server/chooser.py).
CREATE TABLE IF NOT EXISTS focuses (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    skill       TEXT NOT NULL,
    chosen_by   TEXT NOT NULL,               -- games|goal|start|player
    why         TEXT NOT NULL,               -- JSON: the numbers it was chosen on
    started_at  TEXT NOT NULL,
    ended_at    TEXT
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_focuses_active ON focuses(user_id) WHERE ended_at IS NULL;

-- The first answer to every board the player had never seen, by skill. It is the
-- only answer that says something about a skill rather than about memory.
CREATE TABLE IF NOT EXISTS first_tries (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    skill       TEXT NOT NULL,               -- key of skills.SKILLS
    source      TEXT NOT NULL,               -- one of server/tries.py:SOURCES
    board       TEXT NOT NULL,               -- pieces, side to move and castling
    rating      INTEGER,
    correct     INTEGER NOT NULL,
    seconds     REAL,
    answered_at TEXT NOT NULL,
    UNIQUE (user_id, board)
);

-- Automatic game sync, one row per linked account (server/game_sync.py).
CREATE TABLE IF NOT EXISTS sync_state (
    user_id         INTEGER NOT NULL,
    source          TEXT NOT NULL,             -- chesscom|lichess
    handle          TEXT NOT NULL,
    status          TEXT NOT NULL DEFAULT 'idle',
    detail          TEXT,
    done            INTEGER NOT NULL DEFAULT 0,
    total           INTEGER NOT NULL DEFAULT 0,
    new_games       INTEGER NOT NULL DEFAULT 0,
    last_synced_at  TEXT,
    PRIMARY KEY (user_id, source),
    FOREIGN KEY (user_id) REFERENCES users(id)
);

-- Games a sync could not review. They are tried again a few times on their own,
-- so that one bad game does not hold the sync date back.
CREATE TABLE IF NOT EXISTS sync_failures (
    user_id   INTEGER NOT NULL REFERENCES users(id),
    source    TEXT NOT NULL,
    game_id   TEXT NOT NULL,
    pgn       TEXT NOT NULL,
    meta      TEXT NOT NULL,
    tries     INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (user_id, source, game_id)
);

-- The shared practice queue (server/practice.py). `ref` names the thing the card
-- came from within its kind, so the same mistake or position is one card.
CREATE TABLE IF NOT EXISTS practice_cards (
    id            INTEGER PRIMARY KEY,
    user_id       INTEGER NOT NULL,
    kind          TEXT NOT NULL,               -- puzzle|mistake|repertoire|review
    ref           TEXT NOT NULL,
    fen           TEXT NOT NULL,
    line          TEXT NOT NULL,               -- space-joined UCI, player's move first
    accepted      TEXT NOT NULL DEFAULT '',    -- other first moves that count
    title         TEXT NOT NULL DEFAULT '',
    note          TEXT NOT NULL DEFAULT '',
    muted         INTEGER NOT NULL DEFAULT 0,  -- removed from Practice by the player
    from_book     INTEGER NOT NULL DEFAULT 0,  -- chosen in the Build tab
    step          INTEGER NOT NULL DEFAULT 0,
    stability     REAL,
    difficulty    REAL,
    reps          INTEGER NOT NULL DEFAULT 0,
    lapses        INTEGER NOT NULL DEFAULT 0,
    last_at       TEXT,                        -- null until first answered
    last_correct  INTEGER,
    due_at        TEXT NOT NULL,
    skipped       INTEGER NOT NULL DEFAULT 0,
    retired       INTEGER NOT NULL DEFAULT 0,  -- no longer in the repertoire
    created_at    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, kind, ref),
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_practice_due ON practice_cards(user_id, retired, due_at);

-- A link anyone can open, to read a player's review of one game and nothing
-- else. It belongs to the game, because a full review replaces the quick one.
CREATE TABLE IF NOT EXISTS shared_games (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    game_id     TEXT NOT NULL REFERENCES games(game_id),
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (user_id, game_id)
);

-- Every answer, because that is what refitting the schedule would need.
CREATE TABLE IF NOT EXISTS practice_reviews (
    id            INTEGER PRIMARY KEY,
    card_id       INTEGER NOT NULL,
    user_id       INTEGER NOT NULL,
    remembered    INTEGER NOT NULL,
    move          TEXT,
    elapsed_days  REAL NOT NULL,
    answered_at   TEXT NOT NULL,
    source        TEXT,                        -- practice|feed|review|game; null: not known
    FOREIGN KEY (card_id) REFERENCES practice_cards(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_practice_reviews ON practice_reviews(user_id, answered_at);

-- A new position: with the idea of a mistake the player remembered, or chosen by
-- a session (server/followups.py). Kept unanswered ones too: they have been seen.
CREATE TABLE IF NOT EXISTS idea_followups (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    card_id     INTEGER NOT NULL,            -- the card that was remembered; 0 for a session's own
    idea        TEXT NOT NULL,               -- '' when the board has none to name
    against     INTEGER NOT NULL,            -- 1: seen from the side it happens to
    source      TEXT NOT NULL,               -- bank|bundled
    ref         TEXT NOT NULL,               -- positions.id, or "lichess:" and the puzzle
    fen         TEXT NOT NULL,
    line        TEXT NOT NULL,
    last_move   TEXT,
    rating      INTEGER,
    step        INTEGER NOT NULL DEFAULT 0,
    solved      INTEGER,                     -- null until answered
    move        TEXT,
    created_at  TEXT NOT NULL,
    answered_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_idea_followups ON idea_followups(user_id, idea, created_at);

-- "Is this safe?": questions made from the player's games, and the answers.
-- ``ref`` is "game:ply", or "bank:position:move" for one made from a puzzle.
CREATE TABLE IF NOT EXISTS safe_moves (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    ref        TEXT NOT NULL,
    game_id    TEXT,
    ply        INTEGER,
    mine       INTEGER,
    fen        TEXT NOT NULL,
    move       TEXT NOT NULL,
    reply      TEXT NOT NULL DEFAULT '',
    safe       INTEGER NOT NULL,
    UNIQUE (user_id, ref)
);
CREATE TABLE IF NOT EXISTS safe_games (
    user_id    INTEGER NOT NULL REFERENCES users(id),
    game_id    TEXT NOT NULL,
    PRIMARY KEY (user_id, game_id)
);
CREATE TABLE IF NOT EXISTS safe_answers (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL REFERENCES users(id),
    safe_move_id INTEGER NOT NULL REFERENCES safe_moves(id) ON DELETE CASCADE,
    said_safe    INTEGER NOT NULL,
    correct      INTEGER NOT NULL,
    proved       INTEGER,
    seconds      REAL,
    answered_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_safe_answers ON safe_answers(user_id, id);
CREATE INDEX IF NOT EXISTS idx_safe_answers_move ON safe_answers(safe_move_id);

-- Twins (server/twins.py): one move on two boards that differ by the other side's
-- last move. It wins after ``works_last`` and loses after ``fails_last``. ``ref`` is
-- "game:ply", or "lichess:" and the puzzle. Lines are UCI and begin with ``move``.
CREATE TABLE IF NOT EXISTS twins (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    ref        TEXT NOT NULL,
    game_id    TEXT,
    ply        INTEGER,
    mine       INTEGER,                      -- whether the player had the tactic
    rating     INTEGER,
    before_fen TEXT NOT NULL,
    move       TEXT NOT NULL,
    works_last TEXT NOT NULL,
    works_fen  TEXT NOT NULL,
    works_line TEXT NOT NULL,
    fails_last TEXT NOT NULL,
    fails_fen  TEXT NOT NULL,
    fails_line TEXT NOT NULL,
    replies    TEXT NOT NULL,                -- the answers that refute it
    side       TEXT,                         -- works|fails: the board asked about; null: not yet
    UNIQUE (user_id, ref)
);
CREATE TABLE IF NOT EXISTS twin_games (
    user_id    INTEGER NOT NULL REFERENCES users(id),
    game_id    TEXT NOT NULL,
    PRIMARY KEY (user_id, game_id)
);
CREATE TABLE IF NOT EXISTS twin_answers (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    twin_id     INTEGER NOT NULL REFERENCES twins(id) ON DELETE CASCADE,
    side        TEXT NOT NULL,
    said_works  INTEGER NOT NULL,
    correct     INTEGER NOT NULL,
    asks_proof  INTEGER NOT NULL,
    proved      INTEGER,                     -- null: not asked, or not given yet
    seconds     REAL,
    first       INTEGER NOT NULL,            -- 1 for the first answer to this pair
    answered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_twin_answers ON twin_answers(user_id, id);
CREATE INDEX IF NOT EXISTS idx_twin_answers_twin ON twin_answers(twin_id, id);

-- Show your thinking (server/thinking.py): one row for every board shown.
CREATE TABLE IF NOT EXISTS thinking (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    ref         TEXT NOT NULL,               -- a board of thinking_positions.json
    kind        TEXT NOT NULL,               -- found|allowed|quiet
    fen         TEXT NOT NULL,
    listed      TEXT,                        -- the moves the player looked at, UCI
    chosen      TEXT,
    reply       TEXT,                        -- the answer they expected
    sure        TEXT,                        -- guess|likely|sure
    right       INTEGER,                     -- null until answered
    on_list     INTEGER,                     -- whether a right move was listed
    expected    INTEGER,                     -- null: no single answer had to be expected
    cause       TEXT,                        -- unseen|reply|judged; null without a mistake
    seconds     REAL,
    answered_at TIMESTAMP,
    UNIQUE (user_id, ref)
);

-- Preserve the first answer and the date used to group later games.
CREATE TABLE IF NOT EXISTS safety_checks (
    user_id INTEGER NOT NULL REFERENCES users(id),
    example TEXT NOT NULL,
    correct INTEGER NOT NULL,
    answered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (user_id, example)
);

-- The look back after a game: which moments, whether the better move was found
-- at the first try, and what the player says happened.
CREATE TABLE IF NOT EXISTS debriefs (
    user_id     INTEGER NOT NULL REFERENCES users(id),
    game_id     TEXT NOT NULL,
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP,
    PRIMARY KEY (user_id, game_id)
);
CREATE TABLE IF NOT EXISTS debrief_moments (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    game_id     TEXT NOT NULL,
    ply         INTEGER NOT NULL,
    loss        REAL NOT NULL,
    found       INTEGER,
    shown       INTEGER NOT NULL DEFAULT 0,
    reason      TEXT,
    answered_at TIMESTAMP,
    UNIQUE (user_id, game_id, ply)
);

-- The pawn structure of a game (``core/structures.py``); NULL when it has none.
CREATE TABLE IF NOT EXISTS game_structures (
    game_id   TEXT PRIMARY KEY,
    structure TEXT,
    owner     TEXT,
    ply       INTEGER,
    version   INTEGER NOT NULL
);
-- The rule a player keeps for some games (server/rules.py), one at a time.
CREATE TABLE IF NOT EXISTS rules (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    rule       TEXT NOT NULL,                -- key of core/rules.py:RULES
    games      INTEGER NOT NULL,             -- how many it stays before it is judged
    started_at TEXT NOT NULL,
    ended_at   TEXT,
    result     TEXT                          -- JSON, written when it ends
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_rules_active ON rules(user_id) WHERE ended_at IS NULL;
-- How often the moment of each rule came up in a reviewed game, and how it went.
-- ``stamp`` changes when the review does.
CREATE TABLE IF NOT EXISTS rule_facts (
    review_id TEXT PRIMARY KEY REFERENCES reviews(review_id) ON DELETE CASCADE,
    stamp     TEXT NOT NULL,
    facts     TEXT NOT NULL
);

-- How often each skill was asked for in a reviewed game, and how it went
-- (server/skills.py). ``stamp`` changes when the review does.
CREATE TABLE IF NOT EXISTS skill_facts (
    review_id TEXT PRIMARY KEY REFERENCES reviews(review_id) ON DELETE CASCADE,
    stamp     TEXT NOT NULL,
    facts     TEXT NOT NULL
);
-- Endgame lessons (server/lessons.py). One row for every time a lesson was taken.
CREATE TABLE IF NOT EXISTS lesson_runs (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    lesson      TEXT NOT NULL,
    step        TEXT NOT NULL,               -- before|idea|game|play|after|done
    slips       INTEGER,                     -- moves taken back while playing it out; null: not played
    started_at  TEXT NOT NULL,
    finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_lesson_runs ON lesson_runs(user_id, lesson, id);

-- The test before and after a lesson. Later boards are idea_followups with source 'lesson'.
CREATE TABLE IF NOT EXISTS lesson_answers (
    id          INTEGER PRIMARY KEY,
    run_id      INTEGER NOT NULL REFERENCES lesson_runs(id) ON DELETE CASCADE,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    lesson      TEXT NOT NULL,
    part        TEXT NOT NULL,               -- before|after
    board       TEXT NOT NULL,
    move        TEXT NOT NULL,
    correct     INTEGER NOT NULL,
    answered_at TEXT NOT NULL,
    UNIQUE (user_id, board)
);

-- Boards of a lesson's drill (server/lesson_drills.py). A board can come again.
CREATE TABLE IF NOT EXISTS lesson_drills (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    lesson      TEXT NOT NULL,
    board       TEXT NOT NULL,
    move        TEXT NOT NULL,
    correct     INTEGER NOT NULL,
    answered_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lesson_drills ON lesson_drills(user_id, lesson, id);

-- The opening of a reviewed game, by core/openings.py (null: none it knows).
CREATE TABLE IF NOT EXISTS game_openings (
    game_id TEXT PRIMARY KEY,
    name    TEXT,
    version INTEGER NOT NULL
);

-- Which lessons' endings a reviewed game reached (null lesson: none).
CREATE TABLE IF NOT EXISTS game_endings (
    game_id     TEXT NOT NULL,
    color       TEXT NOT NULL,
    lesson      TEXT,
    ply         INTEGER,
    version     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_game_endings ON game_endings(game_id, color);

-- Guesses in the master games of Middlegame plans.
CREATE TABLE IF NOT EXISTS plan_answers (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    game_id     TEXT NOT NULL,
    number      INTEGER NOT NULL,
    move        TEXT NOT NULL,
    loss        INTEGER,
    good        INTEGER NOT NULL,
    answered_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_plan_answers ON plan_answers(user_id, game_id, number);

-- Reminders on a phone or computer (``server/push.py``, ``server/reminders.py``).
CREATE TABLE IF NOT EXISTS site_keys (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS push_devices (
    id         INTEGER PRIMARY KEY,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    endpoint   TEXT NOT NULL UNIQUE,
    p256dh     TEXT NOT NULL,
    auth       TEXT NOT NULL,
    origin     TEXT NOT NULL,
    label      TEXT NOT NULL DEFAULT '',
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS reminder_settings (
    user_id    INTEGER PRIMARY KEY REFERENCES users(id),
    daily_at   TEXT,
    after_game INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS reminders_sent (
    user_id INTEGER NOT NULL REFERENCES users(id),
    kind    TEXT NOT NULL,
    ref     TEXT NOT NULL,
    sent_at TIMESTAMP NOT NULL,
    PRIMARY KEY (user_id, kind, ref)
);

-- The timed phases of days before there were sessions. Only read, for the calendar.
CREATE TABLE IF NOT EXISTS daily_phase_runs (
    id             INTEGER PRIMARY KEY,
    session_id     INTEGER NOT NULL,
    user_id        INTEGER NOT NULL,
    phase          TEXT NOT NULL,              -- openings|puzzles|endgame|mistakes|review
    status         TEXT NOT NULL DEFAULT 'pending',
    seconds_spent  INTEGER NOT NULL DEFAULT 0,
    target_seconds INTEGER NOT NULL DEFAULT 300,
    payload        TEXT,                       -- phase-specific (the review's game)
    started_at     TIMESTAMP,
    completed_at   TIMESTAMP,
    UNIQUE (session_id, phase),
    FOREIGN KEY (session_id) REFERENCES daily_sessions(id) ON DELETE CASCADE,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_daily_phase_runs_user
    ON daily_phase_runs(user_id, phase, id);

-- Opening repertoire drill answers. Every attempt is kept, not just the latest:
-- the queue reads only the most recent one per card, but the history is what a
-- real spaced-repetition schedule would have to be fitted on.
CREATE TABLE IF NOT EXISTS repertoire_attempts (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL,
    card_id      TEXT NOT NULL,
    fen          TEXT NOT NULL,
    expected_uci TEXT NOT NULL,
    played_uci   TEXT NOT NULL,
    correct      INTEGER NOT NULL,
    verdict      TEXT,
    timestamp    TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id)
);
CREATE INDEX IF NOT EXISTS idx_repertoire_attempts_card
    ON repertoire_attempts(user_id, card_id, id DESC);

-- ── Authored opening repertoire (the Chessbook-style builder) ──────────────
-- Distinct from `repertoire_attempts` above, which drills the repertoire MINED
-- from the player's own games. This one is CHOSEN: the player walks a board and
-- picks a move at each position, so the tree holds decisions that have not
-- happened in a real game yet. Both feed the same drill.
--
-- Identity is the position, not the path (`fen_key`: board/side/castling/ep, no
-- clocks), so two move orders reaching the same position land on one node and
-- transpositions merge for free. `path_uci` keeps ONE way of reaching it so the
-- UI can show how — it is display context, never identity.
CREATE TABLE IF NOT EXISTS opening_nodes (
    id           INTEGER PRIMARY KEY,
    user_id      INTEGER NOT NULL,
    color        TEXT NOT NULL,
    fen_key      TEXT NOT NULL,
    fen          TEXT NOT NULL,
    ply          INTEGER NOT NULL,
    path_uci     TEXT NOT NULL DEFAULT '',
    opening_name TEXT,
    opening_eco  TEXT,
    created_at   TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    UNIQUE (user_id, color, fen_key)
);
CREATE INDEX IF NOT EXISTS idx_opening_nodes_user
    ON opening_nodes(user_id, color, ply);

-- One chosen continuation from a node. `role` separates the user's own decision
-- ("mine") from an opponent reply we are covering ("theirs") — a repertoire is
-- only drilled on the former, but must branch on the latter to reach it.
CREATE TABLE IF NOT EXISTS opening_edges (
    id          INTEGER PRIMARY KEY,
    user_id     INTEGER NOT NULL,
    node_id     INTEGER NOT NULL,
    uci         TEXT NOT NULL,
    san         TEXT NOT NULL,
    role        TEXT NOT NULL DEFAULT 'mine',
    note        TEXT,
    signals     TEXT,
    child_key   TEXT,                          -- the position the move leads to
    created_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (user_id) REFERENCES users(id),
    FOREIGN KEY (node_id) REFERENCES opening_nodes(id),
    UNIQUE (node_id, uci)
);
CREATE INDEX IF NOT EXISTS idx_opening_edges_node
    ON opening_edges(user_id, node_id);

-- How far a repertoire should reach, and whose games the win rates come from.
CREATE TABLE IF NOT EXISTS opening_settings (
    user_id     INTEGER PRIMARY KEY REFERENCES users(id),
    goal        INTEGER,                       -- cover what comes up once in this many games
    rating      INTEGER                        -- on Lichess's scale; null follows the player's games
);

-- Games whose opening moves already counted as practice of the repertoire.
CREATE TABLE IF NOT EXISTS opening_games_seen (
    user_id     INTEGER NOT NULL REFERENCES users(id),
    game_id     TEXT NOT NULL,
    PRIMARY KEY (user_id, game_id)
);

-- Lichess explorer answers, cached so a position costs the network once. Keyed
-- by corpus + position + the query parameters that change the answer (rating
-- band and speeds), because the same FEN in the masters corpus and in a
-- 1400-1600 blitz corpus are different questions with different answers.
-- No user_id: the explorer's answer is a property of the position, not of who
-- asked, exactly like `position_cache`.
CREATE TABLE IF NOT EXISTS explorer_cache (
    database    TEXT NOT NULL,
    fen_key     TEXT NOT NULL,
    params      TEXT NOT NULL DEFAULT '',
    payload     TEXT NOT NULL,
    fetched_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (database, fen_key, params)
);

-- Shared Zobrist position cache (Insights.md B.3). ``nodes`` stores search
-- depth when the live path is depth-limited rather than node-limited.
CREATE TABLE IF NOT EXISTS position_cache (
    zobrist         TEXT NOT NULL,
    fen             TEXT NOT NULL,
    engine_version  TEXT NOT NULL,
    maia_version    TEXT NOT NULL DEFAULT '',
    nodes           INTEGER NOT NULL,
    features        TEXT NOT NULL,
    created_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (zobrist, engine_version, maia_version, nodes)
);
"""


def default_db_path() -> Path:
    return Path(os.environ.get("CHESS_TRAINER_DB", DEFAULT_DB_PATH))


# DB paths whose schema/migrations have already been ensured this process.
# Running the full schema + migrations on every request-scoped connection was
# needless write traffic and a lock-contention source.
_SCHEMA_READY: set[str] = set()
_SCHEMA_LOCK = threading.Lock()


def connect(db_path: str | Path | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else default_db_path()
    in_memory = path == Path(":memory:")
    if not in_memory:
        path.parent.mkdir(parents=True, exist_ok=True)

    connection = sqlite3.connect(path, check_same_thread=False)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    if in_memory:
        # Every :memory: connection is a brand-new database.
        ensure_app_schema(connection)
        return connection

    connection.execute("PRAGMA journal_mode = WAL")
    key = str(path.resolve())
    with _SCHEMA_LOCK:
        if key not in _SCHEMA_READY:
            ensure_app_schema(connection)
            _SCHEMA_READY.add(key)
    return connection


def ensure_app_schema(connection: sqlite3.Connection) -> None:
    ensure_positions_schema(connection)
    connection.executescript(APP_SCHEMA)
    migrate(connection)


def get_singleton_user(connection: sqlite3.Connection) -> sqlite3.Row:
    """Return the one app user, creating it on first call."""

    row = connection.execute(
        "SELECT * FROM users WHERE username = ?",
        (SINGLETON_USERNAME,),
    ).fetchone()
    if row is not None:
        return row

    connection.execute(
        "INSERT INTO users (username, selected_openings) VALUES (?, ?)",
        (SINGLETON_USERNAME, "[]"),
    )
    connection.commit()
    return connection.execute(
        "SELECT * FROM users WHERE username = ?",
        (SINGLETON_USERNAME,),
    ).fetchone()
