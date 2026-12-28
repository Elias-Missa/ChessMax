"""The feed shows the ideas a player misses more often, and stays mixed."""

from __future__ import annotations

import csv
import io
import random
from collections import Counter
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest

from pipeline.import_puzzles import import_puzzles
from pipeline.seed_demo import add_bundled_puzzles
from server import db, focus, followups, ideas
from server.focus import Focus
from server.selection import select_next_position
from tests.puzzles.test_mistakes_api import make_client, seed_puzzle

TODAY = date(2026, 12, 27)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    path = tmp_path / "trainer.db"
    with db.connect(path) as connection:
        db.get_singleton_user(connection)
        assert add_bundled_puzzles(connection) == sum(map(len, followups.bundled().values()))
    return path


@pytest.fixture
def connection(path: Path):
    connection = db.connect(path)
    yield connection
    connection.close()


def _missed(path: Path, idea: str, n: int, *, days_ago: int = 0) -> None:
    for i in range(n):
        seed_puzzle(
            path, idea=idea, tactic="missed", user_actual_move=f"m{idea}{i}{days_ago}",
            game_date=(TODAY - timedelta(days=days_ago)).isoformat(),
        )


def _answered(connection, idea: str, n: int, *, solved: int, rated: int = 1) -> None:
    ids = [r[0] for r in connection.execute(
        "SELECT id FROM positions WHERE source_id IN (%s) LIMIT ?" % ",".join(
            repr(e["id"]) for e in followups.bundled()[idea]), (n,))]
    assert len(ids) == n
    connection.executemany(
        "INSERT INTO attempts (user_id, position_id, user_move, eval_loss, grade, user_rating_before, "
        "user_rating_after, rated, solved, timestamp) VALUES (1, ?, 'x', 0, 'x', 1500, 1500, ?, ?, ?)",
        [(i, rated, solved, f"{TODAY} 10:00:00") for i in ids],
    )
    connection.commit()


def test_without_misses_every_puzzle_is_random(connection) -> None:
    assert focus.of(connection, 1, today=TODAY) == Focus(0.0, {})
    _answered(connection, "fork", 5, solved=1)
    assert focus.of(connection, 1, today=TODAY) == Focus(0.0, {})


def test_the_share_grows_with_what_is_known_and_stays_below_the_cap(connection, path) -> None:
    shares = []
    for n in (1, 4, 40, 300):
        _missed(path, "fork", n, days_ago=len(shares))
        shares.append(focus.of(connection, 1, today=TODAY).share)
    assert shares == sorted(shares) and shares[0] < 0.06 and 0.45 < shares[-1] < focus.MOST


def test_an_old_miss_counts_less_and_so_does_an_idea_that_goes_right(connection, path) -> None:
    _missed(path, "fork", 4)
    _missed(path, "pin", 4, days_ago=2 * focus.HALF_LIFE)
    _missed(path, "skewer", 4)
    before = focus.of(connection, 1, today=TODAY).weights
    assert before["fork"] == pytest.approx(4 * before["pin"]) == before["skewer"]

    _answered(connection, "skewer", 6, solved=1)
    after = focus.of(connection, 1, today=TODAY).weights
    assert after["skewer"] < after["fork"] / 3
    _answered(connection, "skewer", 12, solved=0)
    assert focus.of(connection, 1, today=TODAY).weights["skewer"] > after["skewer"]


def test_a_puzzle_where_the_theme_was_known_says_nothing(connection, path) -> None:
    _missed(path, "fork", 4)
    before = focus.of(connection, 1, today=TODAY)
    _answered(connection, "pin", 6, solved=0, rated=0)
    assert focus.of(connection, 1, today=TODAY) == before


def test_another_players_misses_do_not_count(connection, path) -> None:
    _missed(path, "fork", 4)
    assert focus.of(connection, 2, today=TODAY) == Focus(0.0, {})


def test_the_feed_leans_towards_the_idea_and_keeps_the_rest(connection) -> None:
    wanted, rng = Focus(0.5, {"fork": 1.0}), random.Random(7)
    seen: Counter[str | None] = Counter()
    for _ in range(400):
        row = select_next_position(connection, 1, 1500, rng=rng, focus=wanted)
        assert 1300 <= row["rating"] <= 1700, "no easier or harder than the rest"
        seen[focus.idea_of_puzzle(row)] += 1
    # Half of a tactical feed, and the bank's own forks in the other half.
    assert 0.35 < seen["fork"] / 400 < 0.65
    assert len(seen) >= 12


def test_an_idea_is_never_repeated_to_fill_its_share(connection) -> None:
    wanted, rng = Focus(1.0, {"fork": 1.0}), random.Random(7)
    connection.execute(
        "INSERT INTO attempts (user_id, position_id, user_move, eval_loss, grade, user_rating_before, "
        "user_rating_after, solved, timestamp) SELECT 1, id, 'x', 0, 'x', 1500, 1500, 1, "
        "datetime('now', '-40 days') FROM positions WHERE themes LIKE '%fork%'"
    )
    # Enough later answers to push those out of the last 50.
    connection.execute(
        "INSERT INTO attempts (user_id, position_id, user_move, eval_loss, grade, user_rating_before, "
        "user_rating_after, solved) SELECT 1, id, 'x', 0, 'x', 1500, 1500, 1 FROM positions "
        "WHERE themes LIKE '%mateIn1%' LIMIT 50"
    )
    picked = [select_next_position(connection, 1, 1500, rng=rng, focus=wanted) for _ in range(60)]
    assert sum(focus.idea_of_puzzle(row) == "fork" for row in picked) < 20


def test_the_idea_is_named_after_the_answer_only(tmp_path: Path, path: Path) -> None:
    client = make_client(tmp_path)
    client.app.state.analyze_fn = lambda *_a, **_k: {"top_moves": []}
    _missed(path, "hanging", 3)
    shown = client.get("/api/puzzle/next").json()
    assert set(shown) == {"position_id", "replay", "fen", "side_to_move"}

    entry = followups.bundled()["hanging"][0]
    with db.connect(path) as connection:
        puzzle = connection.execute(
            "SELECT id FROM positions WHERE source_id = ?", (entry["id"],)).fetchone()[0]

    def answer(**body: Any) -> dict[str, Any]:
        return client.post(f"/api/puzzle/{puzzle}/attempt", json={"move": entry["line"], **body}).json()

    solved = answer()
    assert solved["solved"] and solved["idea"] == ideas.IDEAS["hanging"].name
    assert solved["idea_in_games"] == 3
    assert answer(practice=True)["idea_in_games"] == 0, "filtered practice does not follow the mistakes"


def test_the_bundled_puzzles_are_added_once_and_the_full_import_knows_them(connection) -> None:
    before = connection.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
    assert add_bundled_puzzles(connection) == 0
    entry = followups.bundled()["mate_1"][0]
    out = io.StringIO()
    writer = csv.DictWriter(out, ["PuzzleId", "FEN", "Moves", "Rating", "RatingDeviation", "Themes"])
    writer.writeheader()
    # The file starts one move earlier, so any legal pair of moves will do here.
    writer.writerow({
        "PuzzleId": entry["id"], "FEN": "4k3/8/8/8/8/8/4R3/4K3 b - - 0 1", "Moves": "e8d8 e2e7",
        "Rating": 1200, "RatingDeviation": 80, "Themes": "mateIn1",
    })
    out.seek(0)
    import_puzzles(out, connection)
    assert connection.execute("SELECT COUNT(*) FROM positions").fetchone()[0] == before
