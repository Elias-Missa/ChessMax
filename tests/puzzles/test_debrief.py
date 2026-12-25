"""The look back after a game: which moments, how they are judged, what is kept."""

import json
from datetime import datetime, timedelta, timezone

import chess
import pytest
from fastapi.testclient import TestClient

from server import db, debrief
from server.main import create_app
from server.reviews import GRADING_VERSION
from server.when import iso

LINE = ["e4", "e5", "Nf3", "Nc6", "Bc4", "Nf6", "d3", "Bc5", "O-O", "O-O", "a3", "d6", "h3", "h6"]


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db")
    app.state.analyze_fn = lambda fen, depth=20, multipv=5: {"top_moves": []}
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "a@example.com", "password": "secret-123"})
        client.app = app
        yield client


@pytest.fixture
def connection(client):
    connection = db.connect(client.app.state.db_path)
    yield connection
    connection.close()


def _game(connection, losses, *, game="g1", days=0, before=0.5, user=1):
    """``losses``: ply -> points lost there. White is the player; h2h4 is always "best"."""

    played = iso(datetime.now(timezone.utc) - timedelta(days=days, hours=1))
    connection.execute(
        "INSERT INTO games (game_id, source, pgn, white_name, black_name, result, played_at) "
        "VALUES (?, 'pgn', '', 'me', 'them', '0-1', ?)", (game, played))
    connection.execute(
        "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier, "
        "grading_version) VALUES (?, ?, ?, 'white', 'complete', 'shallow', ?)",
        (game, user, game, GRADING_VERSION))
    board = chess.Board()
    for ply, san in enumerate(LINE, 1):
        fen, move = board.fen(), board.parse_san(san)
        board.push(move)
        best = "a2a4" if ply in losses else move.uci()
        connection.execute(
            "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, classification, "
            "win_prob, delta_w, time_spent, detail) VALUES (?, ?, ?, ?, 'opening', 'best', ?, ?, ?, ?)",
            (game, ply, san, ply % 2, before, losses.get(ply, 0), ply, json.dumps({
                "fen_before": fen, "fen_after": board.fen(), "move_uci": move.uci(), "eval_cp": 20,
                "top_lines": [{"uci": best, "san": chess.Board(fen).san(chess.Move.from_uci(best)),
                               "eval_cp": 20, "pv_san": [chess.Board(fen).san(chess.Move.from_uci(best))]}],
            })))
    connection.commit()


def test_the_three_costliest_moments_in_the_order_they_happened(client, connection):
    _game(connection, {1: 12, 3: 30, 5: 11, 7: 25, 4: 60, 9: 9})
    body = client.get("/api/debrief/game?game=g1").json()
    assert [m["ply"] for m in body["moments"]] == [1, 3, 7], "ply 4 is the opponent's"
    first = body["moments"][0]
    assert first["played_san"] == "e4" and first["found"] is None and "answer" not in first
    assert body["ending"] is None
    assert body["game"]["outcome"] == "lost" and body["game"]["opponent"] == "them"


def test_only_recent_games_with_something_in_them_wait(client, connection):
    _game(connection, {3: 30}, game="old", days=9)
    _game(connection, {}, game="clean")
    _game(connection, {3: 30}, game="lost already", before=0.05)
    assert client.get("/api/debrief").json()["waiting"] == []
    _game(connection, {3: 30}, game="new")
    assert [g["game_id"] for g in client.get("/api/debrief").json()["waiting"]] == ["new"]


def test_a_clean_game_is_finished_when_it_is_opened(client, connection):
    _game(connection, {})
    body = client.get("/api/debrief/game?game=g1").json()
    assert body["moments"] == []
    assert body["ending"]["advice"] is None


def test_from_the_better_move_to_the_takeaway(client, connection):
    _game(connection, {3: 30, 7: 25})
    one, two = (m["id"] for m in client.get("/api/debrief/game?game=g1").json()["moments"])

    assert client.post(f"/api/debrief/{one}/move", json={"move": "a1a5"}).status_code == 422
    assert client.post(f"/api/debrief/{one}/move", json={"move": "h2h4"}).json() == {
        "right": False, "answer": None}
    right = client.post(f"/api/debrief/{one}/move", json={"move": "a2a4"}).json()
    assert right["right"] and right["answer"]["best_san"] == "a4"
    assert client.post(f"/api/debrief/{one}/reason", json={"reason": "bored"}).status_code == 422
    assert client.post(f"/api/debrief/{one}/reason", json={"reason": "rushed"}).json()["ending"] is None

    shown = client.post(f"/api/debrief/{two}/move", json={}).json()
    assert not shown["right"] and shown["answer"]["best_uci"] == "a2a4"
    ending = client.post(f"/api/debrief/{two}/reason", json={"reason": "rushed"}).json()["ending"]
    assert ending["advice"]["reason"] == "rushed" and ending["next"] is None
    assert ending["tally"] == {"total": 2, "reasons": [
        {"reason": "rushed", "label": "I moved too fast", "n": 2}]}

    again = client.get("/api/debrief/game?game=g1").json()
    assert [m["found"] for m in again["moments"]] == [False, False], "only a first try counts"
    assert again["ending"]["advice"]["reason"] == "rushed"
    assert client.get("/api/debrief").json()["waiting"] == []
    cards = connection.execute("SELECT line, kind FROM practice_cards ORDER BY id").fetchall()
    assert [tuple(c) for c in cards] == [("a2a4", "review")] * 2


def test_not_sure_gives_no_advice(client, connection):
    _game(connection, {3: 30})
    moment = client.get("/api/debrief/game?game=g1").json()["moments"][0]["id"]
    ending = client.post(f"/api/debrief/{moment}/reason", json={"reason": "unsure"}).json()["ending"]
    assert ending["advice"] is None


def test_the_drills_it_sends_to_exist():
    for reason, (_, route, _) in debrief.ADVICE.items():
        assert reason in debrief.REASONS
        assert f'"{route}"' in open("frontend/shell.js", encoding="utf-8").read(), route


def test_another_players_game_is_not_found(client, connection):
    _game(connection, {3: 30})
    moment = client.get("/api/debrief/game?game=g1").json()["moments"][0]["id"]
    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@example.com", "password": "secret-123"})
    assert client.get("/api/debrief/game?game=g1").status_code == 404
    assert client.post(f"/api/debrief/{moment}/move", json={}).status_code == 404
