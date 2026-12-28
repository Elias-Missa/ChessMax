"""The second look at a mistake: stored with a review, and given to older ones."""

from __future__ import annotations

import contextlib
import json
import re
import time
from pathlib import Path
from typing import Any

import chess
import pytest

from server import db, reviews_api
from server.findings import tactics_of
from server.game_sync import review_games
from server.reviews import (
    add_second_look,
    analyze_and_store,
    create_pending_review,
    lacks_second_look,
    move_notes,
    upsert_game,
)
from tests.puzzles.test_mistakes_api import make_client
from tests.vol.conftest import FakeEngine, make_info, requires_stockfish

#: An old trap: after 5...cxb5 the queen comes to f3, and only a knight saves the rook.
TRAP = '[White "a"]\n[Black "b"]\n[Result "*"]\n\n1. d4 d5 2. c4 dxc4 3. e3 b5 4. a4 c6 5. axb5 cxb5 6. Qf3 *'
SLIP = 9  # the index of 5...cxb5


def _boards() -> list[chess.Board]:
    board, out = chess.Board(), [chess.Board()]
    for san in "d4 d5 c4 dxc4 e3 b5 a4 c6 axb5 cxb5 Qf3".split():
        board.push_san(san)
        out.append(board.copy())
    return out


BOARDS = _boards()
BETTER = "Nf6 Nc3 a5 Be2 Bb7 Bf3 e6 bxc6 Bxc6 Nge2 Be7 O-O O-O"
WINS = "Qf3 Nc6 Qxc6+ Bd7 Qa6 e6 Nc3 Nf6 Nf3 Be7"
INSTEAD = BOARDS[SLIP].copy()
INSTEAD.push_san("Nf6")
#: What the engine shows: the score for the side to move, and its line.
KNOWN = {
    BOARDS[SLIP].fen(): (-80, BETTER),
    INSTEAD.fen(): (80, BETTER.partition(" ")[2]),
    BOARDS[SLIP + 1].fen(): (450, WINS),
    BOARDS[SLIP + 2].fen(): (-450, WINS.partition(" ")[2]),
}


def _engine(quiet: bool = False) -> FakeEngine:
    """``quiet``: the same scores, but nothing is won in the end."""

    def produce(board: chess.Board, depth: int, multipv: int) -> list[dict[str, Any]]:
        # With the pawn on b5 White stays much better, and nothing else matters.
        trapped = str(board.piece_at(chess.B5)) == "p" and board.fullmove_number > 6
        value, line = KNOWN.get(board.fen(), (450 * (1 if board.turn else -1) * trapped, ""))
        if quiet and line == WINS:
            line = "Nf3 Nf6 Nc3 Bd7 Be2 e6 O-O Be7 b3 O-O"
        scratch, pv = board.copy(), []
        for san in line.split():
            pv.append(scratch.push_san(san))
        return [make_info(value, pv=pv or list(board.legal_moves)[:1], turn=board.turn)]

    return FakeEngine(producer=produce)


@pytest.fixture
def connection(tmp_path: Path):
    conn = db.connect(tmp_path / "g.db")
    conn.execute("INSERT INTO users (username) VALUES ('u')")
    conn.commit()
    yield conn
    conn.close()


def _review(
    connection, tier: str = "shallow", engine: Any = None, game_id: str = "g"
) -> str:
    upsert_game(connection, game_id=game_id, source="pgn", pgn=TRAP, meta={})
    review_id = create_pending_review(
        connection, user_id=1, game_id=game_id, user_color="black", depth_tier=tier
    )
    analyze_and_store(
        connection, review_id=review_id, pgn=TRAP, user_color="black",
        depth_tier=tier, engine=engine or _engine(),
    )
    return review_id


def _rows(connection, review_id: str) -> list[Any]:
    return connection.execute(
        "SELECT * FROM review_moves WHERE review_id = ? ORDER BY ply", (review_id,)
    ).fetchall()


def _forget(connection, review_id: str) -> None:
    """Make it a review from before there was a second look."""

    for row in _rows(connection, review_id):
        detail = json.loads(row["detail"])
        for name in ("answer", "again", "tactics", "positions"):
            detail.pop(name, None)
        connection.execute(
            "UPDATE review_moves SET detail = ? WHERE review_id = ? AND ply = ?",
            (json.dumps(detail), review_id, row["ply"]),
        )
    connection.commit()


REASON = "It lets Qf3 win a knight. Nf6 was better."


