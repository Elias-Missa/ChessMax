"""Endgame lessons: the two tests, playing it out, and lessons in the daily session.

``tests/tablebase.json`` holds real answers of the tables for the two exercises
played here, so the tests need no network.
"""

from __future__ import annotations

import json
import sqlite3
import urllib.error
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import chess
import pytest
from fastapi.testclient import TestClient

from core import courses
from core import lessons as texts
from pipeline.seed_demo import add_bundled_puzzles, seed_demo_positions
from server import db, lessons, tablebase, today
from server.main import create_app

RECORDED = json.loads((Path(__file__).parents[1] / "tablebase.json").read_text())


@pytest.fixture(autouse=True)
def tables(monkeypatch: pytest.MonkeyPatch) -> None:
    def recorded(fen: str) -> Any:
        if fen not in RECORDED:
            raise urllib.error.URLError("not recorded")
        return RECORDED[fen]

    tablebase._kept.clear()
    monkeypatch.setattr(tablebase, "FETCH_JSON", recorded)
    monkeypatch.setattr(tablebase, "_failed_at", float("-inf"))


@pytest.fixture
def path(tmp_path: Path) -> Path:
    path = tmp_path / "t.db"
    connection = db.connect(path)
    seed_demo_positions(connection)
    add_bundled_puzzles(connection)
    connection.close()
    return path


@pytest.fixture
def client(path: Path) -> TestClient:
    app = create_app(path)
    app.state.human_policy_fn = lambda: None
    app.state.analyze_fn = lambda fen, depth=16, multipv=1: {"top_moves": []}
    client = TestClient(app, raise_server_exceptions=False)
    client.post("/api/auth/register", json={"email": "a@x.com", "password": "secret1"})
    return client


@pytest.fixture
def connection(client: TestClient, path: Path) -> Iterator[sqlite3.Connection]:
    connection = db.connect(path)
    yield connection
    connection.close()


def begin(client: TestClient, key: str = "front") -> dict[str, Any]:
    return client.post(f"/api/lessons/{key}/open").json()


def listed(client: TestClient, key: str) -> dict[str, Any]:
    return next(one for one in client.get("/api/lessons").json()["lessons"] if one["key"] == key)


def reply(client: TestClient, state: dict[str, Any], right: bool) -> dict[str, Any]:
    question = texts.question_at(state["question"]["fen"])
    assert question is not None
    move = question["best"] if right else next(
        m.uci() for m in chess.Board(question["fen"]).legal_moves if m.uci() not in question["keeps"]
    )
    body = client.post(f"/api/lessons/runs/{state['run']}/answer", json={"move": move}).json()
    assert body["correct"] is right
    return body


def step(client: TestClient, state: dict[str, Any], done: str, slips: int | None = None) -> dict[str, Any]:
    return client.post(f"/api/lessons/runs/{state['run']}/step", json={"done": done, "slips": slips}).json()


def take(client: TestClient, key: str, before: int, after: int) -> tuple[dict[str, Any], list[str]]:
    """A whole lesson with that many right answers. Returns the last state and every board asked."""

    state, boards = begin(client, key), []
    for right in (before, after):
        for n in range(3):
            boards.append(state["question"]["fen"])
            state = reply(client, state, n < right)["state"]
        if state["step"] == "idea":
            state = step(client, step(client, step(client, state, "idea"), "game"), "play", 1)
    return state, boards


def test_a_lesson_compares_two_tests_on_boards_never_seen(client, connection) -> None:
    state, boards = take(client, "front", 1, 3)
    assert state["step"] == "done" and state["slips"] == 1
    assert (state["before"], state["after"]) == ({"asked": 3, "right": 1}, {"asked": 3, "right": 3})
    assert state["later"] == {"asked": 0, "right": 0}
    one = listed(client, "front")
    assert one["done"] and one["after"]["right"] == 3
    # Taking it again asks other boards.
    _, again = take(client, "front", 0, 3)
    assert len({*boards, *again}) == 12
    # Only what was missed after a lesson comes back as a card.
    assert connection.execute("SELECT COUNT(*) FROM practice_cards").fetchone()[0] == 0


def test_a_board_missed_after_the_lesson_comes_back_and_every_right_move_counts(client, connection) -> None:
    take(client, "queen_pawn", 3, 2)
    card = connection.execute("SELECT * FROM practice_cards").fetchone()
    question = texts.question_at(card["fen"])
    assert question and set(question["keeps"]) == {card["line"], *card["accepted"].split()}
    # No engine is there, and none is needed.
    other = question["keeps"][-1]
    body = client.post(f"/api/practice/{card['id']}/attempt", json={"move": other}).json()
    assert body["status"] == "solved", body


def test_the_answer_to_a_miss_shows_what_punishes_it(client) -> None:
    body = reply(client, begin(client, "opposition"), False)
    assert body["result"] == "draw" and body["best_san"] and (body["reply_san"] or body["stalemate"])


