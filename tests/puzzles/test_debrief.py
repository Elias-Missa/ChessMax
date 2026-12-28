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


def test_the_lines_go_as_far_as_the_sentence_needs(client, connection):
    _game(connection, {3: 15})
    row = connection.execute("SELECT detail FROM review_moves WHERE ply = 3").fetchone()
    detail = json.loads(row["detail"])
    detail.update(
        fen_before="r1bqkbnr/pppp1pp1/2n4p/6N1/3pP3/8/PPP2PPP/RNBQKB1R w KQkq - 0 5",
        move_uci="g5f7", eval_cp=110,
        top_lines=[{"uci": "g5f3", "san": "Nf3", "eval_cp": 110, "pv_san": ["Nf3", "Bc5"]}],
        again={
            "best": ["Nf3", "Nf6", "e5", "Qe7", "Qe2"],
            "reply": ["Kxf7", "Bc4+", "d5", "Bxd5+", "Kg6", "O-O", "Kh7"],
        },
    )
    connection.execute(
        "UPDATE review_moves SET classification = 'mistake', detail = ? WHERE ply = 3", (json.dumps(detail),))
    connection.commit()
    moment, = client.get("/api/debrief/game?game=g1").json()["moments"]
    answer = client.post(f"/api/debrief/{moment['id']}/move", json={}).json()["answer"]
    assert answer["says"].startswith("It lets Kxf7 win a knight for two pawns. Nf3 was better.")
    assert answer["punish_uci"] == ["g5f7", "e8f7", "f1c4", "d7d5", "c4d5", "f7g6"], "the second pawn falls"
    assert answer["line_uci"] == ["g5f3", "g8f6", "e4e5", "d8e7"]


def test_not_sure_gives_no_advice(client, connection):
    _game(connection, {3: 30})
    moment = client.get("/api/debrief/game?game=g1").json()["moments"][0]["id"]
    ending = client.post(f"/api/debrief/{moment}/reason", json={"reason": "unsure"}).json()["ending"]
    assert ending["advice"] is None


def test_the_drills_it_sends_to_exist_and_differ():
    known = open("frontend/shell.js", encoding="utf-8").read()
    routes = [route for _, route, _ in (*debrief.ADVICE.values(), *debrief._UNSEEN.values())]
    assert set(debrief.ADVICE) == set(debrief.REASONS) - {"unsure"}
    assert len(set(routes)) == len(routes), "a reason that changes nothing need not be asked"
    for route in routes:
        assert f'"{route.split("?")[0]}"' in known, route


def test_what_was_not_seen_is_trained_on_the_players_own_mistakes(client, connection):
    _game(connection, {3: 30, 5: 20})
    # At ply 3 the best move was mate; the player's own set holds a position like it.
    detail = json.loads(connection.execute(
        "SELECT detail FROM review_moves WHERE ply = 3").fetchone()[0])
    fen = "6k1/5ppp/8/8/8/8/5PPP/R5K1 w - - 0 1"
    detail.update(fen_before=fen, move_uci="g2g3", top_lines=[
        {"uci": "a1a8", "san": "Ra8#", "eval_cp": 99000, "pv_san": ["Ra8#"]}])
    connection.execute("UPDATE review_moves SET detail = ? WHERE ply = 3", (json.dumps(detail),))
    connection.commit()

    def say(reason):
        ending = None
        for moment in client.get("/api/debrief/game?game=g1").json()["moments"]:
            ending = client.post(f"/api/debrief/{moment['id']}/reason", json={"reason": reason}).json()["ending"]
        return ending["advice"]["route"]

    assert say("unseen") == "/puzzles", "no position of that kind to practise yet"
    connection.execute(
        "INSERT INTO mistake_runs (id, user_id, chesscom_user, since_date) VALUES (1, 1, 'x', '2026-01-01')")
    connection.execute(
        "INSERT INTO mistake_puzzles (user_id, run_id, bucket, fen, side_to_move, user_color, best_move, "
        "solution_moves, user_actual_move, eval_before_cp, eval_best_cp, eval_played_cp, ply_number) "
        "VALUES (1, 1, 'missed_win', ?, 'w', 'w', 'a1a8', 'a1a8', 'g2g3', 0, 0, 0, 3)", (fen,))
    connection.commit()
    client.get("/api/practice/summary")
    assert say("unseen") == "/training/mistakes?tactics=missed"
    assert say("rushed") == "/training/safe"


