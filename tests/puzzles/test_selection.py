import sqlite3
from pathlib import Path


from server import db
from server.selection import roll_bucket, select_next_position


def test_half_is_tactical_and_half_is_quiet() -> None:
    rng = SequenceRng([0.0, 0.49, 0.5, 0.99])
    assert [roll_bucket(rng) for _ in range(4)] == ["tactical", "tactical", "quiet", "quiet"]


def test_a_puzzle_from_an_opening_is_a_puzzle_like_any_other(tmp_path: Path) -> None:
    with db.connect(tmp_path / "trainer.db") as conn:
        tagged = insert_tactical(conn, rating=1500, opening_tag="london")
        insert_quiet(conn)
        rng = AlwaysFirstBucketRng(target=0.0)  # tactical
        assert select_next_position(conn, user_id=1, user_rating=1500, rng=rng)["id"] == tagged


def test_select_falls_back_when_preferred_bucket_empty(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    with db.connect(db_path) as conn:
        insert_quiet(conn)
        # No tactical at all

    with db.connect(db_path) as conn:
        rng = AlwaysFirstBucketRng(target=0.0)  # prefers tactical
        position = select_next_position(
            conn, user_id=1, user_rating=1500, rng=rng
        )

    assert position is not None
    assert position["classification"] == "quiet"


def test_select_excludes_recent_attempts(tmp_path: Path) -> None:
    db_path = tmp_path / "trainer.db"
    with db.connect(db_path) as conn:
        user = db.get_singleton_user(conn)
        recent_id = insert_tactical(conn, rating=1500, opening_tag=None)
        record_attempt(conn, user["id"], recent_id)
        # Only one tactical in range; if it gets excluded, must fall through to quiet
        fresh_quiet = insert_quiet(conn)

    with db.connect(db_path) as conn:
        rng = AlwaysFirstBucketRng(target=0.0)  # prefers tactical
        position = select_next_position(
            conn,
            user_id=db.get_singleton_user(conn)["id"],
            user_rating=1500,
            rng=rng,
        )

    assert position is not None
    assert position["id"] == fresh_quiet


class SequenceRng:
    def __init__(self, values: list[float]) -> None:
        self.values = list(values)

    def random(self) -> float:
        return self.values.pop(0)

    def choice(self, items: list[object]) -> object:
        return items[0]


class AlwaysFirstBucketRng:
    """random.Random stand-in that always rolls a fixed value."""

    def __init__(self, target: float) -> None:
        self.target = target

    def random(self) -> float:
        return self.target

    def choice(self, items: list[object]) -> object:
        return items[0]


def insert_tactical(
    conn: sqlite3.Connection,
    rating: int,
    opening_tag: str | None,
) -> int:
    cursor = conn.execute(
        """
        INSERT INTO positions (
            fen, side_to_move, source, classification, opening_tag,
            best_move, best_eval, solution_moves, themes, rating, rating_deviation
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
            "w",
            "lichess_puzzle",
            "tactical",
            opening_tag,
            "e2e4",
            60.0,
            "e2e4",
            None,
            rating,
            None,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def insert_quiet(conn: sqlite3.Connection) -> int:
    cursor = conn.execute(
        """
        INSERT INTO positions (
            fen, side_to_move, source, classification, opening_tag,
            best_move, best_eval, solution_moves, themes, rating, rating_deviation
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1",
            "w",
            "pipeline_quiet",
            "quiet",
            None,
            "e2e4",
            10.0,
            None,
            None,
            1500,
            None,
        ),
    )
    conn.commit()
    return int(cursor.lastrowid)


def record_attempt(conn: sqlite3.Connection, user_id: int, position_id: int) -> None:
    conn.execute(
        """
        INSERT INTO attempts (
            user_id, position_id, user_move, eval_loss, grade,
            user_rating_before, user_rating_after
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (user_id, position_id, "e2e4", 0.0, "best", 1500, 1500),
    )
    conn.commit()


def test_append_only_bank_samples_matches_evenly_and_uses_skill_ratings(tmp_path):
    from collections import Counter
    from server.position_bank import random_positions

    with db.connect(tmp_path / "test.db") as conn:
        user = db.get_singleton_user(conn)
        for _ in range(90):
            insert_tactical(conn, rating=1500, opening_tag=None)
        for _ in range(10):
            insert_quiet(conn)
        rng = SequenceRng([(i + 0.5) / 100 for i in range(100)])
        picks = Counter(random_positions(conn, "classification = 'quiet'", rng=rng)[0]["id"]
                        for _ in range(100))
        assert len(picks) == 10 and set(picks.values()) == {10}
        hard = insert_tactical(conn, rating=2100, opening_tag=None)
        assert select_next_position(conn, user["id"], 1500, ratings={"tactical": 2100},
                                    rng=AlwaysFirstBucketRng(0.0))["id"] == hard


def test_sparse_bank_always_returns_matching_distinct_positions(tmp_path):
    import random
    from server.position_bank import random_positions

    with db.connect(tmp_path / "sparse.db") as conn:
        wanted = {insert_quiet(conn) for _ in range(4)}
        last = insert_tactical(conn, rating=1250, opening_tag=None)
        conn.execute("UPDATE positions SET id=500000 WHERE id=?", (last,))
        group = random_positions(conn, "classification = ?", ("quiet",), limit=6, rng=random.Random(1))
        assert len(group) == 4 and {row["id"] for row in group} == wanted
        assert not random_positions(conn, "rating = 9999", rng=random.Random(2))


def test_a_rare_theme_in_a_large_bank_does_not_read_all_of_it(tmp_path):
    import random
    from collections import Counter
    from server.position_bank import random_positions

    rare = "themes LIKE '%rare%'"
    with db.connect(tmp_path / "large.db") as conn:
        conn.executemany(
            "INSERT INTO positions (id, fen, side_to_move, source, classification, best_move, "
            "best_eval, themes, rating) VALUES (?, 'x', 'w', 's', 'tactical', '', 0, ?, 1500)",
            ((i, "fork,rare" if i % 2_000 == 0 else "fork") for i in range(1, 400_001)),
        )
        steps = [0]
        conn.set_progress_handler(lambda: steps.__setitem__(0, steps[0] + 1), 1_000)
        rng = random.Random(3)
        picks = Counter(random_positions(conn, rare, rng=rng)[0]["id"] for _ in range(60))
        each = steps[0] / 60
        steps[0] = 0
        conn.execute(f"SELECT COUNT(*) FROM positions NOT INDEXED WHERE {rare}").fetchone()
        assert each < steps[0] / 10
        assert len(picks) > 40 and all(i % 2_000 == 0 for i in picks)
        many = random_positions(conn, rare, limit=30, rng=rng)
        assert len({row["id"] for row in many}) == 30
        # Too rare for any stretch: still found.
        conn.execute("UPDATE positions SET themes = 'single' WHERE id = 399999")
        assert random_positions(conn, "themes = 'single'", rng=rng)[0]["id"] == 399_999
