"""Both guessing duels: scoring, matchmaking, solo, daily and the record."""

from __future__ import annotations

import json
import random
from pathlib import Path

import chess
import pytest
from fastapi.testclient import TestClient

from core.evaluation import win_prob_cp
from server import db, duels, guess_elo, guess_eval
from server.main import create_app

KINDS = [guess_elo.KIND, guess_eval.KIND]
by_kind = pytest.mark.parametrize("kind", KINDS, ids=lambda k: k.key)

PGN = (
    '[White "Maia-1700"]\n[Black "Maia-1700"]\n\n'
    + "1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 4. Ba4 Nf6 5. O-O Be7 6. Re1 b5 7. Bb3 d6 "
    "8. c3 O-O 9. h3 Nb8 10. d4 Nbd7 *\n"
)


@pytest.fixture
def conn():
    connection = db.connect(":memory:")
    for i, name in enumerate(("alice", "bob", "carol"), start=1):
        connection.execute("INSERT INTO users (id, username) VALUES (?, ?)", (i, name))
    fill(connection)
    yield connection
    connection.close()


def fill(connection) -> None:
    guess_eval.ensure_pool(connection)
    for elo in (1100, 1300, 1700):
        guess_elo.store_game(connection, elo, PGN, 20)


def finish(conn, kind, duel, now):
    """Everyone still to move guesses the minimum."""

    for side in ("a", "b"):
        if duel["status"] == "active" and duel[f"guess_{side}"] is None:
            duel = duels.submit(conn, kind, duel, side, kind.guess_min, now)
    return duel


# -- scoring ---------------------------------------------------------------- #


@pytest.mark.parametrize("a,b,winner", [
    (100, 300, "a"), (400, 200, "b"), (100, 200, "draw"),
    (None, 900, "b"), (0, None, "a"), (None, None, "draw"),
])
def test_closest_guess_wins(a, b, winner) -> None:
    assert duels.decide_winner(150, a, b) == winner


@by_kind
def test_points_fall_with_the_error(kind) -> None:
    assert duels.points(kind, 1000, 1000) == 100
    assert 100 > duels.points(kind, 1000, 1050) > duels.points(kind, 1000, 1600) >= 0
    assert duels.points(kind, 1000, None) == 0


@by_kind
def test_bot_guesses_are_legal(kind) -> None:
    rng = random.Random(1)
    for _ in range(100):
        guess = duels.bot_guess(kind, kind.guess_max, rng)
        assert kind.guess_min <= guess <= kind.guess_max and guess % kind.bot_step == 0


# -- matchmaking ------------------------------------------------------------ #


@by_kind
def test_two_people_get_one_duel(conn, kind) -> None:
    assert duels.find_match(conn, kind, 1, now=100.0) is None
    second = duels.find_match(conn, kind, 2, now=101.0)
    first = duels.find_match(conn, kind, 1, now=102.0)
    assert first["id"] == second["id"] and not first["is_bot"]
    assert {duels.side_of(first, 1), duels.side_of(first, 2)} == {"a", "b"}


@by_kind
def test_a_bot_steps_in_only_after_the_wait(conn, kind) -> None:
    assert duels.find_match(conn, kind, 1, now=100.0) is None
    assert duels.find_match(conn, kind, 1, now=104.0) is None
    duel = duels.find_match(conn, kind, 1, now=100.0 + duels.BOT_WAIT_SECONDS)
    assert duel["is_bot"] == 1


def test_someone_who_left_is_not_paired(conn) -> None:
    kind = guess_eval.KIND
    duels.find_match(conn, kind, 1, now=100.0)
    late = 101.0 + duels.WAIT_STALE_SECONDS
    assert duels.find_match(conn, kind, 2, now=late) is None
    duels.find_match(conn, kind, 3, now=late)
    assert duels.active_for(conn, kind, 1, late) is None


def test_the_waiting_room_is_shared_between_connections(tmp_path: Path) -> None:
    """Two server processes only share the database."""

    first, second = db.connect(tmp_path / "t.db"), db.connect(tmp_path / "t.db")
    for i in (1, 2):
        first.execute("INSERT INTO users (id, username) VALUES (?, ?)", (i, str(i)))
    first.commit()
    fill(first)
    assert duels.find_match(first, guess_eval.KIND, 1, now=100.0) is None
    assert duels.find_match(second, guess_eval.KIND, 2, now=100.5)["player_a"] == 1


