"""One button: what the focus is chosen on, what a session asks, and when it ends."""

from __future__ import annotations

import json
import random
import sqlite3
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import chess
import pytest
from fastapi.testclient import TestClient

from pipeline.seed_demo import add_bundled_puzzles, add_bundled_quiet, seed_demo_positions
from server import chooser, db, followups, game_sync, lessons, practice, today
from server.main import create_app
from server.tries import note

START = chess.STARTING_FEN
#: A knight fork that was there and one that got through, and a level rook ending.
FORK = "8/5Pkp/8/1p3P1P/4n3/1B6/8/5K2 b - - 0 47"
ROOKS = "8/5pk1/6p1/8/8/6P1/r4PK1/3R4 w - - 0 40"
MIDDLE = "r2q1rk1/pp2bppp/2n1bn2/3p4/3P4/2NBBN2/PP3PPP/R2Q1RK1 w - - 0 14"


@pytest.fixture(autouse=True)
def no_lessons(monkeypatch: pytest.MonkeyPatch) -> None:
    """These sessions are about boards. Lessons in them are in test_lessons.py."""

    monkeypatch.setattr(lessons, "next_key", lambda *_: None)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    path = tmp_path / "t.db"
    connection = db.connect(path)
    seed_demo_positions(connection)
    add_bundled_puzzles(connection)
    add_bundled_quiet(connection)
    connection.close()
    return path


@pytest.fixture
def client(path: Path) -> TestClient:
    app = create_app(path)
    app.state.human_policy_fn = lambda: None
    client = TestClient(app, raise_server_exceptions=False)
    client.post("/api/auth/register", json={"email": "a@x.com", "password": "secret1"})
    return client


@pytest.fixture
def connection(client: TestClient, path: Path) -> Iterator[sqlite3.Connection]:
    connection = db.connect(path)
    yield connection
    connection.close()


def user_of(connection: sqlite3.Connection) -> sqlite3.Row:
    return connection.execute("SELECT * FROM users WHERE id = 1").fetchone()


def add_game(
    connection: sqlite3.Connection, n: int, losses: list[tuple[str, float]], *,
    result: str = "0-1", days_ago: float = 0.0, rating: int = 1200,
) -> str:
    """A reviewed game as White, with one mistake for each ``(phase, points)``."""

    played = (datetime.now(timezone.utc) - timedelta(days=days_ago, minutes=n)).strftime("%Y-%m-%dT%H:%M:%SZ")
    game_id = f"lichess:g{n}"
    connection.execute(
        "INSERT INTO games (game_id, source, pgn, result, white_name, black_name, played_at) "
        "VALUES (?, 'lichess', '1. e4 e5 *', ?, 'me', ?, ?)", (game_id, result, f"rival{n}", played),
    )
    connection.execute(
        "INSERT INTO reviews (review_id, user_id, game_id, user_color, user_rating, depth_tier, status) "
        "VALUES (?, 1, ?, 'white', ?, 'full', 'complete')", (f"r{n}", game_id, rating),
    )
    for i, (phase, loss) in enumerate(losses):
        connection.execute(
            "INSERT INTO review_moves (review_id, ply, san, phase, is_user_move, is_book, delta_w, win_prob, detail) "
            "VALUES (?, ?, 'e4', ?, 1, 0, ?, 0.6, ?)", (f"r{n}", 2 * i + 1, phase, loss, json.dumps({"fen_before": START})),
        )
    connection.commit()
    return game_id


