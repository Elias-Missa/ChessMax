"""Twins and thinking on the server: asking, judging, and their place in the session."""

import json
import random

import chess
import pytest
from fastapi.testclient import TestClient

from core import thinking as rules
from core.twins import after
from server import db, followups, practice, thinking, today, twins
from server.main import create_app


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


def _user(connection):
    return connection.execute("SELECT * FROM users ORDER BY id DESC LIMIT 1").fetchone()


def _twin(client, connection, side):
    """The next pair, turned to the side the test is about."""

    q = client.get("/api/twins/next").json()["question"]
    connection.execute("UPDATE twins SET side = ? WHERE id = ?", (side, q["id"]))
    connection.commit()
    return twins.get(connection, _user(connection)["id"], q["id"])


# ── Twins ────────────────────────────────────────────────────────────────
def test_the_question_does_not_say_which_board_it_is(client):
    body = client.get("/api/twins/next").json()
    q = body["question"]
    assert set(q) == {"id", "fen", "last_uci", "move_uci", "move_san", "side_to_move", "proving"}
    assert q["proving"] is None and chess.Move.from_uci(q["move_uci"]) in chess.Board(q["fen"]).legal_moves
    assert client.get("/api/twins/next").json()["question"] == q, "a hard one cannot be passed over"


def test_a_failing_move_has_to_be_refuted(client, connection):
    row = _twin(client, connection, "fails")
    r = client.post(f"/api/twins/{row['id']}", json={"works": False, "seconds": 9}).json()
    assert r["correct"] and r["prove"] and r["reply_uci"] is None and "both" not in r
    # The page was left: it goes on where it was, and the answer cannot be given twice.
    q = client.get(f"/api/twins/{row['id']}").json()["question"]
    assert q["proving"] == {"works": False, "reply_uci": None}
    assert client.post(f"/api/twins/{row['id']}", json={"works": True}).status_code == 409
    assert connection.execute("SELECT COUNT(*) FROM first_tries").fetchone()[0] == 0
    r = client.post(f"/api/twins/{row['id']}/prove", json={"move": row["replies"].split()[-1]}).json()
    assert r["right"] and set(r["both"]) == {"works", "fails"} and r["both"]["fails"]["says"]
    assert r["summary"]["fails"] == {"asked": 1, "right": 1}
    first = connection.execute("SELECT skill, source, correct FROM first_tries").fetchone()
    assert tuple(first) == ("allowed", "twin", 1)
    assert client.post(f"/api/twins/{row['id']}/prove", json={}).status_code == 400


def test_a_working_move_is_gone_on_with(client, connection):
    while True:
        row = _twin(client, connection, "works")
        line = row["works_line"].split()
        r = client.post(f"/api/twins/{row['id']}", json={"works": True}).json()
        assert r["correct"] and r["prove"] == (len(line) >= 3)
        if r["prove"]:
            break
    assert r["reply_uci"] == line[1]
    wrong = next(m.uci() for m in after(row["works_fen"], *line[:2]).legal_moves if m.uci() != line[2]
                 and not after(row["works_fen"], *line[:2], m.uci()).is_checkmate())
    r = client.post(f"/api/twins/{row['id']}/prove", json={"move": wrong}).json()
    assert not r["right"] and twins.result(connection, row["id"]) is False


def test_a_wrong_answer_shows_both_boards_and_comes_back(client, connection):
    row = _twin(client, connection, "fails")
    r = client.post(f"/api/twins/{row['id']}", json={"works": True}).json()
    assert not r["correct"] and not r["prove"] and r["game"] is None
    for side in ("works", "fails"):
        assert after(r["both"][side]["fen"], *r["both"][side]["line_uci"])
    user = _user(connection)
    assert twins._missed(connection, user["id"]) is None
    connection.execute("UPDATE twin_answers SET answered_at = datetime('now', '-2 days')")
    connection.commit()
    assert twins._missed(connection, user["id"])["id"] == row["id"]
    again = [twins.pick(connection, user, None, rng=random.Random(n))["id"] for n in range(1)]
    assert again
    # A second answer is not a first try.
    client.post(f"/api/twins/{row['id']}", json={"works": True})
    assert connection.execute("SELECT COUNT(*) FROM first_tries").fetchone()[0] == 1


def test_another_players_twin_is_not_found(client):
    q = client.get("/api/twins/next").json()["question"]
    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@example.com", "password": "secret-123"})
    for reply in (client.get(f"/api/twins/{q['id']}"), client.post(f"/api/twins/{q['id']}", json={"works": True}),
                  client.post(f"/api/twins/{q['id']}/prove", json={})):
        assert reply.status_code == 404