def test_a_lesson_goes_on_where_it_was_left_and_steps_cannot_be_jumped(client) -> None:
    state = begin(client)
    after_one = reply(client, state, True)["state"]
    assert begin(client) == after_one and after_one["question"]["number"] == 2
    assert step(client, state, "play")["step"] == "before"
    run = f"/api/lessons/runs/{state['run']}"
    assert client.post(f"{run}/answer", json={"move": "a1a1"}).status_code == 400
    for _ in range(2):
        after_one = reply(client, after_one, True)["state"]
    assert after_one["step"] == "idea" and len(after_one["reading"]["steps"]) >= 3
    assert client.post(f"{run}/answer", json={"move": "e2e4"}).status_code == 400
    assert client.post("/api/lessons/nothing/open").status_code == 404
    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@x.com", "password": "secret1"})
    assert client.post(f"{run}/answer", json={"move": "e2e4"}).status_code == 404


def test_without_boards_left_there_is_no_test_and_no_made_up_result(client, monkeypatch) -> None:
    few = texts.questions("corner")[:2]
    monkeypatch.setattr(courses, "questions", lambda key: few)
    state = begin(client, "corner")
    for _ in range(2):
        state = reply(client, state, True)["state"]
    state = step(client, step(client, step(client, state, "idea"), "game"), "play")
    assert state["step"] == "done" and state["after"]["asked"] == 0 and state["slips"] is None


# ── Playing it out ───────────────────────────────────────────────────────


def play(client: TestClient, key: str, moves: list[str]) -> Any:
    return client.post(f"/api/lessons/runs/{begin(client, key)['run']}/play", json={"moves": moves})


def test_a_draw_is_held_against_the_reply_that_asks_most(client) -> None:
    line = ["e6d7", "e4f5"]
    first = play(client, "opposition", line[:1]).json()
    assert (first["status"], first["reply_uci"], first["source"]) == ("continue", "e4f5", "tables")
    slip = play(client, "opposition", [*line, "d7d8"]).json()
    assert (slip["status"], slip["now"], slip["reply_san"], slip["best_san"]) == ("slip", "loss", "Ke6", "Ke7")
    end = play(client, "opposition", [*line, "d7e7", "f5g6", "e7e6", "g6g5", "e6e5"]).json()
    assert end["status"] == "done"
    assert play(client, "opposition", ["e6e8"]).status_code == 400
    assert play(client, "opposition", line).status_code == 400


def test_a_win_is_done_only_when_the_new_queen_is_safe(client) -> None:
    line = ("g3f3 h5h4 f3e4 h4h5 e4d5 h5h6 d5c5 h6g7 c5b6 g7f8 b6b7 f8g8 c4c5 g8h8 c5c6 h8h7 c6c7 h7h6 "
            "b7c6 h6h5 c6d5 h5g5 c7c8q").split()
    slip = play(client, "outside", ["g3h2"]).json()
    assert (slip["status"], slip["now"], slip["reply_san"]) == ("slip", "draw", "Kxh4")
    for n in range(1, len(line) + 1, 2):
        body = play(client, "outside", line[:n]).json()
        assert body["status"] == ("done" if n == len(line) else "continue"), (n, body)


def test_the_engine_judges_when_the_tables_are_away_and_the_answer_says_so(client, monkeypatch) -> None:
    def away(_fen: str) -> Any:
        raise urllib.error.URLError("away")

    monkeypatch.setattr(tablebase, "FETCH_JSON", away)
    assert play(client, "opposition", ["e6d7"]).status_code == 503

    def engine(fen: str, depth: int = 16, multipv: int = 1) -> dict[str, Any]:
        moves = list(chess.Board(fen).legal_moves)
        return {"top_moves": [{"move": m.uci(), "eval": 0} for m in moves][:multipv]}

    client.app.state.analyze_fn = engine
    body = play(client, "opposition", ["e6d7"]).json()
    assert (body["status"], body["source"]) == ("continue", "engine")


def test_the_engine_says_won_drawn_and_lost_from_the_movers_side() -> None:
    scores = [900, 300, 100, 0, -100, -900]

    def engine(fen: str, depth: int = 16, multipv: int = 1) -> dict[str, Any]:
        moves = [m.uci() for m in chess.Board(fen).legal_moves]
        return {"top_moves": [{"move": m, "eval": s} for m, s in zip(moves, scores)]}

    judged = tablebase.by_engine("8/8/8/2p4k/2P4P/6K1/8/8 w - - 0 1", engine)
    assert judged and judged["result"] == 1
    assert [m["result"] for m in judged["moves"]] == [1, 1, 0, 0, 0, -1]