def add_mistake(
    connection: sqlite3.Connection, fen: str, best: str, *, tactic: str = "other", cp: int = 300, n: int = 0
) -> int:
    run = connection.execute(
        "INSERT INTO mistake_runs (user_id, chesscom_user, since_date, status) VALUES (1, 'me', '2026-01-01', 'done') "
        "RETURNING id"
    ).fetchone()[0]
    played = [m.uci() for m in chess.Board(fen).legal_moves if m.uci() != best][-1 - n]
    made = connection.execute(
        "INSERT INTO mistake_puzzles (user_id, run_id, bucket, fen, side_to_move, user_color, best_move, "
        "solution_moves, user_actual_move, eval_before_cp, eval_best_cp, eval_played_cp, ply_number, tactic, idea, game_id) "
        "VALUES (1, ?, 'blunder', ?, ?, ?, ?, ?, ?, ?, ?, 0, 1, ?, '', ?) RETURNING id",
        (run, fen, fen.split()[1], fen.split()[1], best, best, played, cp, cp, tactic, f"m{n}"),
    ).fetchone()[0]
    connection.commit()
    return int(made)


# ── What it costs ────────────────────────────────────────────────────────


def test_every_mistake_counts_for_one_skill_and_the_costliest_is_the_focus(client, connection) -> None:
    for n in range(12):
        add_game(connection, n, [("endgame", 30.0), ("opening", 12.0), ("middlegame", 2.0)])
    games = chooser.costs(connection, 1)
    # Two points is not a mistake.
    assert games[0] == {"allowed": 0, "found": 0, "opening": 12.0, "quiet": 0, "endgame": 30.0}
    focus = client.get("/api/today").json()["focus"]
    assert (focus["skill"], focus["chosen_by"], focus["cost"], focus["games"]) == ("endgame", "games", 30.0, 12)
    assert focus["why"][:2] == [
        "In your last 12 games it cost you 30 points of winning chances a game.",
        "That is clearly more than any other kind of mistake.",
    ]
    assert focus["reach_known"] is False


def test_a_small_lead_is_not_called_clear() -> None:
    rng = random.Random(1)
    games = [{**dict.fromkeys(chooser.AREAS, 0.0), "quiet": rng.uniform(0, 40), "endgame": rng.uniform(0, 39)}
             for _ in range(20)]
    why = chooser.weigh(games, {})
    assert why["level"] != "clear"
    row = {"skill": why["order"][0], "chosen_by": "games", "why": json.dumps(why)}
    assert "too close to call" in chooser.words(row)[1]


def test_few_games_leave_the_choice_to_the_players_wish(client, connection) -> None:
    assert client.get("/api/today").json()["focus"]["chosen_by"] == "start"
    body = {"rating": 1300, "goal": "endgame", "minutes": 25}
    state = client.post("/api/today/setup", json=body).json()
    assert (state["focus"]["skill"], state["focus"]["chosen_by"], state["minutes"]) == ("endgame", "goal", 25)
    assert state["setup"] is None and user_of(connection)["rating"] == 1300
    for n in range(chooser.ENOUGH_GAMES):
        add_game(connection, n, [("opening", 25.0)])
    assert client.get("/api/today").json()["focus"]["skill"] == "opening"


# ── What is within reach ─────────────────────────────────────────────────


class Policy:
    """Players of 1400 find rook endings far more often than those of 1200."""

    def __enter__(self):
        return self

    def __exit__(self, *_: object) -> bool:
        return False

    def __call__(self, fen: str, rating: int, moves: list[chess.Move]) -> dict[chess.Move, float]:
        gain = 0.4 if fen == ROOKS else 0.02
        return dict.fromkeys(moves, 0.1 + gain * (rating >= 1400))


def test_what_players_a_little_stronger_find_comes_before_what_they_miss_too(client, connection) -> None:
    for n in range(12):
        add_game(connection, n, [("middlegame", 30.0), ("endgame", 20.0)])
    moves = {f: [m.uci() for m in chess.Board(f).legal_moves] for f in (ROOKS, MIDDLE)}
    for i in range(chooser.ENOUGH_REACH):
        add_mistake(connection, MIDDLE, moves[MIDDLE][i], n=i)
        add_mistake(connection, ROOKS, moves[ROOKS][i], n=i)
    user = user_of(connection)
    assert chooser.current(connection, user)["skill"] == "quiet"  # by cost alone
    assert chooser.measure_reach(connection, user, Policy()) == 2 * chooser.ENOUGH_REACH
    assert not chooser.needs_reach(connection, user)
    # Nothing was practised yet, so the two weeks have not begun and the choice can improve.
    focus = chooser.payload(chooser.current(connection, user))
    assert focus["skill"] == "endgame" and focus["reach_known"]
    assert focus["why"][1:] == [
        "More was lost on quiet positions, but the moves there are further out of reach.",
        "A model of human play says that players at your rating find 10 in 100 of these moves, "
        "and players 200 points higher 50.",
    ]


