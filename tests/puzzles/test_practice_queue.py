"""The shared practice queue, filtered puzzles and game sync."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

from server import db, game_sync, practice, recovery
from tests.puzzles.test_mistakes_api import make_client, seed_puzzle

START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
AFTER_E4_E5 = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"


def engine(values: dict[str, int]):
    """Best move e2e4; any other first move costs what ``values`` says."""

    def analyze(fen: str, *, depth: int, multipv: int = 1) -> dict[str, Any]:
        if fen.split()[1] == "w":
            return {"top_moves": [{"move": "e2e4", "eval": 30, "pv": ["e2e4"]}]}
        placement = fen.split()[0]
        cost = next((c for key, c in values.items() if key in placement), 0)
        return {"top_moves": [{"move": "e7e5", "eval": cost - 30, "pv": ["e7e5"]}]}

    return analyze


def make_due(db_path: Path, card_id: int, *, days_ago: float) -> None:
    then = datetime.now(timezone.utc) - timedelta(days=days_ago)
    with db.connect(db_path) as connection:
        connection.execute(
            "UPDATE practice_cards SET due_at = ?, last_at = ? WHERE id = ?",
            (then.strftime("%Y-%m-%dT%H:%M:%SZ"),) * 2 + (card_id,),
        )


def flag(client, **over: Any) -> int:
    body = {"fen": START, "line": ["e2e4"], "ref": "a", **over}
    return client.post("/api/practice", json=body).json()["card_id"]


def test_a_card_hides_its_answer_then_grades_and_reschedules(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    client.app.state.analyze_fn = engine({"PPPP1PPP": 0, "P7": 600})
    card_id = flag(client, title="Move one")

    card = client.get("/api/practice/next").json()["card"]
    assert card["card_id"] == card_id
    assert "e2e4" not in str(card) and "line" not in card

    body = client.post(f"/api/practice/{card_id}/attempt", json={"move": "a2a4"}).json()
    assert body["status"] == "failed" and body["best_san"] == "e4"
    # Missed: back within the sitting, and nothing else is waiting.
    assert client.get("/api/practice/next").json()["card"]["missed"] == 1

    body = client.post(f"/api/practice/{card_id}/attempt", json={"move": "e2e4"}).json()
    assert body["status"] == "solved" and not body["alternative"]
    summary = client.get("/api/practice/summary").json()
    assert (summary["due"], summary["new"], summary["total"]) == (0, 0, 1)
    assert client.get("/api/practice/next").json()["card"] is None
    assert client.get("/api/practice/next?early=true").json()["card"]["card_id"] == card_id


def test_a_nearly_equal_move_counts_and_a_missing_engine_does_not_break(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    client.app.state.analyze_fn = engine({"PPP1PPPP": 25})
    card_id = flag(client)
    body = client.post(f"/api/practice/{card_id}/attempt", json={"move": "d2d4"}).json()
    assert body["status"] == "solved" and body["alternative"]

    def broken(*_a: Any, **_k: Any) -> dict[str, Any]:
        raise RuntimeError("no engine")

    client.app.state.analyze_fn = broken
    body = client.post(f"/api/practice/{card_id}/attempt", json={"move": "d2d4"}).json()
    assert body["status"] == "failed"
    assert client.post(f"/api/practice/{card_id}/attempt", json={"move": "e2e5"}).status_code == 400


def test_a_longer_line_is_walked_move_by_move(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    client.app.state.analyze_fn = engine({})
    card_id = flag(client, line=["e2e4", "e7e5", "g1f3", "b8c6"])
    first = client.post(f"/api/practice/{card_id}/attempt", json={"move": "e2e4"}).json()
    assert first["status"] == "continue" and first["reply_san"] == "e5"
    last = client.post(f"/api/practice/{card_id}/attempt", json={"move": "g1f3"}).json()
    assert last["status"] == "solved"  # the trailing reply asks nothing


def test_overdue_cards_come_before_new_ones(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    old = flag(client, ref="old")
    make_due(tmp_path / "trainer.db", old, days_ago=5)
    new = flag(client, ref="new")
    assert client.get("/api/practice/next").json()["card"]["card_id"] == old
    client.post(f"/api/practice/{old}/skip")
    assert client.get("/api/practice/next").json()["card"]["card_id"] == new


def test_cards_belong_to_one_player(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    card_id = flag(client)
    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@example.com", "password": "secret12"})
    assert client.get("/api/practice/next").json()["card"] is None
    assert client.post(f"/api/practice/{card_id}/attempt", json={"move": "e2e4"}).status_code == 404


def test_mistakes_rotate_skip_and_accept_equal_moves(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    first = seed_puzzle(db_path, fen=START, best_move="e2e4", solution_moves="e2e4",
                        user_actual_move="a2a4")
    second = seed_puzzle(db_path, fen=AFTER_E4_E5, best_move="g1f3", solution_moves="g1f3",
                         user_actual_move="a2a4")
    client = make_client(tmp_path)
    client.app.state.analyze_fn = engine({})

    served = client.get("/api/mistakes/next").json()["position_id"]
    other = first if served == second else second
    client.post(f"/api/mistakes/{served}/attempt", json={"move": "a2a4"})
    assert client.get("/api/mistakes/next").json()["position_id"] == other
    client.post(f"/api/mistakes/{other}/skip")
    assert client.get("/api/mistakes/next").json()["position_id"] == served

    good = client.post(f"/api/mistakes/{first}/attempt", json={"move": "d2d4"}).json()
    assert good["solved"] and good["alternative"]
    # The move that was played in the game never counts, even at zero cost, and
    # the shared queue applies the same rule.
    card = client.get("/api/practice/next", params={"kind": "mistake", "early": True}).json()["card"]
    answer = client.post(
        f"/api/practice/{card['card_id']}/attempt", json={"move": "a2a4"}
    ).json()
    assert answer["status"] == "failed" and answer["game_move_san"] == "a4"
    bad = client.post(f"/api/mistakes/{first}/attempt", json={"move": "a2a4"}).json()
    assert not bad["solved"]


def test_moves_chosen_in_the_builder_are_drilled(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    for uci in ("e2e4", "d2d4"):
        body = {"color": "white", "fen": START, "uci": uci, "path": []}
        assert client.post("/api/opening-book/edges", json=body).status_code == 200

    card = client.get("/api/practice/next?kind=repertoire").json()["card"]
    answer = client.post(f"/api/practice/{card['card_id']}/attempt", json={"move": "d2d4"}).json()
    assert answer["status"] == "solved"  # either saved move is right

    drill = client.get("/api/repertoire/drill").json()
    assert drill["counts"]["book"] == 1
    entry = drill["cards"][0]
    assert entry["expected_uci"] == "e2e4" and entry["alternatives"][0]["uci"] == "d2d4"
    reply = client.post("/api/repertoire/attempt", json={
        "card_id": entry["card_id"], "fen": entry["fen"],
        "expected_uci": "e2e4", "played_uci": "d2d4",
    }).json()
    assert reply["correct"] and reply["due_at"]


def test_removed_builder_moves_leave_the_queue(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    body = {"color": "white", "fen": START, "uci": "e2e4", "path": []}
    client.post("/api/opening-book/edges", json=body)
    assert client.get("/api/practice/summary").json()["by_kind"]["repertoire"]["total"] == 1
    with db.connect(tmp_path / "trainer.db") as connection:
        connection.execute("DELETE FROM opening_edges")
    assert client.get("/api/practice/summary").json()["by_kind"]["repertoire"]["total"] == 0


def test_a_missed_feed_puzzle_joins_the_queue(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    with db.connect(tmp_path / "trainer.db") as connection:
        connection.execute(
            "INSERT INTO positions (id, fen, side_to_move, classification, best_eval, "
            "best_move, solution_moves, themes, rating, source) VALUES "
            "(1, ?, 'w', 'tactical', 0, 'e2e4', 'e2e4', 'fork, short', 1500, 'lichess')",
            (START,),
        )
    client.app.state.analyze_fn = engine({"P7": 600})
    client.post("/api/puzzle/1/attempt", json={"move": "a2a4"})
    card = client.get("/api/practice/next?kind=puzzle").json()["card"]
    assert card["ref"] == "1" and card["missed"] == 1


def test_filtered_practice_is_never_rated(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    with db.connect(tmp_path / "trainer.db") as connection:
        connection.executemany(
            "INSERT INTO positions (id, fen, side_to_move, classification, best_eval, "
            "best_move, solution_moves, themes, rating, source) VALUES "
            "(?, ?, 'w', 'tactical', 0, 'e2e4', 'e2e4', ?, ?, 'lichess')",
            [(1, START, "fork,short", 1200), (2, AFTER_E4_E5, "pin", 1900)],
        )
    assert set(client.get("/api/puzzle/practice/filters").json()["themes"]) == {
        "fork", "short", "pin"
    }
    found = client.get("/api/puzzle/practice/next?theme=fork").json()
    assert found["position_id"] == 1
    assert client.get("/api/puzzle/practice/next?theme=for").status_code == 404
    assert client.get("/api/puzzle/practice/next?theme=fork&min_rating=1500").status_code == 404
    before = client.get("/api/user").json()["rating"]
    body = client.post("/api/puzzle/1/attempt", json={"move": "e2e4", "practice": True}).json()
    assert body["solved"] and not body["rated"] and body["user_rating_after"] == before


# --------------------------------------------------------------------------- #
# Sync and recovery                                                            #
# --------------------------------------------------------------------------- #


def _games(n: int) -> list[tuple[str, dict[str, Any]]]:
    return [
        (
            f'[White "alice"]\n[Black "bob{i}"]\n[Result "1-0"]\n\n1. e4 e5 2. Nf3 *',
            {"user_color": "white", "url": f"https://www.chess.com/game/live/{100 + i}",
             "white_username": "alice", "black_username": f"bob{i}", "opponent": f"bob{i}"},
        )
        for i in range(n)
    ]


@pytest.fixture
def connection(tmp_path: Path):
    conn = db.connect(tmp_path / "s.db")
    conn.execute("INSERT INTO users (username) VALUES ('u')")
    conn.commit()
    yield conn
    conn.close()


def test_one_bad_game_does_not_end_the_run(connection, monkeypatch) -> None:
    real = game_sync.analyze_and_store
    from tests.puzzles.test_insights_reviews import _producer
    from tests.vol.conftest import FakeEngine

    def flaky(conn, *, review_id, pgn, **kw):
        if "bob1" in pgn:
            raise ValueError("odd game")
        return real(conn, review_id=review_id, pgn=pgn, **kw)

    monkeypatch.setattr(game_sync, "analyze_and_store", flaky)
    out = game_sync.review_games(
        connection, user_id=1, source="chesscom", games=_games(3), engine=FakeEngine(producer=_producer)
    )
    assert len(out.review_ids) == 2 and len(out.failed) == 1
    states = [r[0] for r in connection.execute("SELECT status FROM reviews ORDER BY rowid")]
    assert sorted(states) == ["complete", "complete", "error"]


def test_an_absent_engine_still_fails_the_run(connection, monkeypatch) -> None:
    def dead(*_a: Any, **_k: Any):
        raise RuntimeError("engine died")

    monkeypatch.setattr(game_sync, "analyze_and_store", dead)
    with pytest.raises(RuntimeError):
        game_sync.review_games(
            connection, user_id=1, source="chesscom", games=_games(5), engine=None
        )


def test_restart_closes_unfinished_jobs(connection) -> None:
    connection.execute(
        "INSERT INTO insight_runs (run_id, user_id, chesscom_handle, window_days, time_class, "
        "status) VALUES ('r', 1, 'a', 30, 'blitz', 'running')"
    )
    connection.commit()
    assert recovery.recover_interrupted(connection) == 1
    row = connection.execute("SELECT status, detail FROM insight_runs").fetchone()
    assert row["status"] == "error" and "restarted" in row["detail"]
    assert practice.summary(connection, 1)["total"] == 0


def test_cards_export_for_anki(tmp_path: Path) -> None:
    client = make_client(tmp_path)
    flag(client, title="A <b>title</b>\twith a tab", note="because")
    header, card = (lines := client.get("/api/practice/export").text.splitlines())[:4], lines[4:]
    assert header[0] == "#separator:tab" and len(card) == 1
    key, front, back = card[0].split("\t")
    assert key.startswith("chessmax-review-") and front.count("<td") == 64
    assert "&lt;b&gt;title" in front and "because" in back and "<b>" in back


def test_repertoire_note_update_remove_and_restore(tmp_path):
    client = make_client(tmp_path)
    body = {"color": "white", "fen": START, "uci": "e2e4", "path": []}
    client.post("/api/opening-book/edges", json=body)
    path = "/api/practice/next?kind=repertoire"
    card = client.get(path).json()["card"]
    with db.connect(tmp_path / "trainer.db") as conn:
        conn.execute("UPDATE opening_edges SET note = 'Claim the centre'")
    assert client.get(path).json()["card"]["card_id"] == card["card_id"]
    with db.connect(tmp_path / "trainer.db") as conn:
        assert conn.execute("SELECT note FROM practice_cards").fetchone()[0] == "Claim the centre"
    url = f"/api/practice/{card['card_id']}"
    assert client.delete(url).json()["ok"]
    assert client.get(path).json()["card"] is None
    assert client.post(url + "/restore").json()["ok"]
    assert client.get(path).json()["card"]["card_id"] == card["card_id"]


def test_sync_recovers_a_capped_window_and_practice_failure(connection, monkeypatch):
    from server import insights_metrics
    requests, cards = [], []

    def collect(*args, max_games, **kwargs):
        requests.append(max_games)
        return _games(min(max_games, 75)), max_games < 75

    def review(*args, games, **kwargs):
        ids = [str(i) for i in range(len(games))]
        return game_sync.Reviewed(review_ids=ids, new_ids=[] if cards else ids)

    def add(*args, review_ids, **kwargs):
        cards.extend(review_ids)
        if len(cards) == 50:
            raise RuntimeError("interrupted")

    monkeypatch.setattr(game_sync.ingest, "collect", collect)
    monkeypatch.setattr(game_sync, "review_games", review)
    monkeypatch.setattr(insights_metrics, "practice_from_reviews", add)
    params = dict(source="chesscom", handle="alice", engine=None, user_id=1)
    with pytest.raises(RuntimeError):
        game_sync.sync_account(connection, **params)
    assert connection.execute("SELECT last_synced_at FROM sync_state").fetchone()[0] is None
    game_sync.sync_account(connection, **params)
    assert requests == [50, 100, 50, 100] and len(set(cards)) == 75
    assert connection.execute("SELECT last_synced_at FROM sync_state").fetchone()[0]


def test_explicitly_saving_a_removed_position_restores_it(tmp_path):
    client = make_client(tmp_path)
    card = flag(client)
    assert client.delete(f"/api/practice/{card}").json()["ok"]
    assert client.get("/api/practice/summary").json()["total"] == 0
    assert flag(client) == card
    assert client.get("/api/practice/summary").json()["total"] == 1
