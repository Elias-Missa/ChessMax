"""A player with no habits must not be told they have some.

The games here are drawn from one distribution for both sides: same errors, same
clock, same chances in every opening, phase and hour. Whatever the report calls
"clear" about such a player is wrong by construction.
"""

from __future__ import annotations

import random
from dataclasses import replace

import pytest

from server.evidence import CLEAR, MAYBE, compare_groups, two_sided_p
from server.findings import Game, Move, build_findings

OPENINGS = ["Sicilian Defense", "Caro-Kann Defense", "Italian Game", "London System", "Ruy Lopez"]
TAGS = ["fork", "pin", "hanging_piece"]


def make_game(rng: random.Random, index: int, habit=None) -> Game:
    """One game between equal players. ``habit(move_fields) -> factor`` scales
    the player's own losses, to plant something real."""

    user_white = rng.random() < 0.5
    moves, clocks = [], {True: 180.0, False: 180.0}
    win_white = 0.5
    end = rng.randint(50, 110)
    for ply in range(1, end + 1):
        white = ply % 2 == 1
        mine = white == user_white
        phase = "opening" if ply <= 20 else "endgame" if ply > 65 else "middlegame"
        volatility = rng.uniform(5, 95)
        # Mostly small slips, now and then a big one: the shape real losses have.
        loss = 0.0 if rng.random() < 0.5 else min(90.0, rng.paretovariate(1.3) * 1.5)
        if mine and habit:
            loss = min(95.0, loss * habit(phase=phase, volatility=volatility))
        spent = rng.expovariate(1 / 4.0)
        clocks[white] = max(0.5, clocks[white] - spent)
        before = win_white if white else 1 - win_white
        after = max(0.01, before - loss / 100)
        win_white = after if white else 1 - after
        piece = rng.choice(["", "N", "B", "R", "Q", "K"])
        moves.append(Move(
            ply=ply, mine=mine, white=white, san=f"{piece}{rng.choice(['', 'x'])}e4",
            uci=f"e{rng.randint(1, 8)}e{rng.randint(1, 8)}", loss=loss, win_prob=before,
            phase=phase, volatility=volatility, clock=clocks[white], spent=spent, book=ply <= 6,
            tags=(rng.choice(TAGS),) if loss >= 10 else (), best_uci="e2e4", best_san="e4",
            fen=None,
        ))
    chance = win_white if user_white else 1 - win_white
    points = 1.0 if rng.random() < chance else 0.0
    hour = rng.randrange(24)
    return Game(
        fact={
            "user_color": "white" if user_white else "black",
            "opening_name": rng.choice(OPENINGS), "points": points, "expected_points": 0.5,
            "after_loss": rng.random() < 0.4, "session_index": rng.randint(1, 5), "hour": hour,
            "daypart": ("night", "morning", "afternoon", "evening")[hour // 6],
            "centre": rng.choice(["open", "closed", "semi_open"]),
            "endgame_type": rng.choice(["rook", "minor", "pawn"]) if end > 65 else None,
        },
        moves=moves,
        low_clock=18.0,
    )


def test_a_player_with_no_habits_gets_no_clear_habits() -> None:
    reports = 40
    clear = maybe = checks = 0
    for seed in range(reports):
        rng = random.Random(seed)
        findings = build_findings([make_game(rng, i) for i in range(40)])
        checks += len(findings)
        clear += any(f["level"] == CLEAR for f in findings)
        maybe += any(f["level"] == MAYBE for f in findings)
    assert checks / reports > 25  # the report really does look at a lot of things
    assert clear <= reports * 0.10
    assert maybe <= reports * 0.40


@pytest.mark.parametrize("seed", range(3))
def test_a_planted_weakness_is_found_and_named(seed: int) -> None:
    rng = random.Random(100 + seed)
    games = [
        make_game(rng, i, lambda phase, volatility: 3.0 if phase == "endgame" else 1.0)
        for i in range(120)
    ]
    findings = build_findings(games)
    endgame = next(f for f in findings if f["id"] == "phase:endgame")
    assert endgame["kind"] == "leak"
    assert endgame["level"] == CLEAR
    assert endgame["value"] > endgame["baseline"]


def test_being_paired_with_stronger_players_is_not_a_habit() -> None:
    """Everything twice as costly means a rating gap, not a weak phase."""

    clear = 0
    for seed in range(12):
        rng = random.Random(500 + seed)
        findings = build_findings(
            [make_game(rng, i, lambda phase, volatility: 1.8) for i in range(60)]
        )
        clear += any(
            f["level"] == CLEAR for f in findings if f["id"].startswith(("phase", "piece", "window"))
        )
    assert clear <= 2


def _changed(change) -> dict[str, dict]:
    """The findings, by id, when every move gets the fields of ``change(move)``."""

    rng = random.Random(7)
    games = []
    for index in range(40):
        game = make_game(rng, index)
        games.append(replace(game, moves=[replace(m, **change(m)) for m in game.moves]))
    return {f["id"]: f for f in build_findings(games)}


def test_never_being_short_of_time_is_not_called_a_skill() -> None:
    def change(move: Move) -> dict:
        late = not move.mine and move.ply > 40
        return {"clock": 5.0 if late else 100.0, "loss": 12.0 if late else move.loss}

    found = _changed(change)["clock"]
    assert (found["kind"], found["level"]) == ("strength", CLEAR)
    assert found["title"] == "Time trouble costs you less than expected"


@pytest.mark.parametrize(("seconds", "praised"), [(6.0, False), (12.0, True)])
def test_opponents_who_hurry_sharp_moves_make_nobody_careful(seconds: float, praised: bool) -> None:
    def change(move: Move) -> dict:
        sharp = move.volatility >= 60
        return {"spent": (seconds if move.mine else 3.0) if sharp else 6.0}

    found = _changed(change).get("time_allocation")
    assert (found is not None) == praised
    if found:
        assert found["title"] == "You slow down for sharp moves, more than your opponents"


def test_five_straight_losses_are_not_certainty() -> None:
    estimate = compare_groups([-0.5] * 5, [0.5, -0.5] * 15)
    assert estimate is not None
    assert 0.01 < estimate.p < 0.2


def test_student_t_matches_the_tables() -> None:
    assert two_sided_p(2.228, 10) == pytest.approx(0.05, abs=5e-4)
    assert two_sided_p(3.169, 10) == pytest.approx(0.01, abs=2e-4)