def test_without_an_answer_from_the_model_nothing_is_written(client, connection) -> None:
    add_game(connection, 1, [("endgame", 20.0)])
    add_mistake(connection, ROOKS, "d1d7")
    assert chooser.measure_reach(connection, user_of(connection), lambda *_: {}) == 0
    assert connection.execute("SELECT reach_now FROM mistake_puzzles").fetchone()[0] is None
    assert chooser.reach(connection, 1) == {}


# ── Two weeks ────────────────────────────────────────────────────────────


def _practised(connection: sqlite3.Connection) -> None:
    session = today.open_day(connection, user_of(connection), "2026-01-01", "endgame")
    one = today._add(connection, session, today.FOCUS, today.NEW, "0", "endgame")
    today.finish(connection, one, seconds=30, correct=True)


def test_a_focus_stays_for_two_weeks_once_it_is_practised(client, connection) -> None:
    for n in range(12):
        add_game(connection, n, [("endgame", 30.0)])
    user = user_of(connection)
    assert chooser.current(connection, user)["skill"] == "endgame"
    _practised(connection)
    connection.execute("UPDATE review_moves SET phase = 'opening'")
    assert chooser.current(connection, user)["skill"] == "endgame"
    begun = (datetime.now(timezone.utc) - timedelta(days=15)).strftime("%Y-%m-%d %H:%M:%S")
    connection.execute("UPDATE focuses SET started_at = ?", (begun,))
    assert chooser.current(connection, user)["skill"] == "opening"
    assert [r[0] for r in connection.execute("SELECT skill FROM focuses ORDER BY id")] == ["endgame", "opening"]


def test_the_player_can_choose_and_change_their_mind(client, connection) -> None:
    for n in range(12):
        add_game(connection, n, [("endgame", 30.0)])
    client.get("/api/today")
    for skill in ("found", "opening"):
        chosen = client.put("/api/today/focus", json={"skill": skill}).json()
        assert (chosen["skill"], chosen["chosen_by"]) == (skill, "player")
    assert client.get("/api/today").json()["focus"]["skill"] == "opening"
    assert connection.execute("SELECT COUNT(*) FROM focuses").fetchone()[0] == 1  # none was used
    assert client.put("/api/today/focus", json={"skill": "luck"}).status_code == 422


# ── The session ──────────────────────────────────────────────────────────


def play(client: TestClient, connection: sqlite3.Connection, seconds: int, limit: int = 80) -> list[dict[str, Any]]:
    """Answer everything right until the session is over."""

    asked, after = [], None
    for _ in range(limit):
        body = client.post("/api/today/next", json={"after": after, "seconds": 0}).json()
        question = body["question"]
        if question is None:
            return asked
        asked.append(question)
        after = question["item"]
        if question["kind"] in today.ELSEWHERE:
            client.post("/api/today/next", json={"after": after, "seconds": seconds})
            after = None
            continue
        item = connection.execute("SELECT * FROM session_items WHERE id = ?", (after,)).fetchone()
        table = "idea_followups" if question["kind"] == "new" else "practice_cards"
        line = connection.execute(f"SELECT line FROM {table} WHERE id = ?", (int(item["ref"]),)).fetchone()[0].split()
        for move in line[::2]:
            result = client.post(f"/api/today/items/{after}/attempt", json={"move": move, "seconds": seconds}).json()
            if result["status"] != "continue":
                break
        assert result["status"] == "solved", result
    raise AssertionError("the session never ended")


