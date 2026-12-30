"""One rule at a time, counted in the games that follow (server/rules.py)."""

import json
import random

import pytest
from fastapi.testclient import TestClient

from core.rules import RULES
from server import chooser, db, debrief, rules
from server.main import create_app

#: A loose bishop on a4 that the rook attacks, and a position where nothing happens.
LOOSE, STILL = "r5k1/8/8/8/B7/8/8/6K1 w - - 0 1", "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db")
    app.state.analyze_fn = None
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "a@example.com", "password": "secret-123"})
        client.app = app
        yield client


@pytest.fixture
def connection(client):
    connection = db.connect(client.app.state.db_path)
    yield connection
    connection.close()


def add_game(connection, name, when, *, slow=1, wrong=0, times=4, user=1, speed="rapid", clocks=True):
    """``times`` moments of "What can they take?": ``slow`` thought about, ``wrong`` mistakes."""

    connection.execute(
        "INSERT INTO games (game_id, source, pgn, white_name, black_name, played_at, time_class, time_control, result) "
        "VALUES (?, 'pgn', '', 'me', 'them', ?, ?, '600', '1-0')", (name, when, speed))
    connection.execute(
        "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier) "
        "VALUES (?, ?, ?, 'white', 'complete', 'shallow')", (f"r-{name}", user, name))
    moves = [(STILL, "e2e4", 10, 0)] * 6 + [
        (LOOSE, "a4c6", 20 if i < slow else 2, 30 if i < wrong else 1) for i in range(times)]
    connection.executemany(
        "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, is_book, delta_w, win_prob, "
        "time_spent, clock_remaining, detail) VALUES (?, ?, '', 1, 'middlegame', 0, ?, 0.5, ?, ?, ?)",
        [(f"r-{name}", 2 * i + 1, loss, spent if clocks else None, 300 if clocks else None,
          json.dumps({"fen_before": fen, "move_uci": uci})) for i, (fen, uci, spent, loss) in enumerate(moves)])
    connection.commit()


def before(connection, n=12, **how):
    for i in range(n):
        add_game(connection, f"old{i}", f"2020-01-{i + 1:02d}T10:00:00Z", **{"slow": i % 3, **how})


def since(connection, n, start=0, **how):
    for i in range(start, start + n):
        add_game(connection, f"new{i}", f"2090-01-{i % 28 + 1:02d}T{10 + i // 28}:00:00Z", **how)


def test_no_rule_without_games_to_compare_with(client, connection):
    before(connection, rules.ENOUGH - 1)
    body = client.get("/api/rule").json()
    assert body["rule"] is None and body["minimum"] == rules.ENOUGH
    # Then the advice of the focus stands, as before.
    day = client.get("/api/today").json()
    assert day["rule"] == day["focus"]["rule"]


def test_a_rule_begins_that_fits_the_focus_and_stays(client, connection):
    before(connection)
    day = client.get("/api/today").json()
    rule = client.get("/api/rule").json()["rule"]
    assert RULES[rule["key"]].skill == "allowed" == chooser.DEFAULT and rule["text"] == day["rule"]
    assert (rule["games"], rule["done"], rule["verdict"], rule["before"]["games"]) == (0, False, None, 12)
    assert client.get("/api/rule").json()["rule"]["since"] == rule["since"]
    assert connection.execute("SELECT COUNT(*) FROM rules").fetchone()[0] == 1


def test_each_game_is_counted_once_it_is_reviewed(client, connection):
    before(connection)
    client.put("/api/rule", json={"rule": "threatened"})
    add_game(connection, "one", "2090-01-01T10:00:00Z", times=7, slow=4, wrong=2)
    add_game(connection, "other speed", "2020-02-01T10:00:00Z", speed="blitz")
    rule = client.get("/api/rule").json()["rule"]
    assert {k: rule[k] for k in ("games", "times", "right", "timed", "slow")} == {
        "games": 1, "times": 7, "right": 5, "timed": 7, "slow": 4}
    assert rule["before"]["games"] == 12 and rule["speed"] == "rapid" and rule["verdict"] is None
    assert rule["examples"] == [{"game_id": "one", "ply": 13}, {"game_id": "one", "ply": 15}]
    # A review done again is read again.
    connection.execute("UPDATE review_moves SET delta_w = 0 WHERE review_id = 'r-one'")
    connection.execute("UPDATE reviews SET updated_at = '2091-01-01' WHERE review_id = 'r-one'")
    connection.commit()
    assert client.get("/api/rule").json()["rule"]["right"] == 7
    assert rules.in_game(connection, 1, "one")["game"] == {"times": 7, "right": 7, "timed": 7, "slow": 4}
    assert rules.in_game(connection, 1, "old3")["game"] is None, "played before the rule"


