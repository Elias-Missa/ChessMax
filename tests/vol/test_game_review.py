from __future__ import annotations

from types import SimpleNamespace

import chess
import pytest

from chess_vol.analyze import PlyResult
from chess_vol.game_review import (
    attach_move_reviews,
    compute_key_moments,
    detect_opening,
    expected_points,
    move_accuracy,
    played_eval,
)
from core.volatility import TopLine, VolatilityResult


def test_expected_points_is_logistic_and_clamps_mates() -> None:
    assert expected_points(0) == pytest.approx(0.5)
    assert expected_points(10_000) > 0.999
    assert expected_points(-10_000) < 0.001
    assert expected_points(50_000) == expected_points(10_000)


def test_caps2_accuracy_penalizes_expected_point_loss() -> None:
    perfect = move_accuracy(0)
    small_loss = move_accuracy(0.05)
    blunder = move_accuracy(0.30)

    assert perfect == pytest.approx(99.9999)
    assert perfect > small_loss > blunder
    assert 0 <= blunder <= 100


# ── Opening detection + key moments (chess.com parity) ──────────────────────

_FEN_W = chess.STARTING_FEN
_FEN_B = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"


def _ply(ply, san, move_uci, fen_before, *, review=None):
    return SimpleNamespace(
        ply=ply, san=san, move_uci=move_uci, fen_before=fen_before, review=review
    )


def _review(loss, before, after, classification="mistake", coach="c"):
    return SimpleNamespace(
        expected_points_loss=loss,
        expected_points_before=before,
        expected_points_after=after,
        classification=classification,
        coach=coach,
    )


def test_detect_opening_prefers_pgn_headers() -> None:
    results = [_ply(1, "e4", "e2e4", _FEN_W)]
    headers = {"Opening": "Sicilian Defense", "ECO": "B20", "Variation": "Najdorf"}
    opening = detect_opening(results, headers)
    assert opening is not None
    assert opening["source"] == "headers"
    assert opening["eco"] == "B20"
    assert "Sicilian Defense" in opening["name"]
    assert "Najdorf" in opening["name"]


def test_detect_opening_falls_back_to_book_longest_prefix() -> None:
    ucis = "e2e4 e7e5 g1f3 b8c6 f1b5 a7a6".split()
    results = [_ply(i + 1, "", uci, _FEN_W) for i, uci in enumerate(ucis)]
    opening = detect_opening(results, None)
    assert opening is not None
    assert opening["source"] == "book"
    assert opening["eco"] == "C70"
    assert "Morphy" in opening["name"]
    assert "Ruy" in opening["name"]


def test_detect_opening_reaches_a_named_line_by_another_move_order() -> None:
    ucis = "g1f3 d7d5 d2d4 g8f6 c1f4".split()
    results = [_ply(i + 1, "", uci, _FEN_W) for i, uci in enumerate(ucis)]
    assert "London" in detect_opening(results, None)["name"]


def test_detect_opening_none_for_a_set_up_position() -> None:
    results = [_ply(1, "Kd2", "e1d2", "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1")]
    assert detect_opening(results, None) is None


def test_compute_key_moments_ranks_by_impact_and_limits() -> None:
    results = [
        _ply(1, "e4", "e2e4", _FEN_W, review=_review(0.02, 0.5, 0.48, "excellent")),
        _ply(2, "e5", "e7e5", _FEN_B, review=_review(0.25, 0.5, 0.25, "blunder")),
        _ply(3, "Nf3", "g1f3", _FEN_W, review=_review(0.12, 0.62, 0.40, "mistake")),
        _ply(4, "Nc6", "b8c6", _FEN_B, review=_review(0.11, 0.4, 0.29, "mistake")),
    ]
    moments = compute_key_moments(results, limit=2)

    assert len(moments) == 2
    # ply 3 shed 0.12 AND flipped the lead (+0.15 bonus = 0.27) > ply 2's 0.25.
    assert [m["ply"] for m in moments] == [3, 2]
    assert moments[0]["index"] == 2  # 0-based, for jumpToPly
    assert moments[0]["lead_change"] is True
    assert moments[0]["side"] == "white"
    assert moments[1]["side"] == "black"
    assert moments[1]["swing_pct"] == 25.0


