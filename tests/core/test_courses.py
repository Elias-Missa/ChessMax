"""Every lesson: its texts fit its boards, and its questions know their answers."""

from __future__ import annotations

from collections import Counter

import chess
import pytest

from core import courses, openings, patterns, structures
from core.grading import GOOD_MAX

KEYS = list(courses.catalog())
MADE = [key for key in KEYS if courses.catalog()[key]["kind"] != "ending"]


def test_there_is_a_lesson_for_every_structure_side_attack_and_theme() -> None:
    kinds = Counter(one["kind"] for one in courses.catalog().values())
    assert kinds["structure"] == 2 * len(structures.structures())
    assert kinds["attack"] == len(patterns.ATTACKS) and kinds["theme"] == len(patterns.THEMES)
    assert kinds["ending"] == 10 and kinds["opening"] >= 40


@pytest.mark.parametrize("key", MADE)
def test_the_reading_can_be_played(key: str) -> None:
    steps = courses.steps(key)
    assert len(steps) >= 2
    for step in steps:
        assert step["text"] and "{" not in step["text"] and "{" not in (step["after"] or "")
        board = chess.Board(step["fen"])
        assert board.is_valid()
        if step["ask"]:
            assert step["best"] in step["keeps"]
        for uci in step["moves"]:
            board.push(board.parse_uci(uci))
    assert "{" not in courses.catalog()[key]["rule"]


@pytest.mark.parametrize("key", MADE)
def test_every_question_has_an_answer(key: str) -> None:
    questions = courses.questions(key)
    # Two tests, and some left for the drill.
    assert len(questions) >= 10
    for q in questions:
        board = chess.Board(q["fen"])
        if "line" in q:
            assert len(q["line"]) % 2 == 1 and q["best"] == q["line"][0]
            for uci in q["line"]:
                board.push(board.parse_uci(uci))
            continue
        legal = {m.uci() for m in board.legal_moves}
        assert q["best"] in q["keeps"] and set(q["keeps"]) | set(q["wrong"]) == legal
        assert all(cost["loss"] >= GOOD_MAX for cost in q["wrong"].values())


def test_no_two_lessons_share_a_puzzle_and_a_board_finds_its_question() -> None:
    ids = Counter(q["id"] for key in KEYS for q in courses.questions(key) if "id" in q)
    assert ids and max(ids.values()) == 1
    q = courses.questions("theme-fork")[0]
    assert (courses.question_at(q["fen"]) or {})["lesson"] == "theme-fork"
    assert courses.moves_known(q["fen"]) is None


def test_attack_boards_show_their_attack() -> None:
    for key in courses.of_kind("attack"):
        shown = patterns.ATTACKS[key.removeprefix("attack-")]
        for q in courses.questions(key):
            board = chess.Board(q["fen"])
            # Tags only matter for the parts of the game and the smothered mate.
            attack = patterns.seen_by_attacker(
                q["fen"], q["line"], ("opening", "middlegame", "smotheredMate", "crushing"),
            )
            assert shown(attack), (key, board.fen())


def test_an_opening_is_looked_at_from_the_player_who_plays_it() -> None:
    for key in courses.of_kind("opening"):
        lesson = courses.catalog()[key]
        assert all((chess.Board(q["fen"]).turn == chess.WHITE) == (lesson["color"] == "white")
                   for q in courses.questions(key))
    assert courses.leads_to("Sicilian Defense: Najdorf Variation, English Attack")
    assert courses.leads_to("No Such Opening") == []


def test_games_can_be_guessed_and_played_on() -> None:
    for key in courses.of_kind("structure"):
        lesson = courses.catalog()[key]
        if "game" in lesson["parts"]:
            game = courses.game(key)
            board = chess.Board(game["fen"])
            asks = {one["at"]: one["keeps"] for one in game["asks"]}
            for at, uci in enumerate(game["moves"]):
                if at in asks:
                    assert uci in asks[at] and board.turn == (game["color"] == "white")
                board.push(board.parse_uci(uci))
        if "play" in lesson["parts"]:
            drill = courses.drill(key)
            assert chess.Board(drill["fen"]).turn == (lesson["color"] == "white")


def test_openings_are_written_as_on_the_puzzles() -> None:
    assert openings.tag("King's Indian Defense: Sämisch Variation") == "Kings_Indian_Defense_Samisch_Variation"
    assert openings.variation("Sicilian Defense: Najdorf Variation, English Attack") == "Sicilian Defense: Najdorf Variation"
    assert openings.family("Caro-Kann Defense") == "Caro-Kann Defense"


def _shows(name: str, fen: str, *line: str) -> bool:
    return patterns.STEPS[name](patterns.seen_by_attacker(fen, line)) if name in patterns.STEPS \
        else patterns.ATTACKS[name](patterns.seen_by_attacker(fen, line))


def test_a_pattern_is_seen_for_both_colours() -> None:
    white = "rnbq1rk1/pppnbppp/4p3/3pP3/3P4/2NB1N2/PPP2PPP/R1BQK2R w KQ - 0 1"
    black = chess.Board(white).mirror().fen()
    assert _shows("greek_gift.knight", white, "d3h7", "g8h7", "f3g5", "h7g8", "d1h5")
    assert _shows("greek_gift.knight", black, "d6h2", "g1h2", "f6g4", "h2g1", "d8h4")
    assert not _shows("greek_gift", white, "d3b5", "c7c6", "b5d3")
