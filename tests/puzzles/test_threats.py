"""Tactics from the player's own games: sorted into sets, and asked in two steps."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import chess
import pytest

from server import db, threats
from tests.puzzles.test_mistakes_api import make_client, seed_puzzle

#: 1.f3 e5 and now 2.g4 lets the queen mate. Before it, nothing was threatened.
OPENED = "rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2"
#: Black to move, with mate on f7 threatened already.
SCHOLAR = "r1bqkbnr/pppp1ppp/2n5/4p2Q/2B1P3/8/PPPP1PPP/RNB1K1NR b KQkq - 3 3"


def after(fen: str, uci: str | None) -> str:
    board = chess.Board(fen)
    board.push(chess.Move.null() if uci is None else chess.Move.from_uci(uci))
    return board.fen()


#: position -> the engine's line. Anything else is level, with a quiet best move.
LINES = {
    after(OPENED, "g2g4"): ["d8h4"],
    after(OPENED, None): ["d7d5"],
    after(SCHOLAR, "g8f6"): ["h5f7"],
    after(SCHOLAR, None): ["h5f7"],
}


def analyze(fen: str, *, depth: int, multipv: int = 1) -> dict[str, Any]:
    if fen in LINES:
        return {"top_moves": [{"move": LINES[fen][0], "eval": 900, "pv": LINES[fen]}]}
    # Any move the opponent plays instead of the tactic leaves the player better.
    ours = fen.split()[1] == ("w" if " w " in fen else "b")
    move = next(iter(chess.Board(fen).legal_moves)).uci()
    return {"top_moves": [{"move": move, "eval": 300 if ours else 0, "pv": [move]}]}


def allowed(path: Path, fen: str, played: str, best: str, **over: Any) -> int:
    side = fen.split()[1]
    return seed_puzzle(path, **{
        "fen": fen, "side_to_move": side, "user_color": side, "user_actual_move": played,
        "best_move": best, "solution_moves": best, "bucket": "blunder", "game_id": None, **over,
    })


def test_the_move_that_allowed_it_is_shown_and_its_answer_asked_first(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    client.app.state.analyze_fn = analyze
    allowed(tmp_path / "trainer.db", OPENED, "g2g4", "e2e4")
    body = client.get("/api/practice/next?kind=mistake").json()
    card, ask = body["card"], body["card"]["ask"]
    assert (ask["form"], ask["move_san"], ask["fen"]) == ("allows", "g4", after(OPENED, "g2g4"))
    assert "d8h4" not in json.dumps(card) and "Qh4" not in json.dumps(card)

    url = f"/api/practice/{card['card_id']}/attempt"
    assert client.post(url, json={"move": "e2e4"}).status_code == 400  # not our move yet
    first = client.post(url, json={"move": "d8h4"}).json()
    assert first["status"] == "continue" and first["says"] == "Qh4# is mate."
    assert first["fen"] == OPENED
    # Half of it is not an answer: nothing is recorded until the move itself.
    assert client.get("/api/practice/summary").json()["answered_30d"] == 0
    second = client.post(url, json={"move": "e2e4"}).json()
    assert second["status"] == "solved"
    assert client.get("/api/practice/summary").json()["answered_30d"] == 1


def test_a_threat_that_was_there_is_asked_before_the_move(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    client.app.state.analyze_fn = analyze
    allowed(tmp_path / "trainer.db", SCHOLAR, "g8f6", "g7g6")
    card = client.get("/api/practice/next").json()["card"]
    # What was played in the game is not given away here.
    assert card["ask"] == {"form": "threat", "fen": after(SCHOLAR, None)}
    missed = client.post(f"/api/practice/{card['card_id']}/attempt", json={"move": "a2a3"}).json()
    assert missed["status"] == "failed" and missed["threat"] and missed["best_san"] == "Qxf7#"
    assert missed["position"] == after(SCHOLAR, None)
    # It comes back from the first question.
    assert client.get("/api/practice/next").json()["card"]["ask"]["form"] == "threat"


def test_without_an_engine_nothing_is_guessed(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    def broken(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("no engine")

    client.app.state.analyze_fn = broken
    path = tmp_path / "trainer.db"
    allowed(path, OPENED, "g2g4", "e2e4")
    card = client.get("/api/practice/next").json()["card"]
    assert card["ask"] is None
    solved = client.post(f"/api/practice/{card['card_id']}/attempt", json={"move": "e2e4"}).json()
    assert solved["status"] == "solved"
    # Known from a review, it is asked without one, about the move that was played.
    allowed(path, SCHOLAR, "g8f6", "g7g6", tactic="allowed", threat="h5f7")
    assert client.get("/api/practice/next").json()["card"]["ask"]["form"] == "allows"


def test_the_sets_are_apart_and_counted(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    client.app.state.analyze_fn = analyze
    path = tmp_path / "trainer.db"
    allowed(path, SCHOLAR, "g8f6", "g7g6")  # not sorted yet: opening a set does it
    # White takes the mate that was there: a missed one, seen from its own line.
    seed_puzzle(
        path, fen=after(SCHOLAR, "g8f6"), best_move="h5f7", solution_moves="h5f7",
        user_actual_move="b1c3", game_id=None,
    )
    seed_puzzle(path, tactic="other", user_actual_move="b1c3")

    def ask(name: str) -> dict[str, Any]:
        return client.get(f"/api/practice/next?kind=mistake&tactics={name}").json()

    sets = ask("allowed")["summary"]["mistake_sets"]
    assert {k: v["new"] for k, v in sets.items()} == {"allowed": 1, "missed": 1, "other": 1}
    assert ask("allowed")["card"]["fen"] == SCHOLAR
    assert ask("missed")["card"]["fen"] == after(SCHOLAR, "g8f6")
    assert ask("missed")["card"]["ask"] is None
    assert client.get("/api/practice/next?tactics=nonsense").status_code == 422


@pytest.mark.parametrize("stored, ply, first", [("chesscom:u1", 4, 4), ("u1", 3, 4)])
def test_older_mistakes_are_sorted_from_their_stored_review(
    tmp_path: Path, stored: str, ply: int, first: int
) -> None:
    """Reports count plies from 1 and prefix the site; scans do neither."""

    client = make_client(tmp_path)
    path = tmp_path / "trainer.db"
    puzzle = allowed(path, SCHOLAR, "g8f6", "g7g6", game_id=stored, ply_number=ply)
    with db.connect(path) as connection:
        connection.execute(
            "INSERT INTO games (game_id, source, pgn, result) VALUES ('chesscom:u1', 'chesscom', '', '1-0')"
        )
        connection.execute(
            "INSERT INTO reviews (review_id, user_id, game_id, user_color, depth_tier, status, progress) "
            "VALUES ('r', 1, 'chesscom:u1', 'black', 'quick', 'complete', 1)"
        )
        for number, fen, move, line in (
            (first, SCHOLAR, "g8f6", ["g6"]), (first + 1, after(SCHOLAR, "g8f6"), "h5f7", ["Qxf7#"]),
        ):
            detail = {
                "fen_before": fen, "move_uci": move, "top_lines": [{"san": line[0], "pv_san": line}],
            }
            connection.execute(
                "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, detail) "
                "VALUES ('r', ?, 'x', 0, 'opening', ?)",
                (number, json.dumps(detail)),
            )
    client.get("/api/practice/summary")
    with db.connect(path) as connection:
        row = connection.execute("SELECT * FROM mistake_puzzles WHERE id = ?", (puzzle,)).fetchone()
    assert (row["tactic"], row["threat"]) == ("allowed", "h5f7")


@pytest.mark.integration
def test_stockfish_tells_a_standing_threat_from_a_new_one(tmp_path: Path) -> None:
    from server.engine import EngineNotFoundError, analyze as real, resolve_engine_command

    try:
        resolve_engine_command()
    except EngineNotFoundError:
        pytest.skip("Stockfish is not installed")
    client = make_client(tmp_path)
    path = tmp_path / "trainer.db"
    ids = [allowed(path, OPENED, "g2g4", "e2e4"), allowed(path, SCHOLAR, "g8f6", "g7g6")]
    assert client is not None
    with db.connect(path) as connection:
        forms = [threats.question(connection, i, real)["form"] for i in ids]
    assert forms == ["allows", "threat"]
