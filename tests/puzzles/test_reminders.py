"""Reminders: the message format, who may be sent to, and when one is due."""

import base64
import json
from datetime import datetime, timedelta, timezone

import http_ece
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from fastapi.testclient import TestClient

from server import db, push, reminders
from server.main import create_app
from server.when import iso

ORIGIN = {"Origin": "https://chess.example"}


def b64(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def unb64(text):
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Phone:
    """The browser's half: it can read what is sent to it."""

    def __init__(self, name="one"):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.auth = b"0123456789abcdef"
        self.endpoint = f"https://fcm.googleapis.com/fcm/send/{name}"

    def body(self, **changes):
        point = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        return {"endpoint": self.endpoint, "p256dh": b64(point), "auth": b64(self.auth), "label": "Phone"} | changes

    def read(self, content):
        return json.loads(http_ece.decrypt(
            content, private_key=self.key, auth_secret=self.auth, version="aes128gcm"))


@pytest.fixture
def sent(monkeypatch):
    calls = []
    monkeypatch.setattr(push, "POST", lambda url, content, headers: calls.append((url, content, headers)) or 201)
    return calls


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "t.db")
    with TestClient(app) as client:
        client.post("/api/auth/register", json={"email": "a@example.com", "password": "secret-123"})
        client.app = app
        yield client


@pytest.fixture
def connection(client):
    connection = db.connect(client.app.state.db_path)
    yield connection
    connection.close()


def _subscribe(client, phone):
    answer = client.post("/api/reminders/devices", json=phone.body(), headers=ORIGIN)
    assert answer.status_code == 200, answer.text
    return answer.json()


def _user(connection, zone="UTC"):
    connection.execute("UPDATE users SET timezone = ? WHERE id = 1", (zone,))
    connection.commit()
    return connection.execute("SELECT * FROM users WHERE id = 1").fetchone()


def _game(connection, played, game="g1", loss=30.0):
    connection.execute(
        "INSERT INTO games (game_id, source, pgn, white_name, black_name, result, played_at) "
        "VALUES (?, 'pgn', '', 'me', 'them', '0-1', ?)", (game, iso(played)))
    connection.execute(
        "INSERT INTO reviews (review_id, user_id, game_id, user_color, status, depth_tier) "
        "VALUES (?, 1, ?, 'white', 'complete', 'shallow')", (game, game))
    connection.execute(
        "INSERT INTO review_moves (review_id, ply, san, is_user_move, phase, win_prob, delta_w, detail) "
        "VALUES (?, 1, 'e4', 1, 'opening', 0.5, ?, '{}')", (game, loss))
    connection.commit()


