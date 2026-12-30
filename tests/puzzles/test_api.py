from pathlib import Path
from typing import Any

import chess
import pytest
from fastapi.testclient import TestClient

from server import db
from server.main import create_app


START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def test_get_user_auto_provisions_singleton(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    first = client.get("/api/user")
    second = client.get("/api/user")

    assert first.status_code == 200
    assert first.json() == {"rating": 1500}
    assert second.json() == first.json()

    with db.connect(tmp_path / "trainer.db") as connection:
        count = connection.execute("SELECT COUNT(*) FROM users").fetchone()[0]
    assert count == 1


def test_next_puzzle_hides_classification(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    insert_position(db_path, classification="quiet")
    client = make_client(tmp_path, db_path)

    response = client.get("/api/puzzle/next")

    assert response.status_code == 200
    payload = response.json()
    assert payload["fen"] == START_FEN
    assert payload["side_to_move"] == "w"
    assert "classification" not in payload
    assert "position_classification" not in payload


def test_tactical_one_move_puzzle_solved(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(
        db_path,
        classification="tactical",
        solution_moves="e2e4",
    )
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()

    response = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "e2e4", "step": 0},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "solved"
    assert payload["solved"] is True
    assert payload["grade"] == "best"
    assert payload["best_move"] == "e4"
    assert payload["solution_line"] == "e4"
    assert payload["opponent_move"] is None
    assert payload["opponent_move_uci"] is None
    assert payload["user_rating_after"] > 1550  # a new account moves quickly


def test_attempt_exposes_puzzle_rating_and_opening(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(
        db_path,
        classification="tactical",
        solution_moves="e2e4",
        opening_tag="london",
    )
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()

    response = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "e2e4", "step": 0},
    )

    assert response.status_code == 200
    payload = response.json()
    # position_rating reflects the puzzle's difficulty at attempt time (pre-drift).
    assert payload["position_rating"] == 1500
    assert payload["opening_tag"] == "london"


def test_tactical_two_move_puzzle_solved_with_opponent_reply(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(
        db_path,
        classification="tactical",
        solution_moves="e2e4 e7e5",
    )
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()

    response = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "e2e4", "step": 0},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "solved"
    assert payload["solved"] is True
    assert payload["best_move"] == "e4"
    assert payload["solution_line"] == "e4 e5"
    assert payload["opponent_move"] == "e5"
    assert payload["opponent_move_uci"] == "e7e5"
    assert payload["user_rating_after"] > 1550  # a new account moves quickly

    with db.connect(db_path) as connection:
        attempts = connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
    assert attempts == 1


def test_tactical_three_move_puzzle_continue_then_solved(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(
        db_path,
        classification="tactical",
        solution_moves="e2e4 e7e5 g1f3",
    )
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()

    first = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "e2e4", "step": 0},
    )
    assert first.status_code == 200
    first_payload = first.json()
    assert first_payload["status"] == "continue"
    assert first_payload["opponent_move"] == "e5"
    assert first_payload["opponent_move_uci"] == "e7e5"
    assert first_payload["next_step"] == 2
    assert first_payload["solved"] is False
    assert first_payload["user_rating_after"] == 1500  # unchanged on continue

    # No DB writes on continue
    with db.connect(db_path) as connection:
        mid_attempts = connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
        mid_user = connection.execute(
            "SELECT * FROM users WHERE username = ?", (db.SINGLETON_USERNAME,)
        ).fetchone()
    assert mid_attempts == 0
    assert mid_user["rating"] == 1500

    second = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "g1f3", "step": 2},
    )
    assert second.status_code == 200
    second_payload = second.json()
    assert second_payload["status"] == "solved"
    assert second_payload["solved"] is True
    assert second_payload["best_move"] == "Nf3"
    assert second_payload["solution_line"] == "e4 e5 Nf3"
    assert second_payload["user_rating_after"] > 1550

    with db.connect(db_path) as connection:
        final_attempts = connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
    assert final_attempts == 1  # exactly one row for the whole puzzle


