"""The kind of position a game reaches, and the seeded reports other tests use."""

from __future__ import annotations

import json
import sqlite3

import chess
import pytest

from server import db
from server.drills import block_of, drills_for
from server.game_shape import centre_type, endgame_type, game_shape
from server.insights_metrics import compute_tier1_metrics

# A full game, so the shape helpers have something real to replay: a French
# Advance (closed centre) that trades into a minor-piece ending.
LINE = (
    "1. e4 e6 2. d4 d5 3. e5 c5 4. c3 Nc6 5. Nf3 Qb6 6. a3 Nh6 7. b4 cxd4 8. cxd4 Nf5 "
    "9. Bb2 Bd7 10. Be2 Rc8 11. O-O Be7 12. Nc3 Na5 13. Na4 Qa6 14. Nc5 Bxc5 15. bxc5 Nc4 "
    "16. Bxc4 dxc4 17. Qe2 b5 18. cxb6 axb6 19. Rfc1 O-O 20. Rxc4 Rxc4 21. Qxc4 Qxc4 "
    "22. Rc1 Qxc1+ 23. Bxc1 Rc8 24. Bd2 Nxd4 25. Nxd4 Rc1+ 26. Bxc1 b5 27. Kf1 g6 "
    "28. Ke2 h5 29. Kd3 f6 30. exf6 Kf7 31. f4 Ke8 32. f5 gxf5 33. Kd2 e5 34. Nxf5 e4 35. Ke3 h4 *"
)

OPENINGS = [
    ("Caro-Kann Defense", "B12", "black"),
    ("Italian Game", "C50", "white"),
    ("French Defense: Advance Variation", "C02", "black"),
    ("Queen's Gambit Declined", "D30", "white"),
]


def _connection(tmp_path) -> sqlite3.Connection:
    conn = db.connect(tmp_path / "plan.db")
    conn.execute(
        "INSERT INTO users (username, email, password_hash, password_salt) "
        "VALUES ('u', 'u@ex.com', 'x', 'y')"
    )
    conn.commit()
    return conn


def _seed(connection: sqlite3.Connection, *, games: int = 24) -> list[str]:
    """A window with a losing colour, a repeated motif and a clock problem."""

    uid = int(connection.execute("SELECT id FROM users").fetchone()["id"])
    for i in range(games):
        name, eco, color = OPENINGS[i % 4]
        lost = color == "black" and i % 4 != 3
        result = ("0-1" if color == "white" else "1-0") if lost else (
            "1-0" if color == "white" else "0-1"
        )
        gid, rid = f"g{i}", f"r{i}"
        pgn = (
            f'[Event "Live"]\n[White "p{i}"]\n[Black "q{i}"]\n[Result "{result}"]\n'
            f'[UTCTime "1{i % 9}:20:00"]\n\n{LINE}\n'
        )
        connection.execute(
            "INSERT INTO games (game_id, source, pgn, white_name, black_name, "
            "white_rating, black_rating, result, played_at, eco, opening_name) "
            "VALUES (?, 'chesscom', ?, ?, ?, 1480, 1500, ?, ?, ?, ?)",
            (gid, pgn, f"p{i}", f"q{i}", result,
             f"2026-08-{(i % 27) + 1:02d}T1{i % 9}:20:00Z", eco, name),
        )
        connection.execute(
            "INSERT INTO reviews (review_id, user_id, game_id, user_color, depth_tier, "
            "status, progress, accuracy, total_loss, fixable_loss, loss_type) "
            "VALUES (?, ?, ?, ?, 'full', 'complete', 1, ?, ?, ?, ?)",
            (rid, uid, gid, color, 64 if lost else 72, 40.0 if lost else 18.0,
             26.0 if lost else 8.0, "blunder" if lost else "bleed"),
        )
        plies = [
            (1, "e4", "opening", 1, 0.0, 15, None, None, 120, None),
            (11, "Qb6", "opening", 0, 2.0, 25, 70, 12, 90, None),
            (25, "Na5", "middlegame", 0, 9.0 if lost else 2.0, 50, 55, 8, 60, None),
            (31, "Nc4", "middlegame", 0, 32.0 if lost else 3.0, 72, 74, 4, 25, '["fork"]'),
            (41, "Rc1", "middlegame", 0, 12.0 if lost else 2.0, 65, 66, 3, 8, '["pin"]'),
            (63, "Kd3", "endgame", 0, 14.0 if lost else 1.0, 45, 58, 5, 40, None),
            (69, "f5", "endgame", 0, 6.0, 30, 40, 20, 55, None),
        ]
        detail = json.dumps({
            "fen_before": "8/8/8/8/8/8/8/8 w - - 0 1",
            "move_uci": "e2e4",
            "top_lines": [{"uci": "d8h4", "san": "Qh4+", "eval_cp": 40}],
        })
        for ply, san, phase, book, dw, vol, find, spent, clock, tags in plies:
            connection.execute(
                "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, "
                "is_book, classification, win_prob, delta_w, volatility, findability, "
                "time_spent, clock_remaining, detail, tactic_tags) "
                "VALUES (?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rid, ply, san, phase, book, "blunder" if dw > 25 else "good",
                 0.75 if ply < 30 else 0.35, dw, vol, find, spent, clock, detail, tags),
            )
            connection.execute(
                "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, "
                "is_book, classification, win_prob, delta_w, volatility, findability, "
                "time_spent, clock_remaining, detail, tactic_tags) "
                "VALUES (?, ?, 'Nf3', 0, ?, 0, 'good', 0.5, 2.0, 30, NULL, 5, ?, ?, NULL)",
                (rid, ply + 1, phase, clock, detail),
            )
    connection.commit()
    return [str(r["review_id"]) for r in connection.execute("SELECT review_id FROM reviews")]