def test_a_message_only_the_device_can_read_signed_by_this_site(client, sent):
    phone = Phone()
    state = _subscribe(client, phone)
    assert client.post("/api/reminders/test").json() == {"sent": 1}
    url, content, headers = sent[0]
    assert url == phone.endpoint
    assert b"Reminders" not in content
    assert phone.read(content)["title"] == "Reminders work"

    token, key = headers["Authorization"].removeprefix("vapid t=").split(", k=")
    assert key == state["public_key"]
    head, claims, signature = token.split(".")
    raw = unb64(signature)
    ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), unb64(key)).verify(
        encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
        f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    said = json.loads(unb64(claims))
    assert said["aud"] == "https://fcm.googleapis.com"
    assert said["sub"] == "https://chess.example", "never the player's email"


@pytest.mark.parametrize("endpoint", [
    "http://fcm.googleapis.com/x", "https://example.com/push/x", "https://fcm.googleapis.com.evil.test/x",
    "https://127.0.0.1/x-long-enough", "https://fcm.googleapis.com:8443/x", "https://a@fcm.googleapis.com/x",
])
def test_only_real_push_services_are_accepted(client, endpoint):
    answer = client.post("/api/reminders/devices", json=Phone().body(endpoint=endpoint), headers=ORIGIN)
    assert answer.status_code == 422


def test_bad_keys_and_plain_http_are_refused(client):
    assert client.post(
        "/api/reminders/devices", json=Phone().body(p256dh="A" * 87), headers=ORIGIN).status_code == 422
    assert client.post(
        "/api/reminders/devices", json=Phone().body(), headers={"Origin": "http://192.168.1.5:8000"},
    ).status_code == 400


def test_a_device_that_is_gone_is_forgotten(client, monkeypatch):
    _subscribe(client, Phone())
    monkeypatch.setattr(push, "POST", lambda *a: 410)
    assert client.post("/api/reminders/test").json() == {"sent": 0}
    assert client.get("/api/reminders").json()["devices"] == []


def test_a_browser_belongs_to_the_last_account_that_asked(client, connection):
    phone = Phone()
    _subscribe(client, phone)
    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@example.com", "password": "secret-123"})
    assert len(_subscribe(client, phone)["devices"]) == 1
    assert [r[0] for r in connection.execute("SELECT user_id FROM push_devices")] == [2]
    client.post("/api/reminders/devices/forget", json={"endpoint": phone.endpoint})
    assert connection.execute("SELECT COUNT(*) FROM push_devices").fetchone()[0] == 0


def test_the_daily_reminder_keeps_to_the_players_clock(client, connection):
    user = _user(connection, "America/New_York")
    reminders.save_settings(connection, 1, "19:00", False)

    def at(hour, minute=0):  # New York is five hours behind in January
        return reminders.due(connection, user, datetime(2026, 1, 11, hour, minute, tzinfo=timezone.utc))

    assert reminders.due(connection, user, datetime(2026, 1, 10, 23, 59, tzinfo=timezone.utc)) == []
    assert at(0, 5)[0]["ref"] == "2026-01-10"
    assert at(3) == [], "too late to be worth it"
    connection.execute(
        "INSERT INTO daily_sessions (user_id, day, completed_at) VALUES (1, '2026-01-10', '2026-01-10')")
    assert at(0, 5) == []


def test_after_a_game_once_the_player_has_stopped(client, connection):
    user = _user(connection)
    reminders.save_settings(connection, 1, None, True)
    now = datetime.now(timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0)
    _game(connection, now - timedelta(minutes=50))
    assert [m["ref"] for m in reminders.due(connection, user, now)] == ["g1"]
    assert reminders.due(connection, user, now + timedelta(hours=7, minutes=30)) == [], "night"
    assert reminders.due(connection, user, now + timedelta(hours=6)) == [], "hours ago"
    _game(connection, now - timedelta(minutes=5), "g2", loss=0)
    assert reminders.due(connection, user, now) == [], "still playing"
    message = reminders.due(connection, user, now + timedelta(minutes=30))[0]
    assert message["body"] == "You lost against them. One move mattered most."
    connection.execute("INSERT INTO debriefs (user_id, game_id) VALUES (1, 'g1')")
    assert reminders.due(connection, user, now + timedelta(minutes=30)) == [], "already looked at"


def test_nothing_is_sent_unasked_or_twice(client, connection, sent):
    phone = Phone()
    _subscribe(client, phone)
    _user(connection)
    now = datetime.now(timezone.utc).replace(hour=15, minute=0, second=0, microsecond=0)
    _game(connection, now - timedelta(hours=1))
    assert reminders.tick(connection, now) == 0
    reminders.save_settings(connection, 1, "14:30", True)
    asked = []
    assert reminders.tick(connection, now, lambda *a: asked.append(a)) == 2
    assert reminders.tick(connection, now + timedelta(minutes=1)) == 0
    assert asked == [(1, reminders.SYNC_EVERY)]
    assert {phone.read(c)["tag"] for _, c, _ in sent} == {"daily", "game"}


def test_at_most_two_games_a_day(client, connection):
    user = _user(connection)
    reminders.save_settings(connection, 1, None, True)
    now = datetime.now(timezone.utc).replace(hour=20, minute=0, second=0, microsecond=0)
    for ref in ("a", "b"):
        connection.execute(
            "INSERT INTO reminders_sent (user_id, kind, ref, sent_at) VALUES (1, 'game', ?, datetime(?))",
            (ref, iso(now - timedelta(hours=3))))
    _game(connection, now - timedelta(hours=1))
    assert reminders.due(connection, user, now) == []


def test_a_site_that_is_down_is_not_asked_every_minute(client, connection):
    connection.execute("UPDATE users SET chesscom_username = 'x' WHERE id = 1")
    connection.commit()
    client.app.state.review_engine_factory = lambda: (_ for _ in ()).throw(RuntimeError("no engine"))
    assert client.app.state.sync_user(1, timedelta(minutes=30)) is True
    assert client.app.state.sync_user(1, timedelta(minutes=30)) is False