def test_tactical_wrong_move_fails_immediately(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(
        db_path,
        classification="tactical",
        solution_moves="e2e4 e7e5 g1f3",
    )
    client = make_client(tmp_path, db_path)
    # Tactical FAILED runs one short refutation analysis so the UI can show the
    # engine's response to the bad move.
    client.app.state.analyze_fn = FakeAnalyzer([
        {"top_moves": [{"move": "g8f6", "eval": -25, "pv": ["g8f6"]}]},
    ])

    response = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "d2d4", "step": 0},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "failed"
    assert payload["solved"] is False
    assert payload["grade"] == "blunder"
    assert payload["best_move"] == "e4"
    assert payload["solution_line"] == "e4 e5 Nf3"  # full intended line
    assert payload["user_rating_after"] < 1450
    assert payload["refutation"] == "Nf6"
    assert payload["refutation_uci"] == "g8f6"


def test_quiet_attempt_returns_top_lines_with_evals(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="quiet")
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = FakeAnalyzer([
        # First call (multipv=3) — top 3 candidates on the original position
        {
            "top_moves": [
                {"move": "e2e4", "eval": 60, "pv": ["e2e4", "e7e5", "g1f3"]},
                {"move": "d2d4", "eval": 40, "pv": ["d2d4", "d7d5"]},
                {"move": "g1f3", "eval": 25, "pv": ["g1f3", "g8f6"]},
            ]
        },
        # Second call (multipv=1) — resulting position eval after user move
        {"top_moves": [{"move": "e7e5", "eval": -35, "pv": ["e7e5"]}]},
    ])

    response = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "e2e4", "step": 0},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "graded"
    assert payload["solved"] is True
    # The engine's own first choice costs nothing, whatever a second search says.
    assert payload["grade"] == "best"
    assert payload["eval_loss"] == 0.0
    assert payload["best_move"] == "e4"
    assert payload["position_classification"] == "quiet"

    top_lines = payload["top_lines"]
    assert len(top_lines) == 3
    assert top_lines[0] == {
        "move_san": "e4",
        "eval_cp": 60,
        "pv_san": "e4 e5 Nf3",
    }
    assert top_lines[1]["move_san"] == "d4"
    assert top_lines[1]["eval_cp"] == 40
    assert top_lines[2]["move_san"] == "Nf3"


def test_quiet_blunder_returns_refutation(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="quiet")
    client = make_client(tmp_path, db_path)
    # Best move scores +60; user's move leaves opponent at +200 (= -200 for us).
    # eval_loss = 60 - (-200) = 260 → "mistake", not solved → refutation expected.
    client.app.state.analyze_fn = FakeAnalyzer([
        {
            "top_moves": [
                {"move": "e2e4", "eval": 60, "pv": ["e2e4"]},
                {"move": "d2d4", "eval": 40, "pv": ["d2d4"]},
                {"move": "g1f3", "eval": 25, "pv": ["g1f3"]},
            ]
        },
        {"top_moves": [{"move": "e7e5", "eval": 200, "pv": ["e7e5"]}]},
    ])

    response = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "a2a3", "step": 0},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "graded"
    assert payload["solved"] is False
    assert payload["refutation"] == "e5"
    assert payload["refutation_uci"] == "e7e5"


def test_attempt_rejects_illegal_move(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path)
    client = make_client(tmp_path, db_path)

    response = client.post(
        f"/api/puzzle/{position_id}/attempt",
        json={"move": "e2e5", "step": 0},
    )

    assert response.status_code == 400
    with db.connect(db_path) as connection:
        count = connection.execute("SELECT COUNT(*) FROM attempts").fetchone()[0]
    assert count == 0


