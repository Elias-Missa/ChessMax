"""Facts about the analysed games, and settings that change how they are read."""

from __future__ import annotations

import json

import pytest
from fastapi.testclient import TestClient

from server import db
from server.findings import Game, Move
from server.insights_games import (
    first_slips, missed_chances, repeats, repertoire_gap, time_use,
)
from server.main import create_app

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def move(ply: int, loss: float = 0.0, **fields) -> Move:
    base = dict(
        ply=ply, mine=ply % 2 == 1, white=ply % 2 == 1, san="Nf3", uci="g1f3", loss=loss,
        win_prob=0.5, phase="middlegame", volatility=50.0, clock=60.0, spent=4.0, book=False,
        tags=(), best_uci="e2e4", best_san="e4", fen=None,
    )
    return Move(**{**base, **fields})


def game(game_id: str, moves: list[Move], outcome: str = "loss") -> Game:
    return Game(
        fact={"game_id": game_id, "review_id": game_id, "user_color": "white",
              "outcome": outcome, "opponent": "x", "opening_name": "Ruy Lopez"},
        moves=moves, low_clock=18.0,
    )


def test_the_first_slip_is_not_the_biggest_drop_of_a_lost_position() -> None:
    lost = game("a", [
        move(1, 12.0), move(3, 0.0, win_prob=0.5), move(5, 25.0, win_prob=0.5),
        move(7, 4.0, win_prob=0.25), move(9, 60.0, win_prob=0.2),
    ])
    out = first_slips([lost, game("won", [move(1, 50.0)], outcome="win")])
    assert (out["losses"], out["found"]) == (1, 1)
    assert out["games"][0]["ply"] == 5


def test_a_chance_is_missed_only_right_after_their_mistake() -> None:
    out = missed_chances([game("a", [
        move(1, 20.0), move(2, 15.0), move(3, 20.0), move(4, 0.0), move(5, 20.0), move(6, 0.0),
    ])])
    assert (out["chances"], out["missed"]) == (1, 1)
    assert (out["opponent_chances"], out["opponent_missed"]) == (3, 1)
    assert out["examples"][0]["ply"] == 3


def test_a_position_slipped_in_twice_is_a_repeat_across_move_orders() -> None:
    again = START.replace("0 1", "4 9")
    rows = repeats([
        game("a", [move(1, 15.0, fen=START)]), game("b", [move(1, 20.0, fen=again, san="a3")]),
        game("c", [move(1, 2.0, fen=START)]),
    ])
    assert len(rows) == 1
    assert rows[0]["times"] == 2 and rows[0]["played"] == ["Nf3", "a3"]


def test_time_use_measures_pace_against_the_same_game() -> None:
    moves = [move(p, spent=10.0) for p in range(1, 41, 2)]
    moves += [move(41, 30.0, spent=1.0), move(43, 0.0, spent=50.0, volatility=5.0)]
    out = time_use([game("a", moves)])
    assert (out["too_fast"]["n"], out["too_slow"]["n"]) == (1, 1)


@pytest.fixture
def client(tmp_path) -> TestClient:
    client = TestClient(create_app(tmp_path / "t.db"))
    client.post("/api/auth/register", json={"email": "a@x.com", "password": "secret1"})
    return client


def test_leaving_the_saved_repertoire_is_found(client: TestClient) -> None:
    with db.connect(client.app.state.db_path) as connection:
        user_id = connection.execute("SELECT id FROM users").fetchone()[0]
        games = [
            game("left", [move(1, 6.0, fen=START)]),
            game("kept", [move(1, 0.0, fen=START, uci="e2e4", san="e4")]),
        ]
        assert repertoire_gap(connection, user_id, games) is None
        reply = client.post("/api/opening-book/edges", json={
            "color": "white", "fen": START, "uci": "e2e4",
        })
        assert reply.status_code == 200, reply.text
        out = repertoire_gap(connection, user_id, games)
    assert (out["games_reached"], out["games_left"]) == (2, 1)
    assert out["examples"][0]["saved"] == ["e4"]


def test_settings_are_merged_and_the_zone_is_checked(client: TestClient) -> None:
    assert client.patch("/api/profile", json={"timezone": "Mars/Base"}).status_code == 422
    client.patch("/api/profile", json={"timezone": "Europe/Paris", "settings": {"a": 1, "b": 2}})
    out = client.patch("/api/profile", json={"settings": {"a": None, "c": 3}}).json()
    assert out["timezone"] == "Europe/Paris"
    assert out["settings"] == {"b": 2, "c": 3}


def test_an_old_report_is_measured_again_and_history_outlives_runs(client: TestClient) -> None:
    from tests.puzzles.test_study_plan import _seed

    with db.connect(client.app.state.db_path) as connection:
        _seed(connection)
        user_id = connection.execute("SELECT id FROM users").fetchone()[0]
        connection.execute(
            "INSERT INTO insight_runs (run_id, user_id, chesscom_handle, source, window_days, "
            "time_class, status, metrics) VALUES ('r', ?, 'me', 'chesscom', 30, 'blitz', "
            "'complete', ?)", (user_id, json.dumps({"total_loss": 1.0})),
        )
        connection.execute(
            "INSERT INTO insight_run_games (run_id, game_id) SELECT 'r', game_id FROM games"
        )
        connection.commit()
    metrics = client.get("/api/insights/r").json()["metrics"]
    assert metrics["version"] >= 2 and metrics["pro"]["findings"]

    listed = client.get("/api/insights").json()["runs"][0]
    assert listed["has_report"] is True and "metrics" not in listed

    # A time zone learned later changes every hour in the report.
    client.patch("/api/profile", json={"timezone": "Asia/Tokyo"})
    hours = {f["hour"] for f in metrics["game_explorer"]}
    moved = {f["hour"] for f in client.get("/api/insights/r").json()["metrics"]["game_explorer"]}
    assert moved == {(h + 9) % 24 for h in hours}

    with db.connect(client.app.state.db_path) as connection:
        connection.execute("DELETE FROM insight_run_games")
        connection.execute("DELETE FROM insight_runs")
        connection.commit()
    reports = client.get("/api/insights/history", params={"handle": "ME"}).json()["reports"]
    assert [r["run_id"] for r in reports] == ["r"]
    assert reports[0]["games"] == 24