def test_a_session_gives_half_of_its_time_to_the_focus_and_ends_on_time(client, connection) -> None:
    client.post("/api/today/setup", json={"rating": 1200, "goal": "endgame", "minutes": 10})
    asked = play(client, connection, 30)
    state = client.get("/api/today").json()["session"]
    assert state["complete"] and 600 <= state["seconds"] < 630
    assert abs(state["focus_seconds"] / state["seconds"] - 0.5) <= 0.05
    assert {q["part"] for q in asked} == {"focus", "mixed"}
    skills = [r[0] for r in connection.execute("SELECT skill FROM session_items WHERE part = 'focus'")]
    assert set(skills) == {"endgame"}
    others = {r[0] for r in connection.execute("SELECT skill FROM session_items WHERE part = 'mixed'")}
    assert "endgame" not in others and len(others) >= 2
    # No board twice, and none says how many moves there are.
    assert len({q.get("fen") or (q["kind"], q["ref"]) for q in asked}) == len(asked)
    assert all(q["moves_to_find"] is None for q in asked if q["kind"] == "new")

    end = client.post("/api/today/next", json={}).json()
    assert end["question"] is None and end["ending"]["rule"] == chooser.AREAS["endgame"].rule
    assert end["ending"]["streak"]["current"] == 1
    client.post("/api/today/more", json={})
    assert client.post("/api/today/next", json={}).json()["question"]


def test_the_last_game_comes_first_and_only_once(client, connection) -> None:
    game = add_game(connection, 1, [("middlegame", 20.0)])
    state = client.get("/api/today").json()
    assert state["look"]["game_id"] == game
    first = client.post("/api/today/next", json={}).json()["question"]
    assert (first["kind"], first["game_id"]) == ("look", game)
    second = client.post("/api/today/next", json={"after": first["item"], "seconds": 100}).json()
    assert second["question"]["kind"] != "look" and second["session"]["seconds"] == 100


def test_a_new_player_starts_with_the_last_game_they_lost_however_old(client, connection) -> None:
    drawn = add_game(connection, 1, [("middlegame", 20.0)], result="1/2-1/2")
    lost = add_game(connection, 2, [("middlegame", 20.0)], result="0-1", days_ago=60)
    assert client.get("/api/today").json()["look"]["game_id"] == lost
    _practised(connection)
    # From then on it is the latest game, and an old one is not news.
    assert client.get("/api/today").json()["look"]["game_id"] == drawn
    connection.execute("DELETE FROM reviews WHERE game_id = ?", (drawn,))
    connection.commit()
    assert client.get("/api/today").json()["look"] is None


def test_a_reload_shows_the_same_question_again(client) -> None:
    one = client.post("/api/today/next", json={}).json()["question"]
    assert client.post("/api/today/next", json={}).json()["question"] == one
    client.post(f"/api/today/items/{one['item']}/skip", json={"seconds": 12})
    two = client.post("/api/today/next", json={}).json()
    assert two["question"]["item"] != one["item"] and two["session"]["seconds"] == 12
    assert two["session"]["answered"] == 0  # skipped is not wrong


def test_a_page_left_open_does_not_fill_the_day(client) -> None:
    one = client.post("/api/today/next", json={}).json()["question"]
    client.post(f"/api/today/items/{one['item']}/skip", json={"seconds": 3600})
    body = client.post("/api/today/next", json={"after": one["item"], "seconds": 3600}).json()
    assert body["session"]["seconds"] == today.MOST_SECONDS


def test_an_illegal_move_costs_nothing_and_a_question_is_answered_once(client, connection) -> None:
    one = client.post("/api/today/next", json={}).json()["question"]
    route = f"/api/today/items/{one['item']}"
    assert client.post(f"{route}/attempt", json={"move": "a1a1"}).status_code == 400
    client.post(f"{route}/skip", json={})
    assert client.post(f"{route}/attempt", json={"move": "e2e4"}).status_code == 400
    assert client.post("/api/today/items/999/skip", json={}).status_code == 404