@by_kind
def test_items_do_not_repeat_until_all_were_seen(conn, kind) -> None:
    total = duels.pool_size(conn, kind)
    seen = []
    for i in range(total):
        now = 1000.0 + i
        duel = duels.start_solo(conn, kind, 1, now)
        seen.append(duel[kind.item_column])
        finish(conn, kind, duel, now)
    assert len(set(seen)) == total
    assert duels.start_solo(conn, kind, 1, 9000.0)[kind.item_column] == seen[0]


# -- resolution ------------------------------------------------------------- #


def test_the_clock_ends_a_duel(conn) -> None:
    kind = guess_eval.KIND
    duels.find_match(conn, kind, 1, now=100.0)
    duel = duels.find_match(conn, kind, 1, now=107.0)
    done = duels.resolve(conn, kind, duel, duel["deadline_ts"] + 1)
    assert (done["status"], done["winner"]) == ("done", "b")
    # An expired duel must not trap the player in it.
    assert duels.find_match(conn, kind, 1, now=duel["deadline_ts"] + 2) is None


def test_a_second_guess_cannot_replace_the_first(conn) -> None:
    kind = guess_eval.KIND
    duels.find_match(conn, kind, 1, now=100.0)
    duel = duels.find_match(conn, kind, 2, now=101.0)
    duels.submit(conn, kind, duel, "a", 50, 102.0)
    assert duels.submit(conn, kind, duel, "a", 900, 103.0)["guess_a"] == 50


# -- the record ------------------------------------------------------------- #


def test_bot_wins_are_not_wins_over_people(conn) -> None:
    kind = guess_eval.KIND
    duels.find_match(conn, kind, 1, now=100.0)
    bot = duels.find_match(conn, kind, 1, now=107.0)
    duels.submit(conn, kind, bot, "a", bot["true_eval_cp"], 108.0)
    duels.find_match(conn, kind, 1, now=200.0)
    human = duels.find_match(conn, kind, 2, now=201.0)
    truth = human["true_eval_cp"]
    duels.submit(conn, kind, human, "a", truth, 202.0)
    duels.submit(conn, kind, human, "b", truth + 100 if truth < 0 else truth - 100, 203.0)
    solo = duels.start_solo(conn, kind, 1, 300.0)
    duels.submit(conn, kind, solo, "a", solo["true_eval_cp"], 301.0)

    mine = duels.record(conn, kind, 1)
    assert (mine["wins"], mine["played"], mine["bots"]["played"], mine["rounds"]) == (1, 1, 1, 3)
    assert mine["average_error"] == 0
    assert [round_["mode"] for round_ in mine["recent"]] == ["solo", "duel", "duel"]


@by_kind
def test_the_daily_is_one_item_once_per_player(conn, kind) -> None:
    mine = duels.start_daily(conn, kind, 1, "2030-01-01", 100.0)
    theirs = duels.start_daily(conn, kind, 2, "2030-01-01", 100.0)
    assert mine[kind.item_column] == theirs[kind.item_column]
    truth = mine[kind.truth_column]
    miss = truth - 100 if truth > 0 else truth + 100
    duels.submit(conn, kind, mine, "a", miss, 110.0)
    duels.submit(conn, kind, theirs, "a", truth, 140.0)
    board = duels.leaderboard(conn, kind, "2030-01-01", 1)
    assert [(row["name"], row["error"]) for row in board] == [("Player 2", 0), ("You", 100)]
    again = duels.start_daily(conn, kind, 1, "2030-01-01", 200.0)
    assert again["id"] == mine["id"] and again["status"] == "done"


# -- positions and their answers -------------------------------------------- #


def test_answers_are_from_whites_side() -> None:
    black_to_move = "4k3/8/8/8/8/8/q7/4K3 b - - 0 1"
    engine = lambda fen, **kw: {"top_moves": [{"move": "a2a1", "eval": 800, "pv": ["a2a1"]}]}
    assert guess_eval.white_eval(black_to_move, engine, 10) == (-800, "1...Qa1+")


def test_mates_and_blowouts_are_left_out() -> None:
    engine = lambda fen, **kw: {"top_moves": [{"move": "e2e4", "eval": 99990, "pv": []}]}
    assert guess_eval.white_eval(chess.STARTING_FEN, engine, 10) is None


def test_the_unusable_old_pool_is_retired(tmp_path: Path) -> None:
    path = tmp_path / "old.db"
    connection = db.connect(path)
    for source in ("positions_db", "curated_Four Knights"):
        connection.execute(
            "INSERT INTO eval_positions (fen, true_eval_cp, source) VALUES ('x', 0, ?)", (source,)
        )
    connection.execute("DELETE FROM schema_version WHERE version = 7")
    connection.commit()
    db.ensure_app_schema(connection)
    assert duels.pool_size(connection, guess_eval.KIND) == 0


