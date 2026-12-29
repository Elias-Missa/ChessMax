"""Mistakes named by their idea, and a new position with that idea afterwards."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import chess
import pytest

from server import db, followups, ideas, practice
from server.migrations import migrate
from tests.puzzles.test_mistakes_api import make_client, seed_puzzle
from tests.puzzles.test_practice_queue import make_due

#: From Lichess's puzzles (CC0): idea, position, the line, the move before it.
KNOWN = [
    ("mate_1", "5R2/8/6P1/8/8/5pk1/r7/5K2 b - - 2 60", "a2a1", "g8f8"),
    ("back_rank", "6k1/ppp3pp/8/4p3/3nNrP1/3P4/P1Q3PP/5R1K b - - 0 24", "f4f1", "d1c2"),
    ("mate_2", "8/5KPk/8/8/8/8/8/q7 w - - 0 58", "g7g8q h7h6 g8g6", "a2a1q"),
    ("mate_3", "8/3R2p1/3p1k1p/8/3P1PPK/2r5/7P/8 b - - 4 41", "g7g5 f4g5 h6g5 h4h5 c3h3", "g3h4"),
    ("hanging", "6k1/5p2/2P3p1/1R2b3/4P2P/5rPK/8/8 w - - 0 46", "b5e5 f3c3 e5e8", "a3f3"),
    ("fork", "8/5Pkp/8/1p3P1P/4n3/1B6/8/5K2 b - - 0 47", "e4d2 f1e1 d2b3", "h4h5"),
    ("pin", "8/6p1/6kp/4p3/4r3/R7/4B1K1/8 w - - 0 54", "e2d3 g6g5 d3e4", "b4e4"),
    ("skewer", "6Q1/8/5k2/q7/2K5/8/8/8 b - - 10 75", "a5a2 c4c3 a2g8", "c5c4"),
    ("discovered_attack", "8/8/4p1kp/5p2/1r4PR/5P2/6K1/8 w - - 2 44", "g4f5 g6f5 h4b4", "g7g6"),
    ("overloaded_defender", "8/5ppk/4p2p/p2pP3/1r1N3P/1q6/2RQ1PPK/8 b - - 9 35", "b4d4 d2d4 b3c2", "f3d4"),
    ("removed_defender", "1r5k/6pp/4q3/1N2Qp2/2pPbP2/4P1PP/5K2/R7 b - - 1 36", "e6e5 f4e5 b8b5", "c5e5"),
    ("deflection", "8/8/2R5/8/6K1/5r2/5k2/8 w - - 50 86", "c6c2 f2e3 c2c3 e3d4 c3f3", "e2f2"),
    ("zwischenzug", "8/6pk/5q2/5b2/5P2/3R2KP/3Q4/8 b - - 0 57", "f6g6 g3f2 f5d3", "d4d3"),
    ("trapped", "2r2k2/R1P5/8/p2p4/Bbb3P1/5K2/8/8 w - - 3 51", "a4d7 c8c7 a7c7", "d6b4"),
    ("promotion", "8/PK4q1/2P5/8/1Pk5/8/8/8 w - - 1 62", "c6c7 g7e7 a7a8q", "g2g7"),
]
FORK = "8/5Pkp/8/1p3P1P/4n3/1B6/8/5K2 b - - 0 47"
FORK_LINE = "e4d2 f1e1 d2b3 e1d1 b5b4 d1c2"
QUIET = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"


def test_every_idea_has_an_example_here() -> None:
    assert [k[0] for k in KNOWN] and {k[0] for k in KNOWN} == set(ideas.IDEAS)


@pytest.mark.parametrize(("name", "fen", "line", "last"), KNOWN, ids=[k[0] for k in KNOWN])
def test_a_line_is_named_after_what_it_does_for_either_colour(name, fen, line, last) -> None:
    assert ideas.idea_of(fen, line.split(), last_uci=last) == name
    flipped = [_mirror(uci) for uci in line.split()]
    assert ideas.idea_of(chess.Board(fen).mirror().fen(), flipped, last_uci=_mirror(last)) == name


def _mirror(uci: str) -> str:
    return uci[0] + str(9 - int(uci[1])) + uci[2] + str(9 - int(uci[3])) + uci[4:]


def test_a_line_that_wins_nothing_has_no_name_and_asks_for_one_move() -> None:
    line = ["f1b5", "a7a6", "b5a4", "g8f6"]
    assert ideas.idea_of(QUIET, line) is None
    assert ideas.lesson_line(QUIET, line) == ["f1b5"]


def test_an_even_trade_is_not_a_piece_left_to_take() -> None:
    # 1.e4 d5 2.exd5 Qxd5: taking the queen back would be, but pawn for pawn is not.
    board = chess.Board()
    for san in ("e4", "d5", "exd5"):
        board.push_san(san)
    assert ideas.idea_of(board.fen(), ["d8d5", "b1c3"], taken=1) is None


def test_a_card_asks_up_to_where_the_line_has_won() -> None:
    assert ideas.lesson_line(FORK, FORK_LINE.split()) == ["e4d2", "f1e1", "d2b3"]
    mate = "d8h4"
    board = chess.Board()
    for san in ("f3", "e5", "g4"):
        board.push_san(san)
    assert ideas.lesson_line(board.fen(), [mate]) == [mate]


# --------------------------------------------------------------------------- #
# Cards                                                                        #
# --------------------------------------------------------------------------- #


def _fork(path: Path, **over: Any) -> int:
    return seed_puzzle(path, **{
        "fen": FORK, "side_to_move": "b", "user_color": "b", "best_move": "e4d2",
        "solution_moves": FORK_LINE, "user_actual_move": "e4f6", "game_id": None, **over,
    })


def _card(client, **params: Any) -> dict[str, Any]:
    return client.get("/api/practice/next", params={"kind": "mistake", "early": True, **params}).json()["card"]


def _solve(client, card_id: int, *moves: str) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for move in moves:
        out = client.post(f"/api/practice/{card_id}/attempt", json={"move": move}).json()
    return out


def _client(tmp_path: Path):
    client = make_client(tmp_path)
    client.app.state.analyze_fn = None  # listed moves need no engine
    return client


def test_a_missed_tactic_is_practised_to_its_end(tmp_path: Path) -> None:
    client = _client(tmp_path)
    _fork(tmp_path / "trainer.db")
    card = _card(client)
    assert card["moves_to_find"] == 2 and "d2b3" not in str(card)
    first = _solve(client, card["card_id"], "e4d2")
    assert first["status"] == "continue" and first["reply_uci"] == "f1e1"
    wrong = _solve(client, card["card_id"], "h7h6")
    # The game went wrong a move earlier, so that is what it is compared with.
    assert (wrong["status"], wrong["first_san"], wrong["game_move_san"]) == ("failed", "Nd2+", "Nf6")
    assert wrong["idea"] == "a fork" and wrong["follow_up"] is None


def test_old_cards_get_the_whole_line_and_keep_their_schedule(tmp_path: Path) -> None:
    client = _client(tmp_path)
    path = tmp_path / "trainer.db"
    _fork(path)
    card_id = _card(client)["card_id"]
    make_due(path, card_id, days_ago=4)
    with db.connect(path) as connection:
        connection.execute("UPDATE practice_cards SET line = 'e4d2', reps = 3, muted = 1")
        connection.execute("ALTER TABLE mistake_puzzles DROP COLUMN idea")
        connection.execute("DELETE FROM schema_version WHERE version = 25")
        before = tuple(connection.execute("SELECT due_at, reps, muted FROM practice_cards").fetchone())
        connection.commit()
        migrate(connection)
        row = connection.execute("SELECT * FROM practice_cards").fetchone()
        assert row["line"] == "e4d2 f1e1 d2b3"
        assert (row["due_at"], row["reps"], row["muted"]) == before
        practice.sync_mistakes(connection, 1)
        assert connection.execute("SELECT idea FROM mistake_puzzles").fetchone()[0] == "fork"


def test_a_saved_review_position_is_cut_the_same_way(tmp_path: Path) -> None:
    client = _client(tmp_path)
    client.post("/api/practice", json={"fen": FORK, "line": FORK_LINE.split(), "ref": "r"})
    card = client.get("/api/practice/next").json()["card"]
    assert card["moves_to_find"] == 2


# --------------------------------------------------------------------------- #
# The new position                                                             #
# --------------------------------------------------------------------------- #


def _remembered(client, path: Path, *, days_ago: float = 3) -> dict[str, Any]:
    """The fork, answered right after some days."""

    card = _card(client)
    make_due(path, card["card_id"], days_ago=days_ago)
    return _solve(client, card["card_id"], "e4d2", "d2b3")


def test_a_remembered_mistake_is_followed_by_an_unseen_position(tmp_path: Path) -> None:
    client, path = _client(tmp_path), tmp_path / "trainer.db"
    _fork(path)
    solved = _remembered(client, path)
    new = solved["follow_up"]
    assert solved["status"] == "solved" and solved["idea"] == "a fork"
    assert new["fen"] != FORK and new["against"] is False
    assert "line" not in new and "idea" not in new, "the answer is not given away"

    with db.connect(path) as connection:
        row = connection.execute("SELECT * FROM idea_followups").fetchone()
    line = row["line"].split()
    assert row["idea"] == "fork" and ideas.idea_of(row["fen"], line, last_uci=row["last_move"]) == "fork"
    url = f"/api/practice/followup/{new['follow_up']}"
    assert client.post(f"{url}/attempt", json={"move": "a1a1"}).status_code == 400
    assert client.get(url).json() == new
    for move in line[::2]:
        out = client.post(f"{url}/attempt", json={"move": move}).json()
    assert out["status"] == "solved" and out["idea"] == "a fork" and not out["queued"]
    assert client.post(f"{url}/attempt", json={"move": line[0]}).status_code == 400, "answered once"
    with db.connect(path) as connection:
        assert connection.execute("SELECT solved FROM idea_followups").fetchone()[0] == 1
        assert connection.execute("SELECT COUNT(*) FROM practice_cards").fetchone()[0] == 1

    client.post("/api/auth/logout")
    client.post("/api/auth/register", json={"email": "b@example.com", "password": "secret-123"})
    assert client.get(url).status_code == 404


def test_missing_the_new_position_puts_it_in_the_queue(tmp_path: Path) -> None:
    client, path = _client(tmp_path), tmp_path / "trainer.db"
    _fork(path)
    new = _remembered(client, path)["follow_up"]
    with db.connect(path) as connection:
        best = connection.execute("SELECT line FROM idea_followups").fetchone()[0].split()[0]
    wrong = next(m.uci() for m in chess.Board(new["fen"]).legal_moves if m.uci() != best)
    out = client.post(f"/api/practice/followup/{new['follow_up']}/attempt", json={"move": wrong}).json()
    assert out["status"] == "failed" and out["queued"] and out["best_uci"] == best
    with db.connect(path) as connection:
        card = connection.execute("SELECT * FROM practice_cards WHERE kind = 'puzzle'").fetchone()
        assert card["fen"] == new["fen"] and card["lapses"] == 1
        # It was not something the player had been asked to remember.
        assert connection.execute(
            "SELECT source FROM practice_reviews WHERE card_id = ?", (card["id"],)
        ).fetchone()[0] == "feed"


def test_nothing_follows_a_first_answer_the_same_day_or_the_same_idea_again(tmp_path: Path) -> None:
    client, path = _client(tmp_path), tmp_path / "trainer.db"
    _fork(path)
    card = _card(client)["card_id"]
    assert _solve(client, card, "e4d2", "d2b3")["follow_up"] is None, "seen for the first time"
    assert _solve(client, card, "e4d2", "d2b3")["follow_up"] is None, "a minute ago"
    assert _remembered(client, path)["follow_up"]
    assert _remembered(client, path)["follow_up"] is None, "one a day for an idea"


def test_a_mistake_without_an_idea_is_followed_by_nothing(tmp_path: Path) -> None:
    client, path = _client(tmp_path), tmp_path / "trainer.db"
    seed_puzzle(path, fen=QUIET, best_move="f1b5", solution_moves="f1b5 a7a6 b5a4",
                user_actual_move="h2h3", tactic="other", game_id=None)
    card = _card(client)
    make_due(path, card["card_id"], days_ago=3)
    solved = _solve(client, card["card_id"], "f1b5")
    assert solved["status"] == "solved" and solved["idea"] is None and solved["follow_up"] is None


def test_an_allowed_tactic_is_followed_from_the_side_it_happens_to(tmp_path: Path) -> None:
    client, path = _client(tmp_path), tmp_path / "trainer.db"
    opened = "rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2"
    seed_puzzle(path, fen=opened, best_move="e2e4", solution_moves="e2e4", user_actual_move="g2g4",
                tactic="allowed", threat="d8h4", standing="", game_id=None)
    # The bank holds the very board that the card asks about first. It is not a new one.
    asked = "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq g3 0 2"
    with db.connect(path) as connection:
        connection.execute(
            "INSERT INTO positions (fen, side_to_move, source, classification, best_move, best_eval, "
            "solution_moves, themes, rating) VALUES (?, 'b', 'demo', 'tactical', 'd8h4', 0, 'd8h4', "
            "'mateIn1', 1400)", (asked,),
        )
        connection.commit()
    card = _card(client)
    make_due(path, card["card_id"], days_ago=3)
    solved = _solve(client, card["card_id"], "d8h4", "e2e4")
    new = solved["follow_up"]
    assert solved["idea"] == "mate in one" and new["against"] is True
    assert new["last_move_uci"] and followups.board_of(new["fen"]) != followups.board_of(asked)


def test_the_bank_is_used_first_but_a_theme_alone_is_not_enough(tmp_path: Path) -> None:
    client, path = _client(tmp_path), tmp_path / "trainer.db"
    _fork(path)
    knight = "r3k3/8/8/3N4/8/8/8/4K3 w - - 0 1"  # Nc7+ forks king and rook
    with db.connect(path) as connection:
        add = ("INSERT INTO positions (id, fen, side_to_move, source, classification, best_move, "
               "best_eval, solution_moves, themes, rating) VALUES (?, ?, 'w', 'lichess_puzzle', "
               "'tactical', ?, 0, ?, 'fork,short', 1400)")
        connection.execute(add, (1, QUIET, "f1b5", "f1b5 a7a6 b5a4"))
        connection.commit()
    assert _remembered(client, path)["follow_up"]
    with db.connect(path) as connection:
        assert connection.execute("SELECT source FROM idea_followups").fetchone()[0] == "bundled"
        connection.execute("DELETE FROM idea_followups")
        connection.execute(add, (2, knight, "d5c7", "d5c7 e8d7 c7a8"))
        connection.commit()
    assert _remembered(client, path)["follow_up"]["fen"] == knight
    with db.connect(path) as connection:
        assert connection.execute("SELECT source, ref FROM idea_followups").fetchone()[:] == ("bank", "2")
        connection.execute("UPDATE idea_followups SET created_at = '2020-01-01T00:00:00Z'")
        connection.commit()
    again = _remembered(client, path)["follow_up"]
    assert again["fen"] != knight, "never the same board twice"


def test_a_board_reached_by_another_order_counts_as_seen(tmp_path: Path) -> None:
    client, path = _client(tmp_path), tmp_path / "trainer.db"
    seed_puzzle(path, game_id=None)
    _card(client)
    with db.connect(path) as connection:
        fen = connection.execute("SELECT fen FROM mistake_puzzles").fetchone()[0]
        other = " ".join([*fen.split()[:3], "-", "9", "40"])
        assert followups.board_of(other) in followups.seen_boards(connection, 1)


def test_the_bundled_positions_are_what_they_say() -> None:
    sets = followups.bundled()
    assert set(sets) == set(ideas.IDEAS)
    boards = [followups.board_of(e["fen"]) for entries in sets.values() for e in entries]
    assert len(boards) == len(set(boards))
    for name, entries in sets.items():
        assert len(entries) >= 15, name
        for entry in entries:
            line = entry["line"].split()
            assert chess.Board(entry["fen"]).is_valid(), entry["id"]
            assert ideas.idea_of(entry["fen"], line, last_uci=entry["last"]) == name, entry["id"]
            assert len(line) % 2 == 1 and ideas.lesson_line(entry["fen"], line) == line, entry["id"]
