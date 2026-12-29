"""Lessons on structures, attacks, themes and openings; drills; and what fits the player."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import chess
import pytest
from fastapi.testclient import TestClient

from core import courses
from server import db, followups, lesson_drills, lessons, practice, today
from server.main import create_app

CARO = "1. e4 c6 2. d4 d5 3. e5 Bf5 4. Nf3 e6 5. Be2 Nd7 6. O-O h6 7. Nbd2 Ne7 8. Nb3 Nc8 9. a4 Be7 10. a5 a6 *"


def analyze(fen: str, depth: int = 16, multipv: int = 1) -> dict[str, Any]:
    """Level, unless a queen is gone. Always the first legal move."""

    board = chess.Board(fen)
    queens = len(board.pieces(chess.QUEEN, board.turn)) - len(board.pieces(chess.QUEEN, not board.turn))
    move = next(iter(board.legal_moves)).uci()
    return {"top_moves": [{"move": move, "eval": 900 * queens, "pv": [move]}]}


@pytest.fixture
def path(tmp_path: Path) -> Path:
    path = tmp_path / "t.db"
    db.connect(path).close()
    return path


@pytest.fixture
def client(path: Path) -> TestClient:
    app = create_app(path)
    app.state.human_policy_fn = lambda: None
    app.state.analyze_fn = analyze
    client = TestClient(app, raise_server_exceptions=False)
    client.post("/api/auth/register", json={"email": "a@x.com", "password": "secret1"})
    return client


@pytest.fixture
def connection(client: TestClient, path: Path) -> Iterator[sqlite3.Connection]:
    connection = db.connect(path)
    yield connection
    connection.close()


def add_games(connection: sqlite3.Connection, pgn: str = CARO, count: int = 3, color: str = "black") -> None:
    for n in range(count):
        connection.execute(
            "INSERT INTO games (game_id, source, pgn, white_name, black_name, result, played_at) "
            "VALUES (?, 'pgn', ?, 'Ann', 'Ben', '0-1', ?)", (f"g{n}{color}", pgn, f"2026-01-0{n + 1}T00:00:00Z"),
        )
        connection.execute(
            "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier) "
            "VALUES (?, 1, ?, ?, 'complete', 'shallow')", (f"r{n}{color}", f"g{n}{color}", color),
        )
    connection.commit()


def open_(client: TestClient, key: str) -> dict[str, Any]:
    response = client.post(f"/api/lessons/{key}/open")
    assert response.status_code == 200, response.text
    return response.json()


def solve(client: TestClient, url: str, asked: str, right: bool = True, **body: Any) -> dict[str, Any]:
    """Answer a board, move by move when it asks for a line."""

    question = courses.question_at(asked)
    assert question is not None
    so_far: list[str] = []
    while True:
        if right:
            move = question["line"][len(so_far)] if "line" in question else question["best"]
        else:
            good = question.get("keeps") or [question["line"][0]]
            move = next(
                m.uci() for m in chess.Board(asked).legal_moves
                if m.uci() not in good and not _mates(chess.Board(asked), m)
            )
        response = client.post(url, json={"move": move, "so_far": so_far, **body})
        assert response.status_code == 200, response.text
        result = response.json()
        if result["status"] != "continue":
            assert result["correct"] is right
            return result
        so_far += [move, result["reply_uci"]]


def _mates(board: chess.Board, move: chess.Move) -> bool:
    board.push(move)
    return board.is_checkmate()


def finish(client: TestClient, key: str, right: bool = True) -> dict[str, Any]:
    state = open_(client, key)
    while state["step"] != "done":
        run = f"/api/lessons/runs/{state['run']}"
        if state["step"] in ("before", "after"):
            state = solve(client, f"{run}/answer", state["question"]["fen"], right)["state"]
        else:
            state = client.post(f"{run}/step", json={"done": state["step"], "slips": None}).json()
    return state


@pytest.mark.parametrize("kind", courses.KINDS[:4])
def test_a_lesson_of_every_kind_goes_through_its_own_parts(client: TestClient, kind: str) -> None:
    key = courses.of_kind(kind)[0]
    state = open_(client, key)
    assert state["lesson"]["parts"] == courses.catalog()[key]["parts"]
    assert "line" not in state["question"], "the answer stays on the server"
    done = finish(client, key)
    assert done["after"] == {"asked": 3, "right": 3} and done["lesson"]["kind"] == kind


def test_a_whole_line_is_asked_move_by_move(client: TestClient) -> None:
    key = next(k for k in courses.of_kind("theme") if any(len(q["line"]) == 3 for q in courses.questions(k)))
    question = next(q for q in courses.questions(key) if len(q["line"]) == 3)
    url = f"/api/lessons/{key}/drill"
    first, reply, last = question["line"]
    going = client.post(url, json={"fen": question["fen"], "move": first}).json()
    assert (going["status"], going["reply_uci"]) == ("continue", reply)
    # Moves of another board are refused, and nothing is kept until the line is over.
    assert client.post(url, json={"fen": question["fen"], "move": last, "so_far": [last, reply]}).status_code == 400
    over = client.post(url, json={"fen": question["fen"], "move": last, "so_far": [first, reply]}).json()
    assert over["correct"] and over["score"] == {"asked": 1, "right": 1}


def test_a_structure_is_played_on_against_stockfish(client: TestClient) -> None:
    key = next(k for k in courses.of_kind("structure") if "play" in courses.catalog()[k]["parts"])
    fen = courses.drill(key)["fen"]
    board, moves = chess.Board(fen), []
    for n in range(courses.PLAY_MOVES):
        move = next(iter(board.legal_moves)).uci()
        result = lessons.play_on(key, [*moves, move], analyze)
        if result["status"] == "slip":
            assert result["loss"] > 10 and result["best_san"]
            break
        moves += [move, result["reply_uci"]]
        board = chess.Board(result["fen"])
        assert result["status"] == ("done" if n == courses.PLAY_MOVES - 1 else "continue")
    with pytest.raises(lessons.NoJudge):
        lessons.play_on(key, [next(iter(chess.Board(fen).legal_moves)).uci()], lambda *a, **k: {"top_moves": []})


def test_a_move_that_costs_too_much_is_a_slip() -> None:
    key = next(k for k in courses.of_kind("structure") if "play" in courses.catalog()[k]["parts"])
    board = chess.Board(courses.drill(key)["fen"])

    def judge(fen: str, depth: int = 16, multipv: int = 1) -> dict[str, Any]:
        # Level before the move, winning for the other side after it.
        move = next(iter(chess.Board(fen).legal_moves)).uci()
        return {"top_moves": [{"move": move, "eval": 0 if fen == board.fen() else 400, "pv": [move]}]}

    result = lessons.play_on(key, [next(iter(board.legal_moves)).uci()], judge)
    assert result["status"] == "slip" and result["loss"] > 10


def test_lessons_for_the_players_openings_come_with_the_reason(client: TestClient, connection) -> None:
    assert client.get("/api/lessons").json()["mine"] == []
    assert client.get("/api/lessons/mine/drill").json()["board"] is None
    add_games(connection)
    body = client.get("/api/lessons").json()
    of = {one["key"]: one for one in body["lessons"]}
    mine = [of[key] for key in body["mine"]]
    opening = next(one for one in mine if one["kind"] == "opening")
    assert opening["name"].startswith("Caro-Kann Defense") and opening["color"] == "black"
    assert opening["why"]["games"] == 3
    assert "plan-advance_chain-against" in body["mine"]
    # Two games are not an opening of theirs yet.
    assert all("Caro" in one["name"] for one in mine if one["kind"] == "opening")


def test_a_repertoire_is_enough_without_games(client: TestClient, connection) -> None:
    board = chess.Board()
    for san in ("e4", "c5", "Nf3", "d6", "d4", "cxd4", "Nxd4", "Nf6", "Nc3", "a6"):
        board.push_san(san)
    columns = {r[1]: r for r in connection.execute("PRAGMA table_info(opening_nodes)")}
    values: dict[str, Any] = {n: "" if "TEXT" in r[2] else 0 for n, r in columns.items() if r[3] and r[4] is None and not r[5]}
    values.update(user_id=1, color="black", fen=board.fen())
    connection.execute(
        f"INSERT INTO opening_nodes ({','.join(values)}) VALUES ({','.join('?' * len(values))})", list(values.values())
    )
    connection.commit()
    body = client.get("/api/lessons").json()
    of = {one["key"]: one for one in body["lessons"]}
    assert "Sicilian Defense" in of[body["mine"][0]]["name"]
    plan = next(of[key] for key in body["mine"] if of[key]["kind"] == "structure")
    assert plan["why"]["opening"].startswith("Sicilian Defense: Najdorf")


def test_a_drill_brings_back_what_was_missed_and_keeps_boards_for_the_tests(client, connection) -> None:
    key = "theme-fork"
    kept = {q["fen"] for q in lessons.unseen(connection, 1, key)[:lesson_drills.KEPT]}
    url, asked = f"/api/lessons/{key}/drill", []
    for n in range(lesson_drills.BETWEEN + 3):
        fen = client.get(url).json()["board"]["fen"]
        asked.append(fen)
        solve(client, url, fen, right=n != 0, fen=fen)
    # The first was missed and is back after a few others; nothing else was asked twice.
    assert asked[lesson_drills.BETWEEN + 1] == asked[0]
    assert len(set(asked)) == len(asked) - 1
    assert not kept & set(asked)
    # The lesson never asks a board of the drill.
    assert open_(client, key)["question"]["fen"] not in asked
    assert client.get("/api/lessons/nothing/drill").status_code == 404


def test_a_drill_ends_only_when_nothing_can_be_asked(client, connection) -> None:
    key = courses.of_kind("structure")[0]
    finish(client, key)
    url = f"/api/lessons/{key}/drill"
    for _ in range(len(courses.questions(key)) + 3):
        fen = client.get(url).json()["board"]["fen"]
        solve(client, url, fen, fen=fen)


def test_the_focus_of_the_day_chooses_the_kind_of_lesson(client, connection) -> None:
    kind = lambda key: courses.catalog()[key]["kind"] if key else None  # noqa: E731
    assert kind(lessons.next_key(connection, 1, "endgame")) == "ending"
    assert kind(lessons.next_key(connection, 1, "found")) == "theme"
    assert lessons.next_key(connection, 1, "quiet") is None
    assert lessons.next_key(connection, 1, "opening") is None
    assert lessons.next_key(connection, 1, "allowed") is None
    add_games(connection)
    assert kind(lessons.next_key(connection, 1, "quiet")) == "structure"
    assert kind(lessons.next_key(connection, 1, "opening")) == "opening"
    assert today.LESSON == "lesson"


def test_boards_of_a_finished_lesson_return_later_under_its_skill(client, connection, monkeypatch) -> None:
    finish(client, "theme-fork")
    finish(client, courses.of_kind("structure")[0])
    connection.execute("UPDATE lesson_runs SET finished_at = '2026-01-01T00:00:00.000000Z'")
    connection.commit()
    user = connection.execute("SELECT * FROM users WHERE id = 1").fetchone()
    line = followups.for_skill(connection, user, "found")
    assert line["ref"] == "lesson:theme-fork" and len(line["line"].split()) % 2 == 1
    for at, uci in enumerate(line["line"].split()):
        if at % 2 == 0:
            row = followups.get(connection, 1, line["id"])
            result = followups.answer(connection, 1, row, uci, None, skill="found")
    assert result["status"] == "solved" and result["idea"] == "The fork"
    plan = followups.for_skill(connection, user, "quiet")
    known = courses.moves_known(plan["fen"])
    # Every good move counts, without an engine.
    result = followups.answer(connection, 1, plan, known["keeps"][-1], None, skill="quiet")
    assert result["status"] == "solved"


def test_a_missed_line_is_practised_as_a_line(client, connection) -> None:
    key = "theme-pin"
    state = open_(client, key)
    while state["step"] != "done":
        run = f"/api/lessons/runs/{state['run']}"
        if state["step"] == "idea":
            state = client.post(f"{run}/step", json={"done": "idea"}).json()
        else:
            state = solve(client, f"{run}/answer", state["question"]["fen"], state["step"] == "before")["state"]
    cards = connection.execute("SELECT * FROM practice_cards WHERE kind = ?", (practice.PUZZLE,)).fetchall()
    assert len(cards) == 3
    assert all(card["line"].split() == courses.question_at(card["fen"])["line"] for card in cards)