def test_the_pool_grows_with_measured_positions(conn) -> None:
    conn.execute(
        "INSERT INTO positions (fen, side_to_move, source, classification, best_move, best_eval, rating) "
        "VALUES ('4k3/8/8/8/8/8/4P3/4K3 b - - 0 1', 'b', 't', 'quiet', 'e8e7', 0.0, 1500)"
    )
    engine = lambda fen, **kw: {"top_moves": [{"move": "e8e7", "eval": -240, "pv": ["e8e7"]}]}
    assert guess_eval.grow_pool(conn, engine) == 1
    row = conn.execute("SELECT true_eval_cp FROM eval_positions WHERE source='measured'").fetchone()
    assert row[0] == 240


@pytest.mark.integration
def test_bundled_answers_agree_with_stockfish() -> None:
    from server.engine import StockfishAnalyzer

    rows = json.loads(guess_eval.BUNDLED.read_text())["positions"]
    assert len({row["fen"] for row in rows}) == len(rows) >= 100
    try:
        with StockfishAnalyzer() as engine:
            measured = [
                (row, guess_eval.white_eval(row["fen"], engine.analyze, 16)) for row in rows[::12]
            ]
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no Stockfish: {exc}")
    for row, answer in measured:
        assert answer is not None, row
        assert abs(win_prob_cp(answer[0]) - win_prob_cp(row["white_cp"])) < 0.12, row


# -- over HTTP -------------------------------------------------------------- #


def client_for(tmp_path: Path) -> TestClient:
    path = tmp_path / "t.db"
    client = TestClient(create_app(path))
    client.app.state.analyze_fn = lambda fen, **kw: {"top_moves": []}
    client.post("/api/auth/register", json={"email": "a@example.com", "password": "testpass"})
    connection = db.connect(path)
    fill(connection)
    connection.close()
    return client


@pytest.mark.parametrize("key", ["elo", "eval"])
def test_the_answer_stays_on_the_server_until_the_guess(tmp_path: Path, key: str) -> None:
    client = client_for(tmp_path)
    duel = client.post(f"/api/{key}/solo").json()["duel"]
    text = json.dumps(duel).lower()
    for secret in ("maia", "pgn", "true_", "truth", "best_line", "1700", "1300", "1100"):
        assert secret not in text, secret
    # Reopening the page finds the round again, clock still running.
    assert client.get(f"/api/{key}/active").json()["duel"]["duel_id"] == duel["duel_id"]
    done = client.post(
        f"/api/{key}/guess", json={"duel_id": duel["duel_id"], "guess": duel["guess_min"]}
    ).json()
    assert done["status"] == "done" and done["outcome"] is None and "truth" in done
    assert client.get(f"/api/{key}/active").json()["duel"] is None
    stats = client.get(f"/api/{key}/stats").json()
    assert (stats["played"], stats["rounds"]) == (0, 1)


def test_guess_the_elo_has_games_without_maia(tmp_path: Path) -> None:
    client = client_for(tmp_path)
    connection = db.connect(tmp_path / "t.db")
    connection.execute("DELETE FROM elo_games")
    connection.commit()
    for _ in range(2):  # The second round must not load them again.
        duel = client.post("/api/elo/solo").json()["duel"]
        client.post("/api/elo/guess", json={"duel_id": duel["duel_id"], "guess": 1500})

    rows = connection.execute("SELECT true_elo, pgn, plies, source FROM elo_games").fetchall()
    bundled = json.loads(guess_elo.BUNDLED.read_text(encoding="utf-8"))["games"]
    assert len(rows) == len(bundled) and {row["source"] for row in rows} == {"bundled"}
    assert {row["true_elo"] for row in rows} == set(range(1100, 2000, 100))
    for row, game in zip(rows, bundled, strict=True):
        assert len(guess_elo.game_moves_san(row["pgn"])) == row["plies"] == len(game["moves"].split()) >= 30
        assert str(row["true_elo"]) not in row["pgn"]


def test_games_made_here_are_not_mixed_with_the_bundled_ones(tmp_path: Path) -> None:
    connection = db.connect(tmp_path / "t.db")
    connection.execute("DELETE FROM elo_games")
    guess_elo.store_game(connection, 2300, "1. e4 e5 *", 40)
    guess_elo.ensure_pool(connection)
    assert connection.execute("SELECT COUNT(*) FROM elo_games").fetchone()[0] == 1
