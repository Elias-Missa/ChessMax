"""Is this safe?: which moves are asked about, and how answers are judged."""

import json
import random

import chess
import pytest
from fastapi.testclient import TestClient

from core.coach import explain, is_tactic, read_line, taken_by
from server import db, safe_moves
from server.main import create_app

# White hangs the queen to a pawn; a quiet bishop retreat keeps everything.
START = "r1bqkbnr/pppp1ppp/2n5/4p3/2B1P3/5Q2/PPPP1PPP/RNB1K1NR w KQkq - 0 4"
TRADE = "r1bqkbnr/pppp1ppp/2n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4"


def _game(connection, user_id, moves, game_id="g1", color="white"):
    """``moves``: (fen, uci, loss, answer in SAN)."""

    connection.execute(
        "INSERT INTO games (game_id, source, pgn, white_name, black_name, played_at) "
        "VALUES (?, 'pgn', '', 'me', 'them', '2026-01-01')", (game_id,))
    connection.execute(
        "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier) "
        "VALUES (?, ?, ?, ?, 'complete', 'shallow')", (f"r-{game_id}", user_id, game_id, color))
    ply = 0
    for fen, uci, loss, answer in moves:
        after = chess.Board(fen)
        san = after.san(chess.Move.from_uci(uci))
        after.push_uci(uci)
        for detail, delta in (
            ({"fen_before": fen, "move_uci": uci, "top_lines": [{"uci": uci, "pv_san": [san]}]}, loss),
            ({"fen_before": after.fen(), "top_lines": [{"pv_san": answer}]}, None),
        ):
            connection.execute(
                "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, win_prob, "
                "delta_w, detail) VALUES (?, ?, ?, 1, 'opening', 0.5, ?, ?)",
                (f"r-{game_id}", ply, san, delta, json.dumps(detail)))
            ply += 1
    connection.commit()


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db")
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "a@example.com", "password": "secret-123"})
        client.app = app
        yield client


@pytest.fixture
def connection(client):
    connection = db.connect(client.app.state.db_path)
    yield connection
    connection.close()


def test_taking_back_in_an_even_trade_is_not_a_tactic():
    before = chess.Board(TRADE)
    move = chess.Move.from_uci("b5c6")
    after = before.copy()
    after.push(move)
    assert taken_by(before, move) == 3
    assert is_tactic(read_line(after, ["dxc6", "O-O"]))
    assert not is_tactic(read_line(after, ["dxc6", "O-O"], taken_by(before, move)))
    said = explain(TRADE, "b5c6", "mistake", before=0.6, after=0.4, best_line=["O-O"], reply_line=["dxc6", "O-O"])
    assert "win" not in said.split("Winning")[0]


def test_only_clear_cases_become_questions(connection):
    _game(connection, 1, [
        (START, "f3f6", 60.0, ["Nxf6", "Nc3"]),   # loses the queen
        (TRADE, "b5c6", 1.0, ["dxc6", "O-O"]),    # an even trade is safe
        (TRADE, "d2d3", 7.0, ["Nf6"]),     # neither good nor punished
        (TRADE, "b5a4", 14.0, ["Nf6"]),    # bad, but nothing is lost
    ])
    assert safe_moves.read_games(connection, 1) == 1
    rows = connection.execute("SELECT move, safe FROM safe_moves ORDER BY ply").fetchall()
    assert [tuple(r) for r in rows] == [("f3f6", 0), ("b5c6", 1)]
    assert safe_moves.read_games(connection, 1) == 0


def test_an_unsafe_move_has_to_be_proved(client, connection):
    client.app.state.analyze_fn = lambda fen, depth=20, multipv=5: {"top_moves": []}
    _game(connection, 1, [(START, "f3f6", 60.0, ["Nxf6", "Nc3"])])
    body = client.get("/api/safe/next").json()
    question = body["question"]
    assert question["move_san"] == "Qf6"
    assert not {"safe", "reply", "mine", "game_id"} & question.keys()

    said = client.post(f"/api/safe/{question['id']}", json={"safe": False, "seconds": 3}).json()
    assert said["correct"] and said["prove"]
    assert "line_uci" not in said and "says" not in said
    wrong = client.post(f"/api/safe/{question['id']}/prove", json={"move": "g8g6"})
    assert wrong.status_code == 422
    proof = client.post(f"/api/safe/{question['id']}/prove", json={"move": "g8f6"}).json()
    assert proof["right"] and proof["says"] == "Nxf6 wins a queen."
    assert proof["summary"]["unsafe"] == {"asked": 1, "right": 1}


def test_calling_it_safe_shows_what_it_loses(client, connection):
    client.app.state.analyze_fn = lambda fen, depth=20, multipv=5: {"top_moves": []}
    _game(connection, 1, [(START, "f3f6", 60.0, ["Nxf6", "Nc3"])])
    question = client.get("/api/safe/next").json()["question"]
    said = client.post(f"/api/safe/{question['id']}", json={"safe": True}).json()
    assert not said["correct"] and not said["prove"]
    assert said["line_uci"] == ["g8f6", "b1c3"]
    assert said["game"] == {"game_id": "g1", "ply": 0, "mine": True, "opponent": "them"}


def test_without_games_the_engine_makes_questions(client, connection):
    connection.execute(
        "INSERT INTO positions (fen, side_to_move, source, classification, best_move, best_eval, rating) "
        "VALUES (?, 'w', 'test', 'quiet', 'b1c3', 0, 1500)", (START,))
    connection.commit()

    def fake(fen, depth=20, multipv=5):
        board = chess.Board(fen)
        if fen == START:
            return {"top_moves": [{"move": "b1c3", "eval": 30, "pv": ["b1c3"]}]}
        taking = [m for m in board.legal_moves if board.piece_type_at(m.to_square) == chess.QUEEN]
        move = (taking or list(board.legal_moves))[0].uci()
        board.push_uci(move)
        return {"top_moves": [{"move": move, "eval": 0, "pv": [move, next(iter(board.legal_moves)).uci()]}]}

    for safe in (True, False):
        made = safe_moves.from_bank(connection, 1, fake, safe, random.Random(1))
        row = safe_moves.get(connection, 1, made)
        assert bool(row["safe"]) is safe and row["game_id"] is None


def test_nothing_to_ask_is_said_so(client):
    client.app.state.analyze_fn = lambda fen, depth=20, multipv=5: {"top_moves": []}
    assert client.get("/api/safe/next").json()["question"] is None
    assert client.post("/api/safe/99", json={"safe": True}).status_code == 404


def test_another_players_question_is_not_found(client, connection):
    client.app.state.analyze_fn = lambda fen, depth=20, multipv=5: {"top_moves": []}
    _game(connection, 1, [(START, "f3f6", 60.0, ["Nxf6", "Nc3"])])
    mine = client.get("/api/safe/next").json()["question"]["id"]
    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@example.com", "password": "secret-123"})
    assert client.post(f"/api/safe/{mine}", json={"safe": True}).status_code == 404