def test_another_players_game_is_not_found(client, connection):
    _game(connection, {3: 30})
    moment = client.get("/api/debrief/game?game=g1").json()["moments"][0]["id"]
    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@example.com", "password": "secret-123"})
    assert client.get("/api/debrief/game?game=g1").status_code == 404
    assert client.post(f"/api/debrief/{moment}/move", json={}).status_code == 404


def test_king_safety_pairs_first_answers_and_later_games(client, connection):
    from server import king_safety

    route = "/api/debrief/safety"
    assert client.get(route + "/games").json() == {"ready": False}
    items = client.get(route).json()["positions"]
    assert len(items) == 4
    for example in items:
        board = chess.Board(example["fen"])
        assert board.is_valid()
        key = example["id"]
        expected = key in {"bishop", "back-rank"}
        answer = client.post(f"{route}/{key}", json={"allows": expected}).json()
        assert answer["correct"] and bool(answer["mate"]) == expected
        if expected:
            safe = board.parse_san(answer["defense"]).uci()
            assert king_safety._threat(example["fen"], safe)["reply"] is None
            board.push_san(example["candidate"])
            board.push_san(answer["mate"])
            assert board.is_checkmate()
    result = client.post(route + "/bishop", json={"allows": False}).json()
    assert not result["correct"] and result["first"]["bishop"]
    assert client.get(route + "/games").json()["ready"]
    with connection:
        connection.execute("UPDATE safety_checks SET answered_at = datetime('now','-2 days')")
        for game, days, move in (("then", 5, "g8f6"), ("later", 0, "g7g6")):
            _game(connection, {}, game=game, days=days)
            connection.execute("DELETE FROM review_moves WHERE review_id = ?", (game,))
            connection.execute(
                "INSERT INTO review_moves (review_id,ply,is_user_move,detail,san,phase,classification) "
                "VALUES (?,6,1,?,'test','opening','good')",
                (game, json.dumps({"move_uci": move, "fen_before": items[0]["fen"]})),
            )
    report = client.get(route + "/games").json()
    assert report["before"]["examples"][0]["reply"] == "Qxf7#"
    assert report["after"]["examples"][0]["reply"] is None
    assert report["after"]["games"] == report["before"]["games"] == 1


def test_first_tries_and_recall_are_different_measures(client, connection):
    _game(connection, {3: 30})
    moment = client.get("/api/debrief/game?game=g1").json()["moments"][0]["id"]
    client.post(f"/api/debrief/{moment}/move", json={"move": "h2h4"})
    client.post(f"/api/debrief/{moment}/move", json={"move": "a2a4"})
    client.post(f"/api/debrief/{moment}/reason", json={"reason": "unseen"})
    card = connection.execute("SELECT id FROM practice_cards").fetchone()[0]
    with connection:
        connection.executemany(
            "INSERT INTO practice_reviews (card_id,user_id,remembered,elapsed_days,source,answered_at) "
            "VALUES (?,1,?,?,?,datetime('now'))",
            # Only a card asked in Practice after a week says what was remembered.
            [(card, 0, 1, "practice"), (card, 1, 7, "practice"), (card, 0, 9, "feed"),
             (card, 0, 9, "review"), (card, 1, 9, "game"), (card, 1, 9, None)],
        )
    stats = client.get("/api/training").json()["learning"]
    assert stats["decisions"] == {"total": 1, "correct": 0}
    assert stats["recall"] == {"total": 1, "correct": 1}
    assert stats["cue"]["reason"] == debrief.REASONS["unseen"]