def test_a_pair_from_the_players_own_game(client, connection):
    before = "rnbk1b1r/ppp2ppp/5n2/4N3/4P3/8/PPP2PPP/RNB1KB1R b KQ - 0 6"
    mid = after(before, "f6e4")
    user = _user(connection)
    connection.execute("INSERT INTO games (game_id, source, pgn, white_name, black_name, played_at) "
                       "VALUES ('g1', 'pgn', '', 'me', 'them', '2026-01-01')")
    connection.execute("INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier) "
                       "VALUES ('r1', ?, 'g1', 'white', 'complete', 'shallow')", (user["id"],))
    for ply, mine, detail in (
        (11, 0, {"fen_before": before, "move_uci": "f6e4", "top_lines": [
            {"uci": "d8e8", "eval_cp": -20, "pv_san": ["Ke8"]}, {"uci": "f6e4", "eval_cp": -40, "pv_san": ["Nxe4"]},
            {"uci": "h7h5", "eval_cp": -300, "pv_san": ["h5"]}]}),
        (12, 1, {"fen_before": mid.fen(), "move_uci": "f1d3", "top_lines": [
            {"uci": "e5f7", "eval_cp": 400, "pv_san": ["Nxf7+", "Ke8", "Nxh8", "Bd6", "Bc4"]}]}),
    ):
        connection.execute("INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, is_book, detail) "
                           "VALUES ('r1', ?, '', ?, 'opening', 0, ?)", (ply, mine, json.dumps(detail)))
    connection.commit()

    def analyzer(fen, depth=20, multipv=5):
        board = chess.Board(fen)
        king, knight = board.king(chess.BLACK), board.piece_at(chess.F7)
        if knight and knight.piece_type == chess.KNIGHT:
            return {"top_moves": [{"move": "e8f7", "eval": 300, "pv": ["e8f7", "f1c4"]}]}
        return {"top_moves": [
            {"move": "e5f7", "eval": 400, "pv": ["e5f7", "d8e8", "f7h8", "f8d6", "f1c4"]} if king == chess.D8 else
            {"move": "e5c4", "eval": 40, "pv": ["e5c4"]}]}

    made = twins.from_games(connection, user["id"], analyzer, random.Random(1))
    row = twins.get(connection, user["id"], made)
    assert (row["game_id"], row["ply"], row["mine"], row["works_last"], row["fails_last"]) == ("g1", 12, 1, "f6e4", "d8e8")
    assert twins.shown(connection, user["id"], row)["game"]["opponent"] == "them"
    assert twins.from_games(connection, user["id"], analyzer, random.Random(1)) is None, "a game is read once"


def test_progress_is_claimed_only_when_clear():
    assert twins.progress([1] * 59)["level"] is None
    assert twins.progress([1, 0] * 30)["level"] == "early"
    assert twins.progress([1, 0, 0] * 10 + [1] * 30)["level"] == "clear"


# ── Thinking ─────────────────────────────────────────────────────────────
def _steps(q, right):
    moves = rules.read(next(b for b in thinking.bundled().values() if b["fen"] == q["fen"])["moves"])
    chosen = next(m for m, x in moves.items() if (x.loss == 0 if right else x.loss >= 10))
    # After mate there is no answer to expect.
    reply = next(iter(moves[chosen].replies), None)
    return moves, {"listed": [chosen], "chosen": chosen, "reply": reply, "sure": "sure", "seconds": 30}


def test_thinking_is_judged_step_by_step(client, connection):
    q = client.get("/api/thinking/next").json()["question"]
    assert set(q) == {"id", "fen", "last_uci", "side_to_move", "most"}
    _, body = _steps(q, right=False)
    assert client.post(f"/api/thinking/{q['id']}", json={**body, "sure": "very"}).status_code == 400
    r = client.post(f"/api/thinking/{q['id']}", json=body).json()
    assert (r["right"], r["on_list"], r["cause"]) == (False, False, "unseen") and r["rule"] and r["about"]
    assert r["summary"]["causes"][0]["times"] == 1 and r["summary"]["usual"] is None
    assert r["summary"]["sure"]["sure"] == {"asked": 1, "right": 0}
    card = connection.execute("SELECT * FROM practice_cards").fetchone()
    assert card["ref"].startswith("thinking:") and card["line"].split()[0] == r["best_uci"]
    assert client.post(f"/api/thinking/{q['id']}", json=body).status_code == 400, "answered once"
    other = client.get("/api/thinking/next").json()["question"]
    assert other["fen"] != q["fen"]
    r = client.post(f"/api/thinking/{other['id']}", json=_steps(other, right=True)[1]).json()
    assert r["right"] and r["cause"] is None and r["summary"]["right"] == 1