def test_root_serves_frontend(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    response = client.get("/")

    assert response.status_code == 200
    # The merged ChessMax index contains the trainer markup.
    assert "ChessMax" in response.text
    assert "view-train" in response.text


def test_playout_capabilities_endpoint(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    response = client.get("/api/playout/capabilities")
    assert response.status_code == 200
    payload = response.json()
    assert payload["fallback_engine"] == "stockfish"
    assert payload["supported_ratings"] == [
        1100, 1300, 1500, 1700, 1900, 2000, 2100, 2200, 2300, 2400, 2500, 2600,
    ]


def test_only_installed_opponents_above_1900_are_offered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client = make_client(tmp_path)
    offered = lambda: client.get("/api/playout/capabilities").json()["offered_ratings"]  # noqa: E731

    monkeypatch.setattr("server.maia._maia3_installed", lambda: False)
    assert offered() == [1100, 1300, 1500, 1700, 1900]
    monkeypatch.setattr("server.maia._maia3_installed", lambda: True)
    assert offered()[-1] == 2600


def test_playout_start_move_end_roundtrip(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="quiet")
    client = make_client(tmp_path, db_path)
    client.app.state.playout_move_fn = FakePlayoutMover(["e7e5", "b8c6"])
    client.app.state.analyze_fn = FlatAnalyzer()

    board = chess.Board(START_FEN)
    board.push(chess.Move.from_uci("e2e4"))

    start = client.post(
        "/api/playout/start",
        json={
            "position_id": position_id,
            "maia_rating": 1520,
            "fen": board.fen(),
            "user_color": "w",
        },
    )
    assert start.status_code == 200
    start_payload = start.json()
    assert start_payload["status"] == "active"
    assert start_payload["maia_move"] == "e7e5"
    assert start_payload["engine"] == "stockfish"
    assert start_payload["move_list"] == ["e7e5"]

    move = client.post(
        f"/api/playout/{start_payload['playout_id']}/move",
        json={"move": "g1f3"},
    )
    assert move.status_code == 200
    move_payload = move.json()
    assert move_payload["status"] == "active"
    assert move_payload["maia_move"] == "b8c6"
    assert move_payload["move_list"] == ["e7e5", "g1f3", "b8c6"]

    end = client.post(f"/api/playout/{start_payload['playout_id']}/end")
    assert end.status_code == 200
    end_payload = end.json()
    assert "Chess Trainer Playout" in end_payload["final_pgn"]
    # Stopped early: nobody won, lost or drew.
    assert end_payload["result"] == "ended"
    playouts = client.get("/api/stats").json()["playouts"]
    assert (playouts["total"], playouts["draws"], playouts["unfinished"]) == (0, 0, 1)

    with db.connect(db_path) as connection:
        archived = connection.execute("SELECT COUNT(*) FROM playouts").fetchone()[0]
        active = connection.execute("SELECT COUNT(*) FROM playout_sessions").fetchone()[0]
    assert archived == 1
    assert active == 0


def test_playout_takeback_undoes_last_turn(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="quiet")
    client = make_client(tmp_path, db_path)
    client.app.state.playout_move_fn = FakePlayoutMover(["e7e5", "b8c6"])

    board = chess.Board(START_FEN)
    board.push(chess.Move.from_uci("e2e4"))
    start = client.post(
        "/api/playout/start",
        json={
            "position_id": position_id,
            "maia_rating": 1500,
            "fen": board.fen(),
            "user_color": "w",
        },
    )
    assert start.status_code == 200
    playout_id = start.json()["playout_id"]

    move = client.post(f"/api/playout/{playout_id}/move", json={"move": "g1f3"})
    assert move.status_code == 200
    assert move.json()["move_list"] == ["e7e5", "g1f3", "b8c6"]

    takeback = client.post(f"/api/playout/{playout_id}/takeback")
    assert takeback.status_code == 200
    payload = takeback.json()
    assert payload["status"] == "active"
    assert payload["undone_plies"] == 2
    assert payload["move_list"] == ["e7e5"]


def test_recent_playouts_includes_replay_payload(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="quiet")
    client = make_client(tmp_path, db_path)

    with db.connect(db_path) as connection:
        user = db.get_singleton_user(connection)
        pgn = """[Event "Chess Trainer Playout"]
[Site "Local"]
[Result "1-0"]
[FEN "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"]

1. e4 e5 2. Nf3 Nc6 1-0
"""
        connection.execute(
            """
            INSERT INTO playouts (user_id, position_id, maia_rating, result, pgn, engine)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user["id"], position_id, 1500, "win", pgn, "maia"),
        )
        connection.commit()

    response = client.get("/api/playout/recent")
    assert response.status_code == 200
    payload = response.json()
    assert len(payload["playouts"]) == 1
    first = payload["playouts"][0]
    assert first["engine"] == "maia"
    assert first["move_list"] == ["e2e4", "e7e5", "g1f3", "b8c6"]
    assert first["initial_fen"] == START_FEN


def test_stats_endpoint_returns_breakdowns(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    tactical_id = insert_position(
        db_path,
        classification="tactical",
        solution_moves="e2e4",
        opening_tag="london",
        themes="fork,pin",
    )
    quiet_id = insert_position(
        db_path,
        classification="quiet",
        opening_tag=None,
        themes=None,
    )
    client = make_client(tmp_path, db_path)

    with db.connect(db_path) as connection:
        user = db.get_singleton_user(connection)
        connection.execute(
            """
            INSERT INTO attempts (
                user_id, position_id, user_move, eval_loss, grade,
                user_rating_before, user_rating_after
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user["id"], tactical_id, "e2e4", 0.0, "best", 1500, 1510),
        )
        connection.execute(
            """
            INSERT INTO attempts (
                user_id, position_id, user_move, eval_loss, grade,
                user_rating_before, user_rating_after
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (user["id"], quiet_id, "a2a3", 220.0, "mistake", 1510, 1499),
        )
        connection.execute(
            """
            INSERT INTO playouts (user_id, position_id, maia_rating, result, pgn, engine)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (user["id"], quiet_id, 1500, "win", "[Event \"x\"]", "stockfish"),
        )
        connection.commit()

    response = client.get("/api/stats")
    assert response.status_code == 200
    payload = response.json()
    assert payload["overall"]["attempts"] == 2
    assert payload["overall"]["solved"] == 1
    assert payload["quiet"]["attempts"] == 1
    assert payload["tactical"]["attempts"] == 1
    assert payload["theme_accuracy"][0]["theme"] == "fork"
    assert payload["opening_accuracy"][0]["opening"] == "london"
    assert payload["playouts"]["wins"] == 1
    assert len(payload["rating_history"]) == 3


class FakeAnalyzer:
    def __init__(self, responses: list[dict[str, Any]]) -> None:
        self.responses = responses
        self.calls: list[dict[str, Any]] = []

    def __call__(
        self,
        fen: str,
        depth: int = 18,
        multipv: int = 1,
    ) -> dict[str, Any]:
        assert fen
        self.calls.append({"fen": fen, "depth": depth, "multipv": multipv})
        return self.responses.pop(0)


class ShouldNotBeCalled:
    def __call__(self, *args: object, **kwargs: object) -> object:
        raise AssertionError("A listed tactical move must not need Stockfish to be graded")


class FlatAnalyzer:
    def __call__(
        self,
        fen: str,
        depth: int = 18,
        multipv: int = 1,
    ) -> dict[str, Any]:
        assert fen
        return {"top_moves": [{"move": "a2a3", "eval": 0, "pv": ["a2a3"]}]}


class FakePlayoutMover:
    def __init__(self, moves: list[str]) -> None:
        self.moves = moves

    def __call__(self, fen: str, maia_rating: int) -> tuple[str | None, str]:
        assert fen
        assert maia_rating
        if not self.moves:
            return None, "stockfish"
        return self.moves.pop(0), "stockfish"


def make_client(tmp_path: Path, db_path: Path | None = None) -> TestClient:
    path = db_path or tmp_path / "trainer.db"
    # Provision the singleton 'default' row first so the test account claims it —
    # this keeps the logged-in user and any directly-seeded data on the same id.
    with db.connect(path) as connection:
        db.get_singleton_user(connection)
    client = TestClient(create_app(path))
    _authenticate(client)
    return client


def _authenticate(client: TestClient) -> None:
    """Register (or log in) a test account so the session cookie authenticates
    subsequent /api/* calls. TestClient persists cookies across requests."""
    creds = {"email": "tester@example.com", "password": "testpass"}
    if client.post("/api/auth/register", json=creds).status_code >= 400:
        client.post("/api/auth/login", json=creds)


def insert_position(
    db_path: Path,
    classification: str = "quiet",
    solution_moves: str | None = None,
    opening_tag: str | None = None,
    themes: str | None = None,
) -> int:
    with db.connect(db_path) as connection:
        cursor = connection.execute(
            """
            INSERT INTO positions (
                fen,
                side_to_move,
                source,
                classification,
                opening_tag,
                best_move,
                best_eval,
                solution_moves,
                themes,
                rating,
                rating_deviation
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                START_FEN,
                "w",
                "test",
                classification,
                opening_tag,
                "e2e4",
                60.0,
                solution_moves,
                themes,
                1500,
                None,
            ),
        )
        connection.commit()
        return int(cursor.lastrowid)


# --------------------------------------------------------------------------- #
# Regressions                                                                 #
# --------------------------------------------------------------------------- #


def _attempt(client: TestClient, position_id: int, move: str, step: int = 0) -> Any:
    return client.post(
        f"/api/puzzle/{position_id}/attempt", json={"move": move, "step": step}
    )


def _set_position(db_path: Path, position_id: int, fen: str, solution: str) -> None:
    with db.connect(db_path) as connection:
        connection.execute(
            "UPDATE positions SET fen = ?, side_to_move = ?, best_move = ?, solution_moves = ? "
            "WHERE id = ?",
            (fen, fen.split()[1], solution.split()[0], solution, position_id),
        )
        connection.commit()


def test_a_puzzle_cannot_be_answered_from_the_middle(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(
        db_path, classification="tactical", solution_moves="e2e4 e7e5 g1f3"
    )
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()
    assert _attempt(client, position_id, "g1f3", 2).status_code == 409
    assert _attempt(client, position_id, "e2e4").status_code == 200
    assert _attempt(client, position_id, "g1f3", 2).json()["status"] == "solved"


def test_only_the_first_try_is_rated(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="tactical", solution_moves="e2e4")
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = FlatAnalyzer()
    failed = _attempt(client, position_id, "d2d4").json()
    again = _attempt(client, position_id, "e2e4").json()
    assert failed["rated"] is True and again["rated"] is False
    assert again["user_rating_after"] == failed["user_rating_after"]
    assert client.get("/api/stats").json()["overall"]["attempts"] == 1


def test_solving_never_rewrites_the_puzzle(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(
        db_path, classification="tactical", solution_moves="e2e4 e7e5 g1f3"
    )
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()
    _attempt(client, position_id, "e2e4")
    _attempt(client, position_id, "g1f3", 2)
    with db.connect(db_path) as connection:
        row = connection.execute("SELECT best_move, best_eval, rating FROM positions").fetchone()
    assert tuple(row) == ("e2e4", 60.0, 1500)


def test_any_mate_solves_the_puzzle(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="tactical", solution_moves="e2e4")
    # Two mates on the back rank: Ra8# is listed, Qe8# is just as mate.
    _set_position(db_path, position_id, "6k1/5ppp/8/8/8/8/4Q3/R5K1 w - - 0 1", "a1a8")
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()
    body = _attempt(client, position_id, "e2e8").json()
    assert body["status"] == "solved" and body["alternative"] is True


def test_an_equally_winning_move_is_accepted_and_a_weaker_one_is_not(tmp_path: Path) -> None:
    def run(name: str, reply_cp: int) -> str:
        db_path = tmp_path / name
        position_id = insert_position(db_path, classification="tactical", solution_moves="e2e4")
        client = make_client(tmp_path, db_path)
        start = chess.Board(START_FEN).fen()
        client.app.state.analyze_fn = lambda fen, **kw: {
            "top_moves": [{"move": "e2e4" if fen == start else "e7e5",
                           "eval": 700 if fen == start else reply_cp, "pv": []}]
        }
        return _attempt(client, position_id, "d2d4").json()["status"]

    assert run("a.db", -690) == "solved"
    # About four points of winning chances behind the best: inside the loosened margin.
    assert run("c.db", -590) == "solved"
    assert run("b.db", -300) == "failed"


def test_a_miss_reports_the_eval_the_grade_and_both_lines(tmp_path: Path) -> None:
    def run(name: str, reply_cp: int) -> dict:
        db_path = tmp_path / name
        position_id = insert_position(db_path, classification="tactical", solution_moves="e2e4")
        client = make_client(tmp_path, db_path)
        start = chess.Board(START_FEN).fen()
        client.app.state.analyze_fn = lambda fen, **kw: {
            "top_moves": [{"move": "e2e4" if fen == start else "e7e5",
                           "eval": 300 if fen == start else reply_cp,
                           "pv": ["e2e4"] if fen == start else ["e7e5"]}]
        }
        return _attempt(client, position_id, "a2a3").json()

    miss = run("miss.db", 100)  # the opponent to move is 100 down, so the player is 100 up
    assert miss["status"] == "failed"
    assert miss["eval_before"] == 300 and miss["eval_after"] == -100
    assert miss["grade"] == "blunder" and miss["win_loss"] > 20
    assert miss["played_line"].startswith("a3 e5") and miss["played_pv"][:2] == ["a2a3", "e7e5"]
    assert miss["solution_line"] == "e4"

    slip = run("slip.db", -290)
    assert slip["grade"] == "excellent" and slip["win_loss"] < 2


def test_without_an_engine_a_miss_is_shown_ungraded(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="tactical", solution_moves="e2e4")
    client = make_client(tmp_path, db_path)

    def no_engine(*args: object, **kwargs: object) -> dict:
        raise RuntimeError("no Stockfish")

    client.app.state.analyze_fn = no_engine
    body = _attempt(client, position_id, "a2a3").json()
    assert body["status"] == "failed"
    assert body["eval_before"] is None and body["eval_after"] is None
    assert body["played_line"] == "a3"


def test_a_quiet_move_that_ends_the_game_is_graded(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="quiet")
    _set_position(db_path, position_id, "6k1/5ppp/8/8/8/8/8/R5K1 w - - 0 1", "a1a8")
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = FakeAnalyzer(
        [{"top_moves": [{"move": "a1a8", "eval": 99999, "pv": ["a1a8"]}]}]
    )
    body = _attempt(client, position_id, "a1a8")
    assert body.status_code == 200, body.text
    assert body.json()["solved"] is True


def test_playouts_see_a_threefold_repetition(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    client.app.state.playout_move_fn = FakePlayoutMover(["g8f6", "f6g8"] * 6)
    start = client.post(
        "/api/playout/start",
        json={"maia_rating": 1500, "fen": START_FEN, "user_color": "w"},
    ).json()  # no position_id: a playout can start from any legal position
    status = "active"
    for move in ["g1f3", "f3g1"] * 6:
        body = client.post(
            f"/api/playout/{start['playout_id']}/move", json={"move": move}
        ).json()
        status = body["status"]
        if status != "active":
            break
    assert (status, body["result"]) == ("draw", "draw")


def test_quiet_ratings_and_tactical_ratings_are_separate(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="tactical", solution_moves="e2e4")
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()
    _attempt(client, position_id, "e2e4")
    ratings = client.get("/api/stats").json()["puzzle_ratings"]
    assert ratings["tactical"]["rating"] > ratings["quiet"]["rating"]
    assert ratings["tactical"]["deviation"] < ratings["quiet"]["deviation"]


def test_a_hint_shows_a_square_and_makes_the_answer_unrated(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="tactical", solution_moves="e2e4")
    client = make_client(tmp_path, db_path)
    hint = client.post(f"/api/puzzle/{position_id}/hint", json={"step": 0})
    assert hint.json() == {"square": "e2"}
    solved = _attempt(client, position_id, "e2e4").json()
    assert solved["solved"] is True and solved["rated"] is False


def test_showing_the_answer_counts_as_a_miss_and_queues_the_puzzle(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    position_id = insert_position(db_path, classification="tactical", solution_moves="e2e4")
    client = make_client(tmp_path, db_path)
    client.app.state.analyze_fn = ShouldNotBeCalled()
    shown = client.post(f"/api/puzzle/{position_id}/reveal", json={"step": 0}).json()
    assert shown["status"] == "failed" and shown["rated"] is True
    assert shown["solution_uci"] == ["e2e4"]
    assert client.get("/api/practice/summary").json()["by_kind"]["puzzle"]["total"] == 1


def test_health_reports_parts_without_a_login_or_paths(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    client.cookies.clear()
    body = client.get("/api/health").json()
    assert body["database"] is True
    assert set(body) >= {"stockfish", "maia", "maia_ratings"}
    assert not any("/" in str(value) for value in body.values())


def test_training_overview_covers_every_mode(tmp_path: Path) -> None:
    body = make_client(tmp_path).get("/api/training").json()
    assert set(body["modes"]) == {
        "evalhold", "defense", "endgame", "forced", "guess", "mistakes", "practice", "playout",
        "threats", "safe", "twins", "thinking", "debrief", "plans", "lessons",
    }
    assert "recommended" not in body  # only Today says what to do next


def test_quiet_results_agree_with_practice_stats_and_replays(tmp_path):
    from server import practice

    path = tmp_path / "trainer.db"
    client = make_client(tmp_path, path)
    for before, after, solved in ((0, -90, False), (800, 650, True)):
        pid = insert_position(path)

        def analyze(fen, *, depth, multipv=1):
            return {"top_moves": [{"move": "e2e4", "eval": before}
                                  if chess.Board(fen).turn else {"move": "e7e5", "eval": -after}]}

        client.app.state.analyze_fn = analyze
        result = client.post(f"/api/puzzle/{pid}/attempt", json={"move": "d2d4"}).json()
        assert result["solved"] is solved
        assert (result["win_loss"] <= 5) is solved
        assert practice.near_best(START_FEN, "d2d4", analyze) is solved
        assert client.get("/api/stats").json()["quiet"]["solved"] == int(solved)
    replay = client.get("/api/puzzle/next").json()
    assert replay["replay"] and replay["position_id"] != pid
    assert client.get(f"/api/puzzle/next?exclude={replay['position_id']}").json()["position_id"] == pid
    assert not client.post(f"/api/puzzle/{pid}/attempt", json={"move": "e2e4"}).json()["rated"]
