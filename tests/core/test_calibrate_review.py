"""The measuring script, on numbers whose answer is known. No engine."""

from __future__ import annotations

import json
import sqlite3
from argparse import Namespace
from types import SimpleNamespace

import chess
import chess.engine
import pytest

from chess_vol import calibrate_review as cal
from chess_vol.config import K_SHALLOW
from core.coach import Seen, reasons


def test_agreement_counts_what_the_quick_pass_found_and_what_it_got_right() -> None:
    out = cal.agreement([12.0, 11.0, 0.0, None], [15.0, 2.0, 20.0, 30.0], 10.0)
    assert (out["moves"], out["quick"], out["full"], out["both"]) == (3, 2, 2, 1)
    assert out["found"] == out["right"] == 0.5
    assert cal.agreement([1.0], [1.0], 10.0)["found"] is None


def test_deep_scale_makes_the_median_scores_equal() -> None:
    assert cal.deep_scale([(10, 30), (20, 60), (40, 120)]) == pytest.approx(3 * K_SHALLOW)


def test_win_volatility_is_low_when_the_game_is_decided() -> None:
    assert cal.win_volatility([30]) is None
    assert cal.win_volatility([50, 50, 50]) == pytest.approx(0)
    assert cal.win_volatility([900, 600, 600]) < cal.win_volatility([150, -150, -150])


def test_tags_are_checked_against_puzzle_themes() -> None:
    fork = ("4k3/8/8/8/2n5/8/8/K3Q3 b - - 0 1", ["c4d2"], {"fork"})
    counts = cal.tag_precision([fork, (*fork[:2], {"mateIn1"})])
    assert all(right <= given for given, right in counts.values())


def _deep(start: str, sans: str, score: chess.engine.Score = chess.engine.Cp(0)) -> SimpleNamespace:
    """An engine that knows one line, from where it starts."""

    def analyse(board: chess.Board, **_) -> list[dict]:
        if board.fen() != start:
            return []
        scratch, pv = board.copy(), []
        for san in sans.split():
            pv.append(scratch.push_san(san))
        return [{"pv": pv, "score": chess.engine.PovScore(score, board.turn)}]

    return SimpleNamespace(analyse=analyse)


def test_a_reason_holds_while_a_deeper_search_leaves_it_within_a_pawn() -> None:
    fen, line = "r3k3/8/8/1N6/8/7P/8/4K3 w - - 0 1", ("Nc7+", "Kd7", "Nxa8", "Kc8")
    ply = SimpleNamespace(fen_before=fen, fen_after="r3k3/8/8/8/3N4/7P/8/4K3 b - - 1 1", move_uci="b5d4")
    rook, = reasons(fen, "b5d4", Seen(best=line, again=(line, ()), best_cp=110), 40.0)
    forked = "r3k3/2N5/8/8/8/7P/8/4K3 b - - 1 1"
    assert cal.holds(_deep(forked, "Kd7 Nxa8 Kd6 Nb6 Kc5 Nd7+"), ply, None, rook)
    # Deeper, the knight does not come out again: a rook for a knight, not a rook.
    assert not cal.holds(_deep(forked, "Kd7 Nxa8 Kc6 Kd2 Kb7 Kd3 Kxa8 Kd4"), ply, None, rook)

    mate, = reasons(fen, "b5d4", Seen(best=line, best_mate=3), 40.0)
    assert cal.holds(_deep(forked, "Kd7", chess.engine.Mate(-2)), ply, None, mate)
    assert not cal.holds(_deep(forked, "Kd7"), ply, None, mate)


def _database(tmp_path, rows: list[tuple]) -> str:
    path = str(tmp_path / "t.db")
    with sqlite3.connect(path) as connection:
        connection.execute(
            "CREATE TABLE review_moves (review_id, ply, is_user_move, is_book, "
            "findability_personal, delta_w, detail)"
        )
        connection.execute(
            "CREATE TABLE dev_labels (review_id, ply, volatility, volatility_label)"
        )
        connection.executemany("INSERT INTO review_moves VALUES ('r',?,1,0,?,?,?)", rows)
        connection.executemany(
            "INSERT INTO dev_labels VALUES ('r',?,?,?)",
            [(r[0], 10 + r[0] % 50, "higher") for r in rows],
        )
    return path


def test_the_database_modes_report_and_ask_for_more_when_there_is_too_little(tmp_path, capsys) -> None:
    lines = [json.dumps({"top_lines": [{"eval_cp": 200}, {"eval_cp": 200 - 2 * i}]}) for i in range(300)]
    # Moves scored 80% that were found four times in five.
    many = _database(tmp_path, [(i, 0.8, 0.0 if i % 5 else 30.0, lines[i]) for i in range(300)])
    cal.run_own(Namespace(db=many))
    cal.run_labels(Namespace(db=many))
    said = capsys.readouterr().out
    assert "scored 80%: found 80% of 300" in said
    assert "300 labels" in said

    (tmp_path / "few").mkdir()
    few = _database(tmp_path / "few", [(1, 0.8, 0.0, lines[1])])
    cal.run_own(Namespace(db=few))
    cal.run_labels(Namespace(db=few))
    assert capsys.readouterr().out.count("needed") == 2