@pytest.fixture
def metrics(tmp_path) -> dict:
    connection = _connection(tmp_path)
    return compute_tier1_metrics(connection, review_ids=_seed(connection))


# ── Game shape ───────────────────────────────────────────────────────────────


def test_centre_type_reads_the_pawn_structure() -> None:
    closed = chess.Board("rnbqkbnr/pp3ppp/4p3/2ppP3/3P4/8/PPP2PPP/RNBQKBNR w KQkq - 0 4")
    assert centre_type(closed) == "closed"
    bare = chess.Board("4r1k1/5ppp/8/8/8/8/5PPP/4R1K1 w - - 0 1")
    assert centre_type(bare) == "open"


@pytest.mark.parametrize(
    "fen,expected",
    [
        ("8/5ppp/8/8/8/8/5PPP/8 w - - 0 1", "pawn"),
        ("4r1k1/5ppp/8/8/8/8/5PPP/4R1K1 w - - 0 1", "rook"),
        ("4rbk1/5ppp/8/8/8/8/5PPP/4RBK1 w - - 0 1", "rook_minor"),
        ("6k1/5ppp/8/8/8/8/5PPP/3Q2K1 w - - 0 1", "queen"),
        ("5bk1/5ppp/8/8/8/8/5PPP/5BK1 w - - 0 1", "minor"),
    ],
)
def test_endgame_type_names_the_material(fen: str, expected: str) -> None:
    assert endgame_type(chess.Board(fen)) == expected


def test_game_shape_is_null_rather_than_guessed_when_the_pgn_will_not_replay() -> None:
    shape = game_shape("not a pgn at all", middlegame_ply=21, endgame_ply=61)
    assert shape == {"centre": None, "endgame_type": None}
    assert game_shape(f'[Result "*"]\n\n{LINE}\n', middlegame_ply=None, endgame_ply=None) == {
        "centre": None,
        "endgame_type": None,
    }


def test_game_facts_carry_the_shape(metrics: dict) -> None:
    facts = metrics["game_explorer"]
    assert facts
    # Every game here is the same French Advance walked to a minor-piece ending.
    assert {f["centre"] for f in facts} == {"closed"}
    assert {f["endgame_type"] for f in facts} == {"minor"}


# ── The plan ─────────────────────────────────────────────────────────────────


def test_one_review_without_human_scores_does_not_hide_the_others(tmp_path) -> None:
    connection = _connection(tmp_path)
    ids = _seed(connection)
    before = compute_tier1_metrics(connection, review_ids=ids)
    lost = connection.execute(
        "SELECT review_id, fixable_loss FROM reviews WHERE review_id = ?", (ids[0],)
    ).fetchone()
    connection.execute("UPDATE reviews SET fixable_loss = NULL WHERE review_id = ?", (ids[0],))
    connection.execute("UPDATE review_moves SET findability = NULL WHERE review_id = ?", (ids[0],))
    after = compute_tier1_metrics(connection, review_ids=ids)
    assert after["fixable_loss"] == pytest.approx(before["fixable_loss"] - lost["fixable_loss"])
    assert after["fixable_sample_size"] == before["fixable_sample_size"] - 1
    assert after["pro"]["headline"]["elo_left_on_board"]["basis"] == "mixed"
    connection.execute("UPDATE reviews SET fixable_loss = NULL")
    assert compute_tier1_metrics(connection, review_ids=ids)["fixable_loss"] is None


def test_the_drills_for_a_finding_open_a_page_or_a_game_at_a_move(metrics: dict) -> None:
    seen = 0
    for finding in metrics["pro"]["findings"]:
        block = block_of(finding)
        for drill in drills_for(block, [finding], metrics) if block else []:
            seen += 1
            assert drill["label"] and drill["detail"]
            assert (drill["route"] or "").startswith("/") or drill["ply"] or drill["kind"] == "rule"
    assert seen


def test_time_trouble_is_trained_on_the_clock_and_haste_is_not(metrics: dict) -> None:
    metrics["games_view"]["clock_race"] = {"at": [{"move": 20, "games": 9, "you": 200.0, "they": 300.0}]}
    for fact in metrics["game_explorer"]:
        fact["starting_time"] = 600.0
    clock = {**metrics["pro"]["findings"][0], "id": "clock", "evidence": {}}
    drills = drills_for("clock", [clock], metrics)
    assert drills[0]["route"] == "/training/endgame?bucket=winning&clock=120"
    assert drills[1]["label"] == "Look at your clock at move 20: have 5:00 left"
    assert all(d["kind"] == "rule" for d in drills_for("clock", [{**clock, "id": "rushed"}], metrics))