def test_the_tables_are_left_alone_after_a_failure_and_answers_are_kept(monkeypatch) -> None:
    asked = []

    def away(fen: str) -> Any:
        asked.append(fen)
        raise TimeoutError

    known = "8/8/4k3/4P3/4K3/8/8/8 b - - 0 1"
    first = tablebase.lookup(known)
    assert first and first["result"] == 0
    monkeypatch.setattr(tablebase, "FETCH_JSON", away)
    assert tablebase.lookup("8/8/8/8/8/2k5/2p5/2K5 w - - 0 1") is None
    assert tablebase.lookup("8/8/8/8/8/2k5/3p4/3K4 w - - 0 1") is None and len(asked) == 1
    # The clock of the fifty-move rule is not another position.
    assert tablebase.lookup(known.replace("0 1", "30 80")) == first
    assert tablebase.lookup(chess.STARTING_FEN) is None


# ── The daily session ────────────────────────────────────────────────────


def own_game(connection: sqlite3.Connection, n: int, fen: str, moves: str, color: str = "white") -> None:
    connection.execute(
        "INSERT INTO games (game_id, source, pgn, white_name, black_name, result, played_at) "
        "VALUES (?, 'pgn', ?, 'me', 'a rival', '1/2-1/2', datetime('now', ?))",
        (f"g{n}", f'[SetUp "1"]\n[FEN "{fen}"]\n\n{moves} 1/2-1/2', f"-{n} days"),
    )
    connection.execute(
        "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier) "
        "VALUES (?, 1, ?, ?, 'complete', 'shallow')", (f"g{n}", f"g{n}", color),
    )
    connection.commit()


def test_the_next_lesson_is_the_ending_the_players_own_games_reached(client, connection) -> None:
    assert lessons.next_key(connection, 1, "endgame") == "front"
    kings = "8/8/4k3/4P3/4K3/8/8/8 b - - 0 1"
    own_game(connection, 1, kings, "1... Kd7 2. Kf5 Ke7", color="black")
    own = lessons.own_games(connection, 1)
    assert own == {"opposition": [{"game_id": "g1", "ply": 2, "opponent": "me", "score": "drew"}]}
    assert lessons.next_key(connection, 1, "endgame") == "opposition"
    own_game(connection, 2, kings, "1... Kd7 2. Kf5 Ke7", color="white")  # the other side's task
    own = lessons.own_games(connection, 1)
    assert [g["game_id"] for g in own["opposition"]] == ["g1"] and [g["ply"] for g in own["front"]] == [1]
    # Read once.
    connection.execute("UPDATE games SET pgn = ''")
    assert lessons.own_games(connection, 1) == own


def test_an_endgame_focus_brings_one_lesson_a_day(client, connection) -> None:
    client.post("/api/today/setup", json={"rating": 1200, "goal": "endgame", "minutes": 25})
    one = client.post("/api/today/next", json={}).json()["question"]
    assert (one["kind"], one["lesson"], one["part"]) == ("lesson", "front", "focus")
    assert client.post("/api/today/next", json={}).json()["question"] == one  # after a reload
    body = client.post("/api/today/next", json={"after": one["item"], "seconds": 500}).json()
    assert body["session"]["seconds"] == 500 and body["question"]["kind"] != "lesson"
    kinds = connection.execute("SELECT COUNT(*) FROM session_items WHERE kind = 'lesson'").fetchone()[0]
    assert kinds == 1

    session = dict(connection.execute("SELECT * FROM daily_sessions").fetchone())
    connection.execute("UPDATE daily_sessions SET day = '2026-01-10'")
    for day, minutes, wanted in (("2026-01-10", 25, None), ("2026-01-11", 25, "front"),
                                 ("2026-01-11", 10, None), ("2026-01-12", 10, "front")):
        assert today.lesson_today(connection, {**session, "day": day, "minutes": minutes}, "endgame") == wanted


def test_a_finished_lesson_is_asked_again_another_day_without_saying_so(client, connection) -> None:
    client.post("/api/today/setup", json={"rating": 1200, "goal": "endgame", "minutes": 25})
    _, boards = take(client, "front", 3, 3)
    assert lessons.later_board(connection, 1) is None  # not on the same day
    connection.execute("UPDATE lesson_runs SET finished_at = '2026-01-01T10:00:00.000000Z'")
    connection.commit()
    item = client.post("/api/today/next", json={}).json()["question"]
    assert (item["kind"], item["lesson"]) == ("lesson", "opposition")  # the next one
    item = client.post("/api/today/next", json={"after": item["item"], "seconds": 0}).json()["question"]
    assert item["kind"] == "new" and item["part"] == "focus" and item["fen"] not in boards
    question = texts.question_at(item["fen"])
    assert question and question["lesson"] == "front" and "front" not in json.dumps(item)
    body = client.post(f"/api/today/items/{item['item']}/attempt", json={"move": question["keeps"][-1]}).json()
    assert body["status"] == "solved"
    assert listed(client, "front")["later"] == {"asked": 1, "right": 1}
    assert lessons.later_board(connection, 1) is None  # one a day