def test_a_card_removed_elsewhere_is_passed_over(client, connection) -> None:
    client.put("/api/today/focus", json={"skill": "endgame"})
    mistake = add_mistake(connection, ROOKS, "d1d7")
    one = client.post("/api/today/next", json={}).json()["question"]
    assert one["kind"] == "card" and one["from"] == "mistake"
    client.delete(f"/api/practice/{one['card_id']}")
    two = client.post("/api/today/next", json={}).json()["question"]
    assert two["item"] != one["item"] and mistake


def test_the_length_of_a_day_that_is_over_does_not_change(client, connection) -> None:
    client.post("/api/today/setup", json={"rating": 1200, "goal": "found", "minutes": 10})
    play(client, connection, 60)
    state = client.put("/api/today/minutes", json={"minutes": 45}).json()
    assert state["minutes"] == 45 and state["session"]["minutes"] == 10 and state["session"]["complete"]
    assert client.put("/api/today/minutes", json={"minutes": 7}).status_code == 422


def test_one_account_cannot_see_or_answer_anothers_question(client, path) -> None:
    one = client.post("/api/today/next", json={}).json()["question"]
    other = TestClient(client.app)
    other.post("/api/auth/register", json={"email": "b@x.com", "password": "secret1"})
    assert other.post(f"/api/today/items/{one['item']}/attempt", json={"move": "e2e4"}).status_code == 404
    assert other.post("/api/today/next", json={"after": one["item"]}).status_code == 404


# ── New cards ────────────────────────────────────────────────────────────


def test_new_cards_are_let_in_a_few_a_day(client, connection) -> None:
    moves = [m.uci() for m in chess.Board(MIDDLE).legal_moves]
    for i in range(6):
        add_mistake(connection, MIDDLE, moves[i], n=i)
    seen = []
    for _ in range(10):
        body = client.get("/api/practice/next").json()
        if body["card"] is None:
            break
        card = body["card"]
        seen.append(card["card_id"])
        practice.record(connection, 1, card["card_id"], remembered=True, source="practice")
        connection.commit()
    assert len(seen) == practice.DEFAULT_MINUTES // practice.MINUTES_A_NEW_CARD == 3
    assert (body["summary"]["new"], body["summary"]["new_left"], body["summary"]["waiting"]) == (3, 0, 0)
    # Asking for more gives more.
    assert client.get("/api/practice/next?early=true").json()["card"]["card_id"] not in seen
    # Tomorrow there is room again.
    connection.execute("UPDATE practice_reviews SET answered_at = datetime(answered_at, '-1 day')")
    connection.commit()
    assert practice.new_left(connection, 1) == 3


def test_the_order_of_new_cards_is_what_there_is_to_gain(client, connection) -> None:
    moves = [m.uci() for m in chess.Board(ROOKS).legal_moves]
    small, large, near = (add_mistake(connection, ROOKS, moves[i], cp=cp, n=i) for i, cp in enumerate((150, 600, 200)))
    practice.sync_mistakes(connection, 1)
    by_card = {r["id"]: int(r["ref"]) for r in connection.execute("SELECT id, ref FROM practice_cards")}
    def order(): return [by_card[c["id"]] for c in today._waiting_cards(connection, 1, [])]
    assert order() == [large, near, small]
    connection.execute("UPDATE mistake_puzzles SET reach_now = 0.2, reach_next = 0.5 WHERE id = ?", (near,))
    assert order() == [near, large, small]
    assert today._waiting_cards(connection, 1, ["lichess:m0"])[-1]["id"] != small  # looked at today


# ── Boards never seen ────────────────────────────────────────────────────


@pytest.mark.parametrize("skill", list(chooser.AREAS))
def test_every_skill_has_boards_and_none_comes_twice(client, connection, skill: str) -> None:
    user, boards = user_of(connection), []
    for seed in range(5):
        row = followups.for_skill(connection, user, skill, rng=random.Random(seed))
        boards.append(row["fen"])
        assert bool(row["against"]) == (skill == "allowed")
    assert len(set(boards)) == 5


