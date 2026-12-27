"""The parts of a review that the Game Review page is built from."""

from __future__ import annotations

import io
import time
from pathlib import Path

import chess
import chess.pgn

from server.reviews import analyze_and_store, rating_from_pgn
from tests.puzzles.test_mistakes_api import make_client
from tests.vol.conftest import FakeEngine, make_info

#: Black allows the Scholar's mate with 3...Nf6.
PGN = """[White "alice"]
[Black "bob"]
[Result "1-0"]
[WhiteElo "1500"]
[BlackElo "?"]

1. e4 e5 2. Qh5 Nc6 3. Bc4 Nf6 4. Qxf7# 1-0
"""


def _engine(board: chess.Board, depth: int, multipv: int) -> list[dict]:
    """Level everywhere, except that a mate on the board is seen."""

    mate = next((m for m in board.legal_moves if board.san(m).endswith("#")), None)
    first = mate or next(iter(board.legal_moves))
    rest = 0
    if board.fullmove_number == 3 and board.turn == chess.BLACK:
        first, rest = board.parse_san("g6"), -1900
    others = [m for m in board.legal_moves if m != first][: multipv - 1]
    head = make_info(mate=1, pv=[first], turn=board.turn) if mate else make_info(
        20, pv=[first], turn=board.turn
    )
    return [head] + [
        make_info(rest, multipv=i + 2, pv=[m], turn=board.turn) for i, m in enumerate(others)
    ]


def _client(tmp_path: Path):
    client = make_client(tmp_path)

    def analyze(connection, **kwargs):
        kwargs.update(engine=FakeEngine(producer=_engine), engines=None, attach_findability_fn=None)
        analyze_and_store(connection, **{
            key: value for key, value in kwargs.items()
            if key in {
                "review_id", "pgn", "user_color", "depth_tier", "engine", "engines",
                "on_progress", "attach_findability_fn", "user_rating",
            }
        })

    client.app.state.review_analyze_fn = analyze
    return client


def _review(client, tier: str = "full", color: str = "black", pgn: str = PGN) -> dict:
    started = client.post("/api/review", json={
        "pgn": pgn, "source": "pgn", "user_color": color, "depth_tier": tier,
    }).json()
    for _ in range(100):
        got = client.get(f"/api/review/{started['review_id']}").json()
        if got["status"] == "complete":
            return got
        time.sleep(0.05)
    raise AssertionError(got)


def test_a_saved_review_explains_its_moves(tmp_path: Path) -> None:
    review = _review(_client(tmp_path))
    blunder = review["moves"][5]
    assert blunder["san"] == "Nf6" and blunder["classification"] == "blunder"
    note = blunder["note"]
    assert "Qxf7#" in note["coach"]
    assert note["expected_points_before"] > note["expected_points_after"]
    assert note["accuracy"] < 50
    # The engine's mate is stored as a mate, not as a large number of pawns.
    assert review["moves"][6]["detail"]["top_lines"][0]["mate"] == 1


def test_the_export_is_a_pgn_other_programs_can_read(tmp_path: Path) -> None:
    client = _client(tmp_path)
    review = _review(client)
    text = client.get(f"/api/review/{review['review_id']}/pgn")
    assert text.headers["content-type"].startswith("application/x-chess-pgn")
    game = chess.pgn.read_game(io.StringIO(text.text))
    assert game is not None and not game.errors
    node = list(game.mainline())[5]
    assert node.san() == "Nf6" and chess.pgn.NAG_BLUNDER in node.nags and node.comment
    assert [v.san() for v in node.parent.variations] == ["Nf6", "g6"]
    assert client.get("/api/review/missing/pgn").status_code == 404


def test_a_full_review_answers_for_a_quick_one(tmp_path: Path) -> None:
    client = _client(tmp_path)
    quick = _review(client, "shallow")
    full = _review(client, "full")
    assert quick["review_id"] != full["review_id"]
    again = client.post("/api/review", json={
        "pgn": PGN, "source": "pgn", "user_color": "black", "depth_tier": "shallow",
    }).json()
    assert (again["review_id"], again["depth_tier"]) == (full["review_id"], "full")

    other = PGN.replace("alice", "carol").replace("3. Bc4 Nf6 4. Qxf7#", "3. Bc4 g6 4. Qf3")
    _review(client, "shallow", pgn=other)
    listed = client.get("/api/reviews").json()
    assert listed["total"] == 2  # the quick look behind a full review is not a second game
    [row] = client.get("/api/reviews", params={"game_id": full["game_id"]}).json()["reviews"]
    assert row["review_id"] == full["review_id"]
    for order in ("played", "reviewed", "sharpest", "costliest"):
        rows = client.get("/api/reviews", params={"order": order}).json()["reviews"]
        assert len(rows) == 2
    assert rows[0]["review_id"] == full["review_id"]  # the game with the blunder cost most

    assert client.delete(f"/api/review/{full['review_id']}").status_code == 200
    assert client.get(f"/api/review/{quick['review_id']}").status_code == 404
    assert client.get("/api/reviews").json()["total"] == 1


def test_one_game_stays_one_game(tmp_path: Path) -> None:
    client = _client(tmp_path)
    link = '[Link "https://www.chess.com/game/live/42"]\n'
    synced = {"pgn": link + PGN, "source": "chesscom", "user_color": "black",
              "depth_tier": "shallow", "meta": {"game_id": "some-uuid"}}
    game_id = client.post("/api/review", json=synced).json()["game_id"]
    pasted = {"pgn": link + PGN, "user_color": "black", "depth_tier": "full"}
    assert client.post("/api/review", json=pasted).json()["game_id"] == game_id
    deeper = {**pasted, "pgn": PGN, "game_id": game_id}
    assert client.post("/api/review", json=deeper).json()["game_id"] == game_id
    assert client.post("/api/review", json={**pasted, "pgn": PGN}).json()["game_id"] != game_id


def test_the_rating_comes_from_the_pgn() -> None:
    assert rating_from_pgn(PGN, "white") == 1500
    assert rating_from_pgn(PGN, "black") is None


def test_checking_a_try_creates_no_card(tmp_path: Path) -> None:
    client = make_client(tmp_path)

    def analyze(fen: str, *, depth: int, multipv: int = 1):
        if fen.split()[1] == "w":
            return {"top_moves": [{"move": "e2e4", "eval": 30, "pv": ["e2e4"]}]}
        cost = 400 if "6P1" in fen else 0  # 1.g4 is the bad one
        return {"top_moves": [{"move": "e7e5", "eval": cost - 30, "pv": ["e7e5"]}]}

    client.app.state.analyze_fn = analyze
    fen = chess.STARTING_FEN

    def check(move: str):
        return client.post("/api/practice/check", json={"fen": fen, "move": move, "best": "e2e4"})

    assert check("e2e4").json() == {"solved": True, "best": True}
    assert check("d2d4").json()["solved"] is True
    assert check("g2g4").json() == {"solved": False, "best": False, "checked": True}
    assert check("e2e5").status_code == 422
    assert client.get("/api/practice/summary").json()["total"] == 0


def test_pasted_games_at_the_same_site_keep_headers_separate(tmp_path):
    client = _client(tmp_path)
    original = '[Site "https://example.org/club"]\n' + PGN
    one = _review(client, pgn=original)
    two = _review(client, pgn=original.replace("[White \"", "[White \"Other "))
    assert one["game_id"] != two["game_id"]
    assert _review(client, pgn=original)["game_id"] == one["game_id"]
    assert client.get("/api/reviews").json()["total"] == 2