def test_compute_key_moments_empty_when_calm() -> None:
    results = [
        _ply(1, "e4", "e2e4", _FEN_W, review=_review(0.01, 0.5, 0.49, "excellent")),
        _ply(2, "e5", "e7e5", _FEN_B, review=_review(0.0, 0.5, 0.5, "best")),
    ]
    assert compute_key_moments(results) == []


def test_compute_key_moments_skips_unreviewed_plies() -> None:
    assert compute_key_moments([_ply(1, "e4", "e2e4", _FEN_W, review=None)]) == []


# ── Grading: one search per loss ────────────────────────────────────────────


def _graded(fen, uci, eval_cp, lines, *, ply=1):
    top = [TopLine(u, u, [u], cp) for u, cp in lines]
    board = chess.Board(fen)
    board.push_uci(uci)
    return PlyResult(
        ply=ply, san=uci, fen_before=fen, fen_after=board.fen(), eval_cp=eval_cp, move_uci=uci,
        volatility=VolatilityResult(
            score=10.0, raw_cp=10.0, local_raw_cp=10.0, best_eval_cp=eval_cp, top_lines=top
        ),
    )


# White is to move out of book, with nothing forcing.
_QUIET = "r1bq1rk1/pp2bppp/2n1pn2/3p4/3P4/2NBPN2/PP3PPP/R1BQ1RK1 w - - 0 9"
_QUIET_AFTER_A3 = "r1bq1rk1/pp2bppp/2n1pn2/3p4/3P4/P1NBPN2/1P3PPP/R1BQ1RK1 b - - 0 9"


def test_the_engines_first_choice_is_best_however_the_next_search_reads() -> None:
    first = _graded(_QUIET, "a2a3", 40, [("a2a3", 40), ("h2h3", 30)])
    second = _graded(_QUIET_AFTER_A3, "a7a6", 60, [("a7a6", 60), ("h7h6", 50)], ply=2)
    attach_move_reviews([first, second], "*")
    assert first.review.classification == "best"
    assert first.review.expected_points_loss == 0.0


def test_a_listed_move_is_valued_by_the_same_search_as_the_best_move() -> None:
    first = _graded(_QUIET, "h2h3", 40, [("a2a3", 40), ("h2h3", 30)])
    second = _graded(_QUIET_AFTER_A3, "a7a6", 200, [("a7a6", 200)], ply=2)
    assert played_eval(first, second) == 30


def test_an_unlisted_move_is_never_worth_more_than_the_worst_listed_one() -> None:
    first = _graded(_QUIET, "g2g4", 40, [("a2a3", 40), ("h2h3", -60)])
    second = _graded(_QUIET_AFTER_A3, "a7a6", -35, [("a7a6", -35)], ply=2)
    assert played_eval(first, second) == -60


def test_a_last_move_blunder_is_graded_by_the_position_after_it() -> None:
    last = _graded(_QUIET, "d3h7", 40, [("a2a3", 40), ("h2h3", 30)])
    attach_move_reviews([last], "*", final_eval_cp=500)
    assert last.review.classification == "blunder"
    unknown = _graded(_QUIET, "d3h7", 40, [("a2a3", 40), ("h2h3", 30)])
    attach_move_reviews([unknown], "*")
    assert unknown.review is None


def test_checkmate_on_the_board_costs_nothing() -> None:
    fen = "6k1/5ppp/8/8/8/8/8/R3K3 w - - 0 1"
    mate = _graded(fen, "a1a8", 1900, [("e1e2", 1900), ("e1d2", 1850)])
    attach_move_reviews([mate], "*")
    assert mate.review.expected_points_loss == pytest.approx(0.0, abs=1e-6)


def test_a_named_opening_blunder_is_still_a_blunder() -> None:
    fen = "rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2"
    assert _graded(fen, "g2g4", 0, [("e2e4", 0)]).fen_after  # legal
    move = _graded(fen, "g2g4", -50, [("e2e4", -50), ("d2d4", -90)])
    attach_move_reviews([move], "*", final_eval_cp=1950)
    assert move.review.classification == "blunder"