def test_openings_and_endgames_are_there_without_a_downloaded_bank(client, connection) -> None:
    connection.execute("DELETE FROM positions")
    for skill in ("opening", "endgame"):
        assert followups.for_skill(connection, user_of(connection), skill)["source"] == "bundled"


def test_quiet_boards_need_an_engine(client, connection) -> None:
    assert followups.for_skill(connection, user_of(connection), "quiet", quiet=False) is None


def test_only_the_first_answer_to_a_board_is_kept(connection) -> None:
    with connection:
        for correct, clock in ((False, "0 1"), (True, "4 9")):
            note(connection, 1, skill="found", source="feed", fen=f"{START.rsplit(' ', 2)[0]} {clock}", correct=correct)
    rows = connection.execute("SELECT skill, source, correct FROM first_tries").fetchall()
    assert [tuple(r) for r in rows] == [("found", "feed", 0)]


def test_a_session_and_the_feed_write_down_first_tries(client, connection) -> None:
    client.post("/api/today/setup", json={"rating": 1200, "goal": "endgame", "minutes": 10})
    play(client, connection, 60)
    rows = connection.execute("SELECT skill, correct, seconds FROM first_tries WHERE source = 'session'").fetchall()
    boards = connection.execute("SELECT COUNT(*) FROM session_items WHERE kind = 'new'").fetchone()[0]
    assert len(rows) == boards and all(r["correct"] and r["seconds"] == 60 for r in rows)
    puzzle = client.get("/api/puzzle/next").json()
    client.post(f"/api/puzzle/{puzzle['position_id']}/reveal", json={})
    feed = connection.execute("SELECT correct FROM first_tries WHERE source = 'feed'").fetchall()
    assert [r[0] for r in feed] == [0]


# ── A new account ────────────────────────────────────────────────────────


def test_three_questions_are_asked_once_and_only_of_new_players(client, connection) -> None:
    setup = client.get("/api/today").json()["setup"]
    assert [g["skill"] for g in setup["goals"]] == list(chooser.AREAS)
    assert client.post("/api/today/setup", json={"rating": 1200, "goal": "luck", "minutes": 15}).status_code == 422
    add_game(connection, 1, [])
    assert client.get("/api/today").json()["setup"] is None


def test_the_last_lost_game_is_reviewed_first() -> None:
    def meta(color: str, winner: str) -> dict[str, str]:
        return {"user_color": color, "white_result": "win" if winner == "white" else "resigned",
                "black_result": "win" if winner == "black" else "resigned"}
    games = [("won", meta("white", "white")), ("drew", meta("black", "none")),
             ("lost", meta("black", "white")), ("older", meta("white", "black"))]
    assert [g[0] for g in game_sync._last_loss_first(games)] == ["lost", "won", "drew", "older"]
    assert game_sync._last_loss_first(games[:2]) == games[:2] and game_sync._last_loss_first([]) == []


def test_two_pages_opened_at_once_make_one_day(client, connection) -> None:
    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(8) as pool:
        codes = list(pool.map(lambda _: client.post("/api/today/next", json={}).status_code, range(16)))
    assert codes == [200] * 16
    assert connection.execute("SELECT COUNT(*) FROM daily_sessions").fetchone()[0] == 1


def test_the_calendar_shows_days_with_practice(client, connection) -> None:
    client.post("/api/today/setup", json={"rating": 1200, "goal": "found", "minutes": 10})
    client.post("/api/today/next", json={})
    day = datetime.now(timezone.utc).date().isoformat()
    route = f"/api/today/calendar?day={day}"
    assert client.get(route).json()["days"] == []  # opened is not practised
    play(client, connection, 60)
    (one,) = client.get(route).json()["days"]
    assert (one["day"], one["complete"]) == (day, True) and one["seconds"] >= 600
