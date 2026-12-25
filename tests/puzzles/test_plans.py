"""Middlegame plans: finding the structure, the bundled master games, and guessing."""

import chess
import chess.pgn
import pytest
from fastapi.testclient import TestClient

from core import structures
from core.grading import GOOD_MAX
from server import db, plans
from server.main import create_app


def _after(line: str) -> chess.Board:
    board = chess.Board()
    for san in line.split():
        board.push_san(san)
    return board


CARLSBAD = "d4 d5 c4 e6 Nc3 Nf6 cxd5 exd5 Bg5 c6 e3"


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db")
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "a@example.com", "password": "secret-123"})
        client.app = app
        yield client


def test_a_structure_is_found_for_either_colour() -> None:
    found = structures.find(_after(CARLSBAD))
    assert (found.id, found.owner) == ("carlsbad", chess.WHITE)
    turned = structures.find(_after(CARLSBAD).mirror())
    assert (turned.id, turned.owner) == ("carlsbad", chess.BLACK)
    assert structures.find(chess.Board()) is None


def test_the_words_name_the_squares_on_the_board() -> None:
    for key in structures.structures():
        for side in structures.SIDES:
            for owner in chess.COLORS:
                told = structures.describe(key, side, owner)
                assert not any("{" in text for text in [told["label"], *told["plans"]])
    white = " ".join(structures.describe("carlsbad", "with", chess.WHITE)["plans"])
    black = " ".join(structures.describe("carlsbad", "with", chess.BLACK)["plans"])
    assert "b5" in white and "b4" in black


def test_every_bundled_game_can_be_played_and_judged() -> None:
    games = plans.master_games()
    assert games, "run scripts/generate_structure_games.py"
    assert {(g["structure"], g["side"]) for g in games.values()} <= {
        (key, side) for key in structures.structures() for side in structures.SIDES}
    for game in games.values():
        boards, moves = plans._boards(game), game["moves"].split()
        assert game["result"] == ("1-0" if game["color"] == "white" else "0-1")
        for question in game["questions"]:
            board = boards[question["ply"]]
            losses = dict(pair.split(":") for pair in question["losses"].split())
            assert set(losses) == {m.uci() for m in board.legal_moves}
            assert board.turn == (game["color"] == "white")
            assert int(losses[moves[question["ply"]]]) <= GOOD_MAX


def test_guessing_through_a_game_gives_nothing_away_and_is_counted(client) -> None:
    listed = client.get("/api/plans").json()
    assert listed["looked_at"] == 0 and all(s["own"] is None for s in listed["structures"])
    first = listed["structures"][0]
    query = {"structure": first["id"], "side": first["side"]}
    game = client.get("/api/plans/next", params=query).json()
    bundled = plans.master_games()[game["game_id"]]
    first_ply = bundled["questions"][0]["ply"]
    assert game["moves"] == bundled["moves"].split()[max(0, first_ply - 4):first_ply]
    for number, question in enumerate(bundled["questions"]):
        played = bundled["moves"].split()[question["ply"]]
        url = f"/api/plans/{game['game_id']}/{number}"
        worst = question["losses"].split()[-1].split(":")
        told = client.post(url, json={"move": worst[0]}).json()
        assert told["loss"] == int(worst[1]) and told["played_uci"] == played
        told = client.post(url, json={"move": played}).json()
        assert told["verdict"] == "same"
    # The last try at each question is the one that counts.
    assert told["result"]["good"] == told["result"]["same"] == told["result"]["asked"] == game["questions"]
    again = next(s for s in client.get("/api/plans").json()["structures"]
                 if (s["id"], s["side"]) == (first["id"], first["side"]))
    assert again["finished"] == 1
    assert again["master_games"] > 1
    assert client.get("/api/plans/next", params=query).json()["game_id"] != game["game_id"]


def test_wrong_requests_are_answered_in_words(client) -> None:
    assert client.get("/api/plans/next", params={"structure": "nope", "side": "with"}).status_code == 404
    some = next(iter(plans.master_games()))
    assert client.post(f"/api/plans/{some}/0", json={"move": "a1a1"}).status_code == 422
    assert client.post(f"/api/plans/{some}/99", json={"move": "e2e4"}).status_code == 404
    assert client.post("/api/plans/nope/0", json={"move": "e2e4"}).status_code == 404


def test_the_players_own_structures_come_first(client) -> None:
    game = chess.pgn.Game.from_board(_after(
        CARLSBAD + " Be7 Bd3 O-O Nf3 Nbd7 Qc2 Re8 O-O Nf8 h3 g6 Rab1 Ne6 Bh6 Ng7 b4 a6"))
    connection = db.connect(client.app.state.db_path)
    for number, (color, result) in enumerate([("white", "1-0"), ("white", "0-1"), ("black", "1/2-1/2")]):
        connection.execute(
            "INSERT INTO games (game_id, source, pgn, white_name, black_name, result, played_at) "
            "VALUES (?, 'pgn', ?, 'w', 'b', ?, ?)", (f"g{number}", str(game), result, f"2026-01-0{number + 1}"))
        connection.execute(
            "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier) "
            "VALUES (?, 1, ?, ?, 'complete', 'shallow')", (f"r{number}", f"g{number}", color))
    connection.commit()
    own = plans.own_structures(connection, 1)
    mine, other = own["found"]["carlsbad", "with"], own["found"]["carlsbad", "against"]
    assert (mine["games"], mine["won"], mine["lost"], mine["drawn"]) == (2, 1, 1, 0)
    assert (other["games"], other["drawn"]) == (1, 1)
    assert mine["examples"][0]["game_id"] == "g1"
    connection.close()
    top = client.get("/api/plans").json()["structures"][0]
    assert (top["id"], top["side"], top["own"]["games"]) == ("carlsbad", "with", 2)


def test_a_plan_is_recognised_from_either_side() -> None:
    board = _after(CARLSBAD + " Be7 Bd3 O-O Nf3 Nbd7 Rb1 a5 h3 Re8")
    found = structures.Found("carlsbad", chess.WHITE)
    turned = structures.Found("carlsbad", chess.BLACK)
    push = chess.Move.from_uci("b2b4")
    assert structures.plan_of(found, "with", board, push) == 0
    assert structures.plan_of(turned, "with", board.mirror(), chess.Move.from_uci("b7b5")) == 0
    assert structures.plan_of(found, "with", board, chess.Move.from_uci("e1f1")) is None
