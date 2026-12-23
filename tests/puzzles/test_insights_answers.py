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
        game("a", 0.0, [move(1, 40.0, phase="opening", tags=("fork",)), move(3, 30.0, clock=5.0)]),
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