def test_after_its_games_a_rule_gets_a_result(client, connection):
    before(connection)
    client.put("/api/rule", json={"rule": "threatened"})
    since(connection, rules.LASTS - 1, slow=4)
    assert client.get("/api/rule").json()["rule"]["verdict"] is None, "judged once, at the end"
    since(connection, 1, start=rules.LASTS, slow=4)
    rule = client.get("/api/rule").json()["rule"]
    assert rule["done"] and rule["verdict"]["slow"]["change"] == "more" and rule["verdict"]["wrong"]["change"] == "same"
    # More games do not move a result that is out.
    since(connection, 3, start=rules.LASTS + 1, slow=0)
    assert client.get("/api/rule").json()["rule"]["slow"] == rule["slow"]

    body = client.put("/api/rule", json={}).json()
    assert body["rule"]["key"] == "checked", "the other one of the same skill comes next"
    assert [p["key"] for p in body["past"]] == ["threatened"] and body["past"][0]["verdict"] == rule["verdict"]


def test_a_rule_can_be_kept_longer_but_only_after_its_result(client, connection):
    before(connection)
    client.put("/api/rule", json={"rule": "threatened"})
    assert client.post("/api/rule/keep").json()["rule"]["needed"] == rules.LASTS
    since(connection, rules.LASTS, slow=1)
    rule = client.post("/api/rule/keep").json()["rule"]
    assert (rule["needed"], rule["games"], rule["done"]) == (2 * rules.LASTS, rules.LASTS, False)


def test_a_rule_nobody_played_with_leaves_no_trace(client, connection):
    before(connection)
    for key in ("free", "check"):
        body = client.put("/api/rule", json={"rule": key}).json()
    assert body["rule"]["key"] == "check" and body["past"] == []
    assert client.put("/api/rule", json={"rule": "luck"}).status_code == 422
    since(connection, 2)
    past = client.put("/api/rule", json={"rule": "free"}).json()["past"]
    assert past[0]["games"] == 2 and past[0]["verdict"] is None


def test_without_clock_times_only_mistakes_are_judged(client, connection):
    before(connection, clocks=False)
    client.put("/api/rule", json={"rule": "threatened"})
    since(connection, rules.LASTS, clocks=False)
    rule = client.get("/api/rule").json()["rule"]
    assert rule["timed"] == 0 and rule["verdict"]["slow"] is None and rule["verdict"]["wrong"]["change"] == "same"


def test_chance_is_rarely_called_a_change():
    rng, said = random.Random(5), 0

    def game():
        timed = rng.randint(3, 12)
        right = sum(rng.random() < 0.9 for _ in range(timed))
        return {"facts": {"free": {"times": timed, "right": right, "timed": timed,
                                   "slow": sum(rng.random() < 0.55 for _ in range(timed))}}}

    for _ in range(300):
        verdict = rules._judge([game() for _ in range(20)], [game() for _ in range(60)], "free")
        said += any(v["change"] != "same" for v in verdict.values())
    assert said / 300 <= 0.08


def test_one_account_does_not_see_anothers_rule(client, connection):
    before(connection)
    client.get("/api/rule")
    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@example.com", "password": "secret-123"})
    assert client.get("/api/rule").json()["rule"] is None


def test_the_look_back_and_the_session_end_with_the_same_rule(client, connection):
    before(connection)
    text = client.get("/api/rule").json()["rule"]["text"]
    client.post("/api/today/setup", json={"rating": 1200, "goal": "endgame", "minutes": 10})
    ending = {}
    last = {}
    for _ in range(60):
        body = client.post("/api/today/next", json=last).json()
        if body["question"] is None:
            ending = body["ending"]
            break
        last = {"after": body["question"]["item"], "seconds": 170}
        if body["question"]["kind"] in ("new", "card"):
            client.post(f"/api/today/items/{last['after']}/skip", json={"seconds": 170})
    assert ending["rule"] == text and ending["because"] is None
    assert debrief.ending(connection, 1, "old1")["rule"] == {"name": RULES["threatened"].name, "text": text, "game": None}
