"""Preparing for an opponent, and links to a single review."""

from __future__ import annotations

import time
from pathlib import Path

from fastapi.testclient import TestClient

from server.opponent_prep import scout
from tests.puzzles.test_review_extras import PGN, _client


def _game(moves: str, color: str, result: str, name: str, rating: int = 1500):
    pgn = f'[Result "{result}"]\n[Opening "{name}"]\n\n{moves} {result}'
    return pgn, {"user_color": color, "user_rating": rating, "opponent_rating": 1500}


def test_scout_finds_the_line_that_goes_badly() -> None:
    games = [_game("1. e4 c5 2. Nf3 d6", "white", "0-1", "Sicilian Defense")] * 8
    games += [_game("1. e4 e5 2. Nf3 Nc6", "white", "1-0", "Italian Game")] * 12
    games += [_game("1. d4 d5", "black", "1/2-1/2", "Queen's Gambit")] * 2
    found = scout(games)
    white = found["sides"]["white"]
    assert (found["games"], white["games"]) == (22, 20)
    assert [row["opening"] for row in white["lines"]] == ["Italian Game", "Sicilian Defense"]
    target = white["targets"][0]
    assert target["opening"] == "Sicilian Defense" and target["clear"]
    assert target["line_san"] == ["e4", "c5", "Nf3", "d6"]
    # Two draws as Black say what they play, not that it goes badly.
    assert found["sides"]["black"]["targets"] == []


def test_a_few_bad_games_are_not_called_clear() -> None:
    results = ["0-1", "0-1", "0-1", "1-0", "1/2-1/2"]
    found = scout([_game("1. e4 c5", "white", r, "Sicilian Defense") for r in results])
    [target] = found["sides"]["white"]["targets"]
    assert target["weak"] and not target["clear"]


def test_unreadable_and_set_up_games_are_left_out() -> None:
    odd = '[SetUp "1"]\n[FEN "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1"]\n[Result "1-0"]\n\n1. e4 1-0'
    meta = {"user_color": "white", "user_rating": 1500, "opponent_rating": 1500}
    assert scout([("", meta), (odd, meta)])["games"] == 0


def _review(client: TestClient, tier: str = "shallow") -> str:
    body = client.post("/api/review", json={
        "pgn": PGN, "source": "pgn", "user_color": "white", "depth_tier": tier,
    }).json()
    for _ in range(200):
        if client.get(f"/api/review/{body['review_id']}").json()["status"] == "complete":
            return body["review_id"]
        time.sleep(0.02)
    raise AssertionError("review did not finish")


def test_a_shared_review_opens_without_an_account_until_it_is_stopped(tmp_path: Path) -> None:
    client = _client(tmp_path)
    review_id = _review(client)
    assert client.get(f"/api/review/{review_id}").json()["share_token"] is None
    token = client.post(f"/api/review/{review_id}/share").json()["token"]
    assert client.post(f"/api/review/{review_id}/share").json()["token"] == token

    visitor = TestClient(client.app)
    shared = visitor.get(f"/api/shared/{token}")
    assert shared.status_code == 200
    body = shared.json()
    assert len(body["moves"]) == 7 and body["white_name"] == "alice"
    assert not {"user_id", "review_id", "game_id", "user_rating"} & body.keys()
    assert visitor.get(f"/api/review/{review_id}").status_code == 401
    assert visitor.delete(f"/api/review/{review_id}/share").status_code == 401

    assert client.delete(f"/api/review/{review_id}/share").json() == {"removed": True}
    assert visitor.get(f"/api/shared/{token}").status_code == 404


def test_deleting_a_review_ends_its_link(tmp_path: Path) -> None:
    client = _client(tmp_path)
    review_id = _review(client)
    token = client.post(f"/api/review/{review_id}/share").json()["token"]
    assert client.delete(f"/api/review/{review_id}").status_code == 200
    assert client.get(f"/api/shared/{token}").status_code == 404


def test_the_link_follows_the_game_from_quick_to_full_review(tmp_path: Path) -> None:
    client = _client(tmp_path)
    quick = _review(client)
    token = client.post(f"/api/review/{quick}/share").json()["token"]
    full = _review(client, "full")
    assert full != quick
    assert client.get(f"/api/shared/{token}").json()["depth_tier"] == "full"
    assert client.get(f"/api/review/{full}").json()["share_token"] == token
    assert client.delete(f"/api/review/{full}/share").json() == {"removed": True}
    assert client.get(f"/api/shared/{token}").status_code == 404