def test_boards_of_one_exercise_are_not_asked_in_another(client, connection):
    q = client.get("/api/thinking/next").json()["question"]
    pair = client.get("/api/twins/next").json()["question"]
    seen = followups.seen_boards(connection, _user(connection)["id"])
    assert {practice_board(q["fen"]), practice_board(pair["fen"])} <= seen


def practice_board(fen):
    return " ".join(fen.split()[:3])


# ── The session ──────────────────────────────────────────────────────────
def _items(client, connection, answers=12, focus="endgame"):
    """Go through a session, answering whatever comes, and return its kinds."""

    client.post("/api/today/setup", json={"rating": 1200, "goal": focus, "minutes": 45})
    kinds, last = [], {}
    for _ in range(answers):
        q = client.post("/api/today/next", json=last).json()["question"]
        if q is None:
            break
        kinds.append((q["part"], q["kind"]))
        if q["kind"] == "think":
            board = client.get(f"/api/thinking/{q['ref']}").json()["question"]
            client.post(f"/api/thinking/{q['ref']}", json=_steps(board, right=True)[1])
        elif q["kind"] == "twin":
            client.post(f"/api/twins/{q['ref']}", json={"works": True})
            client.post(f"/api/twins/{q['ref']}/prove", json={})
        elif q["kind"] == "new":
            client.post(f"/api/today/items/{q['item']}/skip", json={"seconds": 60})
        last = {"after": q["item"], "seconds": 60}
    return kinds


def test_a_session_has_twins_and_shown_thinking(client, connection):
    kinds = _items(client, connection)
    mixed = [kind for part, kind in kinds if part == "mixed"]
    assert mixed[:4] == ["think", "twin", "think", "new"]
    rows = connection.execute("SELECT kind, correct, seconds FROM session_items WHERE kind IN ('think', 'twin') AND done_at IS NOT NULL").fetchall()
    assert all(r["seconds"] == 60 for r in rows) and all(r["correct"] == 1 for r in rows if r["kind"] == "think")
    assert any(r["correct"] is not None for r in rows if r["kind"] == "twin")


def test_not_now_leaves_a_board_unanswered(client, connection):
    client.post("/api/today/setup", json={"rating": 1200, "goal": "endgame", "minutes": 25})
    last = {}
    while True:
        q = client.post("/api/today/next", json=last).json()["question"]
        if q["kind"] == "think":
            break
        if q["kind"] == "new":
            client.post(f"/api/today/items/{q['item']}/skip", json={"seconds": 30})
        last = {"after": q["item"], "seconds": 30}
    after_it = client.post("/api/today/next", json={"after": q["item"], "seconds": 5}).json()["question"]
    assert after_it["item"] != q["item"]
    row = connection.execute("SELECT correct, done_at FROM session_items WHERE id = ?", (q["item"],)).fetchone()
    assert row["correct"] is None and row["done_at"]


def test_a_clear_habit_changes_the_session_and_its_rule(client, connection, monkeypatch):
    monkeypatch.setattr(thinking, "habit", lambda connection, user_id: "reply")
    assert [k for p, k in _items(client, connection) if p == "mixed"][:3] == ["twin", "think", "twin"]
    session = connection.execute("SELECT * FROM daily_sessions").fetchone()
    ending = today.ending(connection, session)
    assert ending["rule"] == thinking.CAUSES["reply"].rule and ending["thinking"] == thinking.CAUSES["reply"].name


def test_only_a_clear_habit_counts(client, connection):
    user_id = _user(connection)["id"]
    for n in range(40):
        connection.execute(
            "INSERT INTO thinking (user_id, ref, kind, fen, right, on_list, cause, sure, answered_at) "
            "VALUES (?, ?, 'quiet', '', 0, 0, ?, 'guess', '2026-01-01')",
            (user_id, f"t{n}", "unseen" if n < 28 else "reply" if n < 34 else "judged"))
    assert thinking.habit(connection, user_id) == "unseen"
    connection.execute("UPDATE thinking SET cause = CASE id % 3 WHEN 0 THEN 'unseen' WHEN 1 THEN 'reply' ELSE 'judged' END")
    assert thinking.habit(connection, user_id) is None


def test_a_missed_board_is_asked_again_in_practice(client, connection):
    q = client.get("/api/thinking/next").json()["question"]
    client.post(f"/api/thinking/{q['id']}", json=_steps(q, right=False)[1])
    row = connection.execute("SELECT * FROM practice_cards").fetchone()
    one = next(b for b in thinking.bundled().values() if b["fen"] == q["fen"])
    for good in one["keeps"][1:2]:
        assert practice.answer(connection, row["user_id"], row, good, None)["status"] == "solved"
