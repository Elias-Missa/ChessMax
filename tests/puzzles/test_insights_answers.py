"""The questions on the Insights page, answered from a report."""

from __future__ import annotations

import json

import pytest

from server.findings import Game, Move
from server.insights_answers import answer_strings, build_answers
from server.insights_games import free_points, recurring
from server.insights_narrative import BANNED_JARGON

ELO = {
    "points": 101, "basis": "blunders", "games": 40, "recoverable_score": 5.0,
    "actual_score_pct": 0.45, "potential_score_pct": 0.6,
}
FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"


def finding(finding_id: str, *, kind: str = "leak", level: str = "clear", **fields) -> dict:
    return {
        "id": finding_id, "kind": kind, "level": level, "title": "Title", "detail": "Detail.",
        "impact_win_pct_per_game": 6.0, "cost_at_least": 2.0, "cost_at_most": 9.0, "value": 0.3,
        "baseline": 0.5, "unit": "score", "better": "higher", "n": 12, "n_unit": "games",
        "games": 40, "more_games": None, "practice": "x", "section": "quality", "evidence": {},
        **fields,
    }


def report(*findings: dict, games: int = 40, **view) -> dict:
    return {
        "games": games,
        "game_explorer": [
            {"user_color": "white" if i % 2 else "black", "points": float(i % 2),
             "game_id": f"g{i}", "endgame_type": "rook" if i < 10 else None}
            for i in range(games)
        ],
        "pro": {"findings": list(findings), "headline": {"elo_left_on_board": ELO}},
        "games_view": {"first_slips": {"losses": games // 2, "found": 0}, **view},
    }


def ask(metrics: dict, answer_id: str) -> dict:
    return next(q for q in build_answers(metrics)["questions"] if q["id"] == answer_id)


def test_every_question_is_answered_even_without_a_single_finding() -> None:
    answers = build_answers(report())
    assert len(answers["questions"]) == 12
    assert not {q["tone"] for q in answers["questions"]} & {"bad", "good"}
    assert all(q["verdict"] and q["text"] for q in answers["questions"])
    assert build_answers({"games": 0})["questions"] == []


@pytest.mark.parametrize("changes,tone,verdict", [
    ({}, "bad", "Yes, rook endings"),
    ({"level": "maybe", "more_games": 25}, "warn", "Maybe rook endings"),
    ({"level": "early"}, "open", "Not settled yet"),
    ({"level": "early", "cost_at_most": 1.0}, "good", "No"),
    ({"kind": "strength"}, "good", "No"),
])
def test_an_answer_is_only_as_sure_as_its_finding(changes: dict, tone: str, verdict: str) -> None:
    out = ask(report(finding("ending:rook", **changes)), "endgames")
    assert (out["tone"], out["verdict"]) == (tone, verdict)
    # Rating points are named only for something that may be a leak.
    assert (out["worth"] is not None) == (tone in ("bad", "warn"))
    if changes.get("more_games"):
        assert "25 more games" in out["text"]


def test_scoring_well_with_black_means_white_is_the_problem() -> None:
    assert ask(report(finding("color:black")), "color")["verdict"] == "Black"
    out = ask(report(finding("color:black", kind="strength")), "color")
    assert out["verdict"] == "White" and out["worth"] > 0
    assert out["drill"]["route"] == "/openings/build?color=white"


def test_the_costly_certain_answers_come_first() -> None:
    answers = build_answers(report(
        finding("tilt", impact_win_pct_per_game=3.0), finding("quiet", impact_win_pct_per_game=8.0),
        finding("clock", level="maybe", impact_win_pct_per_game=20.0),
    ))["questions"]
    assert [q["id"] for q in answers[:4]] == ["why", "sharp", "tilt", "time"]
    assert answers[1]["verdict"] == "Quiet ones"
    assert answers[1]["drill"]["route"] == "/training/eval-hold"


def test_an_answer_is_never_worth_more_than_everything_left_on_the_board() -> None:
    out = ask(report(finding("tilt", impact_win_pct_per_game=45.0)), "tilt")
    assert out["worth"] == ELO["points"]


# ── The facts under them ─────────────────────────────────────────────────────


def move(ply: int, loss: float = 0.0, **fields) -> Move:
    return Move(**{**dict(
        ply=ply, mine=ply % 2 == 1, white=ply % 2 == 1, san="Nf3", uci="g1f3", loss=loss,
        win_prob=0.5, phase="middlegame", volatility=50.0, clock=60.0, spent=4.0, book=False,
        tags=(), best_uci="e2e4", best_san="e4", fen=None,
    ), **fields})


def game(game_id: str, points: float, moves: list[Move], color: str = "white") -> Game:
    return Game(
        fact={"game_id": game_id, "points": points, "user_color": color, "opponent": "x",
              "opening_name": "Ruy Lopez"},
        moves=moves, low_clock=18.0,
    )


def test_every_cut_of_the_free_points_adds_up() -> None:
    games = [
        game("a", 0.0, [move(1, 40.0, phase="opening", tactic="missed"), move(3, 30.0, clock=5.0)]),
        game("b", 0.5, [move(1, 90.0, phase="endgame", win_prob=0.9)], color="black"),
        game("won", 1.0, [move(1, 60.0)]),
    ]
    out = free_points(games, ELO)
    cuts = {c["id"]: {p["id"]: p for p in c["parts"]} for c in out["cuts"]}
    assert set(cuts) == {"phase", "moment", "standing", "color"}
    for parts in cuts.values():
        assert sum(p["points"] for p in parts.values()) == ELO["points"]
        assert sum(p["moves"] for p in parts.values()) == 3  # the won game cost nothing
    # Game "a" lost 0.7 of a point, 0.4 of it in the opening; "b" half a point.
    assert cuts["phase"]["opening"]["share"] == pytest.approx(0.4 / 1.2, abs=1e-3)
    assert set(cuts["moment"]) == {"tactic", "clock", "between"}
    assert cuts["standing"]["winning"]["games"] == 1


def test_a_position_lost_again_and_again_is_named_once_at_its_deepest() -> None:
    def at(n: int) -> str:
        return FEN.replace("PPPPPPPP", f"{n}{'P' * (8 - n)}")

    def met(game_id: str, points: float, last: int) -> Game:
        return game(game_id, points, [move(p, fen=at(p - 5)) for p in range(6, last + 1)])

    games = [met("a", 0.0, 9), met("b", 0.0, 9), met("c", 0.0, 9), met("d", 1.0, 7)]
    rows = recurring(games)
    assert [(r["ply"], r["n"], r["losses"]) for r in rows] == [(9, 3, 3), (7, 4, 3)]
    assert len(rows[0]["line"]) == 3 and rows[0]["moves"]


def test_a_real_report_has_no_jargon_and_can_be_stored(tmp_path) -> None:
    from server.insights_metrics import compute_tier1_metrics
    from tests.puzzles.test_study_plan import _connection, _seed

    connection = _connection(tmp_path)
    metrics = compute_tier1_metrics(connection, review_ids=_seed(connection))
    answers = json.loads(json.dumps(metrics["answers"]))
    texts = answer_strings(answers)
    assert len(texts) > 40
    for text in texts:
        assert not [t for t in BANNED_JARGON if t.lower() in text.lower()], text


def test_a_tactic_is_read_from_the_engine_lines_and_not_from_its_name() -> None:
    from server.findings import read_moves

    def row(ply: int, mine: bool, fen: str, pv: list[str], loss: float) -> dict:
        return {
            "ply": ply, "is_user_move": mine, "san": pv[0], "delta_w": loss, "win_prob": 0.5,
            "phase": "middlegame", "volatility": 50, "clock_remaining": 60, "time_spent": 3,
            "is_book": 0, "tactic_tags": None, "findability": None,
            "detail": json.dumps({"fen_before": fen, "top_lines": [{"uci": "a1a2", "san": pv[0], "pv_san": pv}]}),
        }

    hanging = "3qk3/8/8/8/8/8/3R4/4K3 {} - - 0 1"
    quiet = "4k3/8/8/8/8/8/4P3/4K3 {} - - 0 1"
    moves = read_moves([
        row(1, True, hanging.format("w"), ["Rxd8+", "Kxd8"], 40.0),
        row(2, False, quiet.format("b"), ["Kd7"], 40.0),
        row(3, True, quiet.format("w"), ["Kd2"], 40.0),
        row(4, False, hanging.format("b"), ["Qxd2+", "Kxd2"], 1.0),
        row(5, True, quiet.format("w"), ["Kd2"], 40.0),
        row(6, False, "3qk3/8/8/8/8/8/3R4/4K3 b - - 0 1", ["Qxd2+", "Kxd2"], 0.0),
    ], "white")
    # Taking a rook with the queen and losing the queen is not a win of material.
    assert [m.tactic for m in moves] == ["missed", None, None, None, None, None]
    moves = read_moves([
        row(1, True, quiet.format("w"), ["Kd2"], 40.0),
        row(2, False, "3rk3/8/8/8/8/8/3Q4/4K3 b - - 0 1", ["Rxd2", "Kxd2"], 0.0),
    ], "white")
    assert moves[0].tactic == "allowed"


@pytest.mark.parametrize("header,expected", [
    ("rival won on time", True), ("Time forfeit", True), ("rival won by checkmate", False),
    ("rival won by resignation", False),
])
def test_a_loss_on_time_is_read_from_the_game(header: str, expected: bool) -> None:
    from server.game_shape import lost_on_time

    assert lost_on_time(f'[Event "x"]\n[Termination "{header}"]\n\n1. e4 0-1') is expected
    assert lost_on_time(None) is False


def test_the_clock_answer_compares_both_clocks_and_says_who_was_losing() -> None:
    from server.insights_games import clock_race
    from server.study_plan import _clock_drills

    games = []
    for i in range(10):
        g = game(f"g{i}", 0.0, [
            move(19, clock=500.0), move(20, clock=510.0), move(39, clock=300.0), move(40, clock=440.0),
            move(41, clock=5.0),
        ])
        g.fact.update(lost_on_time=i < 4, end_win_prob=0.1 if i < 3 else 0.8)
        games.append(g)
    race = clock_race(games)
    assert race["at"] == [
        {"move": 10, "games": 10, "you": 500.0, "they": 510.0},
        {"move": 20, "games": 10, "you": 300.0, "they": 440.0},
    ]
    assert (race["low"], race["lost_on_time"], race["already_losing"]) == ({"games": 10, "score": 0.0}, 4, 3)
    text = ask(report(finding("clock"), clock_race=race), "time")["text"]
    assert "At move 20 you usually have 5:00 left and your opponent 7:20." in text
    assert "You lost 4 games on time; in 3 of them you were already losing." in text
    assert _clock_drills([], {"games_view": {"clock_race": race}})[0]["label"] == (
        "Look at your clock at move 20: have 7:20 left"
    )


def test_level_with_the_opponents_is_not_a_reason_to_stop_solving() -> None:
    both = {"you": {"mistakes": 100, "missed": 12, "allowed": 30},
            "they": {"mistakes": 90, "missed": 10, "allowed": 25}}
    out = ask(report(finding("tactics", level="early", cost_at_most=1.0), tactics=both), "tactics")
    assert out["verdict"] == "No more than your opponents"
    assert "42% of your 100 mistakes were tactics, against 39% of theirs" in out["text"]
    assert out["drill"]["route"] == "/puzzles"
