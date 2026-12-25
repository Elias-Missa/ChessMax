"""How much of what comes up a repertoire answers (core/book_coverage.py)."""

from __future__ import annotations

from core.book_coverage import Spot, best_line, measure, path_to, under


def book(*spots: tuple[str, bool, str]) -> dict[str, Spot]:
    """``("A", True, "x>B y>C")``: at A it is my move, and x leads to B."""

    return {
        key: Spot(key, key, mine, tuple(tuple(m.split(">")) for m in moves.split()))
        for key, mine, moves in spots
    }


SIMPLE = book(
    ("start", True, "e4>afterE4"),
    ("afterE4", False, "c5>sicilian e5>open"),
    ("sicilian", True, "Nf3>afterNf3"),
    ("afterNf3", False, ""),
    ("open", True, ""),
)
SHARES = {
    "afterE4": {"c5": 0.4, "e5": 0.35, "e6": 0.2, "a6": 0.05},
    "afterNf3": {"d6": 0.5, "Nc6": 0.5},
}


def test_gaps_are_ranked_by_how_often_they_come_up() -> None:
    found = measure(SIMPLE, "start", SHARES.get, goal=10)
    assert [(g.key, g.uci, round(g.chance, 3)) for g in found.gaps] == [
        ("open", None, 0.35), ("afterE4", "e6", 0.2), ("afterNf3", "Nc6", 0.2), ("afterNf3", "d6", 0.2),
    ]
    # a6 comes up once in 20 games, rarer than the goal of once in 10.
    assert 0 < found.complete < 1


def test_every_answer_makes_it_more_complete_until_it_is_finished() -> None:
    first = book(("start", True, "e4>afterE4"), ("afterE4", False, ""))
    values = [measure(b, "start", SHARES.get, goal=10).complete for b in ({}, first, SIMPLE)]
    assert values == sorted(values) and values[0] == 0.0 and len(set(values)) == 3
    assert measure(SIMPLE, "start", {"afterE4": {}, "afterNf3": {}}.get, goal=10).complete == 1.0


def test_a_stricter_goal_never_makes_a_repertoire_more_complete() -> None:
    values = [measure(SIMPLE, "start", SHARES.get, goal=g).complete for g in (2, 5, 10, 100)]
    assert values == sorted(values, reverse=True)
    assert values[0] == 1.0, "nothing comes up every second game except what is covered"


def test_transpositions_add_up() -> None:
    two_ways = book(
        ("start", False, "a>one b>two"), ("one", True, "x>same"), ("two", True, "y>same"),
        ("same", False, ""),
    )
    found = measure(two_ways, "start", {"start": {"a": 0.5, "b": 0.5}, "same": {"r": 1.0}}.get,
                    goal=2, root_mine=False)
    assert found.reach["same"] == 1.0
    assert [(g.key, g.uci, g.chance) for g in found.gaps] == [("same", "r", 1.0)]


def test_unknown_replies_are_not_counted_as_covered_or_missing() -> None:
    found = measure(SIMPLE, "start", lambda key: None, goal=10)
    assert found.complete is None
    assert found.ask[0] == "afterE4"


def test_an_empty_repertoire() -> None:
    white = measure({}, "start", SHARES.get, goal=10)
    assert white.complete == 0.0 and white.gaps[0].uci is None
    black = measure({}, "start", {"start": {"e4": 0.6, "d4": 0.3, "h4": 0.01}}.get, goal=20, root_mine=False)
    assert [g.uci for g in black.gaps] == ["e4", "d4"]


def test_a_repetition_ends() -> None:
    loop = book(("a", True, "x>b"), ("b", False, "y>a"))
    assert measure(loop, "a", {"b": {"y": 1.0}}.get, goal=10).complete is not None
    assert best_line(loop, "a", {"a": 1.0, "b": 1.0})


def test_the_best_line_passes_the_most_and_stops_there() -> None:
    assert best_line(SIMPLE, "start", {"sicilian": 1.0}) == [
        ("start", "e4"), ("afterE4", "c5"), ("sicilian", "Nf3"),
    ]
    assert best_line(SIMPLE, "start", {"start": 1.0}) == [("start", "e4")]
    assert best_line(SIMPLE, "start", {}) == []


def test_ways_through_the_graph() -> None:
    assert path_to(SIMPLE, ["start"], "sicilian") == ["e4", "c5"]
    assert path_to(SIMPLE, ["start"], "elsewhere") is None
    assert under(SIMPLE, "sicilian") == {"sicilian", "afterNf3"}