def test_a_review_keeps_what_the_second_look_showed(connection) -> None:
    rows = _rows(connection, _review(connection))
    assert [i for i, row in enumerate(rows) if '"again"' in row["detail"]] == [SLIP]
    detail, after = json.loads(rows[SLIP]["detail"]), json.loads(rows[SLIP + 1]["detail"])
    assert detail["again"] == {"best": BETTER.split(), "reply": WINS.split()}
    note = move_notes(rows)[SLIP]
    assert note["coach"].startswith(REASON)
    assert note["shows"] == {
        "kind": "line", "fen": BOARDS[SLIP + 1].fen(), "line": WINS.split()[:4],
    }
    # The report calls it what the coach calls it, and has the opponent's line to it.
    tactic, = tactics_of(detail, after)
    assert (tactic.kind, list(tactic.line)) == ("allowed", WINS.split()[:5])


def test_an_older_review_gets_its_second_look_once(connection) -> None:
    review_id = _review(connection)
    _forget(connection, review_id)
    assert lacks_second_look(connection, review_id)
    assert move_notes(_rows(connection, review_id))[SLIP]["coach"].startswith("Nf6 was better. Winning")

    engine = _engine()
    assert add_second_look(connection, review_id, [engine])
    assert engine.walked == 0  # the game itself is not searched again
    assert move_notes(_rows(connection, review_id))[SLIP]["coach"].startswith(REASON)
    stored = connection.execute("SELECT detail_json FROM reviews").fetchone()[0]
    assert REASON in stored  # the summary quotes the coach, so it is written anew
    assert not lacks_second_look(connection, review_id)
    calls = engine.call_count
    assert not add_second_look(connection, review_id, [engine])
    assert engine.call_count == calls


def test_a_new_report_looks_again_at_games_reviewed_before(connection) -> None:
    review_id = _review(connection, game_id="chesscom:g")
    _forget(connection, review_id)
    games = [(TRAP, {"game_id": "g", "user_color": "black"})]
    result = review_games(connection, user_id=1, source="chesscom", games=games, engine=_engine())
    assert result.review_ids == [review_id] and result.new_ids == []
    assert not lacks_second_look(connection, review_id)


def test_a_full_review_offers_two_positions_where_there_is_no_short_reason(connection) -> None:
    rows = _rows(connection, _review(connection, "full", _engine(quiet=True)))
    note = move_notes(rows)[SLIP]
    assert note["coach"].startswith("Nf6 was better, but not for one short reason.")
    shows = note["shows"]
    assert shows["kind"] == "positions" and shows["better"]["line"][0] == "Nf6"
    assert shows["played"]["line"][0] == "cxb5"
    assert shows["better"]["chance"] > shows["played"]["chance"]


class _Opened:
    """An engine as a review job opens it."""

    def __init__(self) -> None:
        self.engine = _engine()

    def __enter__(self) -> FakeEngine:
        return self.engine

    def __exit__(self, *_: object) -> None:
        return None


def _open_older(tmp_path: Path) -> tuple[Any, str]:
    client = make_client(tmp_path)
    with contextlib.closing(db.connect(client.app.state.db_path)) as connection:
        review_id = _review(connection, "full")
        _forget(connection, review_id)
    return client, review_id


def _settled(client: Any, review_id: str) -> dict[str, Any]:
    for _ in range(100):
        got = client.get(f"/api/review/{review_id}").json()
        assert got["status"] == "complete"  # it can be read all the time
        if not got["busy"]:
            return got
        time.sleep(0.05)
    raise AssertionError(got)


def test_opening_an_older_review_adds_the_reasons(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    client, review_id = _open_older(tmp_path)
    monkeypatch.setattr(reviews_api, "ENGINE_FACTORY", _Opened)
    assert client.get(f"/api/review/{review_id}").json()["lacks_second_look"] is True
    asked = {"pgn": TRAP, "game_id": "g", "user_color": "black", "depth_tier": "full"}
    started = client.post("/api/review", json=asked).json()
    assert started["review_id"] == review_id and started["cached"]
    got = _settled(client, review_id)
    assert got["moves"][SLIP]["note"]["coach"].startswith(REASON)
    assert got["lacks_second_look"] is False


def test_without_an_engine_an_older_review_stays_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def missing() -> None:
        raise RuntimeError("no engine")

    client, review_id = _open_older(tmp_path)
    monkeypatch.setattr(reviews_api, "ENGINE_FACTORY", missing)
    asked = {"pgn": TRAP, "game_id": "g", "user_color": "black", "depth_tier": "full"}
    client.post("/api/review", json=asked)
    got = _settled(client, review_id)
    assert got["moves"][SLIP]["note"]["coach"].startswith("Nf6 was better.")


@pytest.mark.integration
@requires_stockfish
def test_stockfish_finds_the_reason_in_a_quick_review(connection) -> None:
    from chess_vol.engine import Engine

    with Engine() as engine:
        rows = _rows(connection, _review(connection, engine=engine))
    note = move_notes(rows)[SLIP]
    # Black has to give up the rook or a knight for it, and versions differ on which.
    assert re.match(r"It lets Qf3 win a (knight|rook)\b", note["coach"])
    line = note["shows"]["line"]
    assert line[0] == "Qf3" and ("Qxc6+" in line or "Qxa8" in line)
