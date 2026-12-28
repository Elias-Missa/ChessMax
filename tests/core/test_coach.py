from __future__ import annotations

import chess
import pytest

from core.coach import Seen, does, explain, proof, reasons


def why(fen, move, *, best=("Nf3",), reply=(), again=None, loss=40.0, **more):
    return reasons(fen, move, Seen(best=best, reply=reply, again=again, best_cp=110, **more), loss)


def say(fen, move, label="blunder", *, best=("Nf3",), reply=(), again=None, tags=(), after=0.2, **more):
    seen = Seen(best=best, reply=reply, again=again, best_cp=110, **more)
    found = reasons(fen, move, seen, 100 * (0.6 - after))
    return explain(fen, move, label, seen, found, before=0.6, after=after, tags=tags)


FOOLS = "rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2"
FORK = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1"
FORKED = ("Nc7+", "Kd7", "Nxa8", "Kc8")
#: Both rooks hang: a1 to the bishop, and after it moves the pawn on b4.
LOOSE = "1r4k1/8/5b2/8/1P6/8/8/R5K1 w - - 0 1"


def test_a_move_that_allows_mate_says_so_and_names_the_better_move() -> None:
    text = say(FOOLS, "g2g4", best=("e4",), reply=("Qh4#",))
    assert text == (
        "It allows Qh4#, which is mate. e4 was better. Winning chances went from 60% to 20%."
    )


def test_a_mate_counts_even_when_the_stored_line_ends_before_it() -> None:
    assert say(FOOLS, "e2e4", best=("Nc3", "Nc6"), best_mate=9).startswith("Nc3 was mate in 9.")
    # Mated either way: the mate is not what the move did wrong.
    assert why(FOOLS, "g2g4", best=("e4",), reply=("Qh4#",), best_mate=-4) == []


def test_a_piece_left_undefended_is_named_with_its_square() -> None:
    # The knight on e5 is attacked by the pawn on d6 and guarded by nothing.
    fen = "4k3/8/3p4/4N3/8/8/8/R3K3 w - - 0 1"
    assert "leaves the knight on e5 undefended: dxe5" in say(
        fen, "a1b1", best=("Nf3",), reply=("dxe5", "Rb5")
    )


def test_a_piece_that_can_be_retaken_is_not_a_loss() -> None:
    # Bxc6 bxc6 is an even trade, so there is nothing to claim.
    fen = "r1bqkbnr/pppp1ppp/2n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 3 3"
    text = say(fen, "h7h6", best=("a6",), reply=("Bxc6", "dxc6"))
    assert text.startswith("a6 was better.")


def test_what_falls_later_needs_the_second_look() -> None:
    assert say(FORK, "b5d4", best=FORKED).startswith("Nc7+ was better. Winning")
    text = say(FORK, "b5d4", best=FORKED, again=(FORKED, ()), tags=("fork",))
    assert text.startswith("Nc7+ would win a rook with a fork.")
    # The second look found a rook that the first one did not see.
    assert why(FORK, "b5d4", best=("Nc7+", "Kd7"), again=(FORKED, ())) == []


def test_a_pawn_is_a_reason_once_a_second_look_confirms_it() -> None:
    fen, again = "4k3/8/2n5/4P3/8/8/8/4K3 w - - 0 1", (("e6",), ("Nxe5", "Kg2"))
    text = say(fen, "e1f1", best=("e6",), reply=("Nxe5",), after=0.45)
    assert text.startswith("e6 was better. Winning")
    text = say(fen, "e1f1", best=("e6",), reply=("Nxe5",), again=again, after=0.45)
    assert text.startswith("It leaves the pawn on e5 undefended: Nxe5. e6 was better.")
    # Far too little for a move that lost 40 points.
    text = say(fen, "e1f1", best=("e6",), reply=("Nxe5",), again=again, after=0.2)
    assert text.startswith("e6 was better, but not for one short reason.")


def test_the_pieces_named_are_the_ones_that_fall() -> None:
    fen = "5rk1/8/6N1/8/8/8/8/4K3 b - - 0 1"
    text = say(fen, "g8g7", best=("Rf7",), reply=("Nxf8", "Kxf8"), again=(("Rf7",), ("Nxf8", "Kxf8")))
    assert "It lets Nxf8 win a rook for a knight." in text


def test_what_goes_either_way_is_not_the_reason() -> None:
    better, reply = ("Rd1", "Rxb4", "Kg2", "Kg7"), ("Bxa1", "b5", "Rxb5", "Ke2")
    text = say(LOOSE, "g1f1", best=better, reply=reply, again=(better, reply))
    assert text.startswith("It leaves the rook on a1 undefended: Bxa1. Rd1 would lose only a pawn.")
    same = ("Kg2", "Bxa1", "b5", "Rxb5")
    text = say(LOOSE, "g1f1", best=same, reply=reply, again=(same, reply))
    assert text.startswith("Kg2 was better, but not for one short reason.")


def test_a_smaller_gain_from_the_move_itself_is_counted() -> None:
    fen, better = "r3k3/8/8/1N6/3p4/8/8/4K3 w - - 0 1", ("Nc7+", "Kd7", "Nxa8", "d3")
    text = say(fen, "b5d4", best=better, reply=("Kd7", "Kd2"), again=(better, ("Kd7", "Kd2")))
    assert text.startswith("Nc7+ would win a rook, this move only a pawn.")


@pytest.mark.parametrize(("taker", "words"), [
    ("b", "gxf3 would win back the knight."), ("q", "gxf3 would win a queen for a knight."),
])
def test_taking_back_is_not_called_winning_a_piece(taker: str, words: str) -> None:
    before = f"4k3/8/8/8/6{taker}1/5N2/6P1/4K3 b - - 0 1"
    now = chess.Board(before)
    now.push_uci("g4f3")
    text = say(now.fen(), "e1f1", best=("gxf3", "Ke7"), reply=("Kd7",), last=(before, "g4f3"))
    assert text.startswith(words)


def test_a_trade_that_the_move_only_evens_is_not_counted() -> None:
    # White has just taken on b5. Black takes back, and Qf3 wins a knight, not
    # "a knight for a pawn".
    before = "rnbqkbnr/p3pppp/2p5/1p6/P1pP4/4P3/1P3PPP/RNBQKBNR w KQkq - 0 5"
    now = chess.Board(before)
    now.push_uci("a4b5")
    better, reply = ("Nf6", "Nc3", "Bb7", "Nf3"), ("Qf3", "Nc6", "Qxc6+", "Bd7", "Qa6")
    seen = {"best": better, "reply": reply, "again": (better, reply)}
    trade = say(now.fen(), "c6b5", **seen, last=(before, "a4b5"))
    assert trade.startswith("It lets Qf3 win a knight. Nf6 was better.")
    # A pawn taken for nothing before it is really won.
    assert say(now.fen(), "c6b5", **seen).startswith("It lets Qf3 win a knight for a pawn.")


def test_a_king_that_can_no_longer_castle() -> None:
    fen = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"
    better = ("Nf3", "Nc6", "Bb5", "a6", "Ba4", "Nf6", "O-O", "Be7")
    reply = ("Nf6", "d3", "Bc5", "Nf3", "O-O", "c3", "d5")
    assert say(fen, "e1e2", best=better, reply=reply, again=(better, reply)).startswith(
        "It costs the right to castle. Nf3 was better."
    )
    assert say(fen, "e1e2", best=better, reply=reply).startswith("Nf3 was better. Winning")


def test_the_proof_is_the_line_up_to_where_the_gain_stands() -> None:
    reason, = why(FORK, "b5d4", best=FORKED, again=(FORKED, ()))
    assert proof(FORK, "b5d4", reason) == {"kind": "line", "fen": FORK, "line": ["Nc7+", "Kd7", "Nxa8"]}
    reason, = why(LOOSE, "g1f1", best=("Rd1",), reply=("Bxa1",))
    assert proof(LOOSE, "g1f1", reason) is None  # the sentence has said it all
    reason, = why(FOOLS, "e2e4", best=("Nc3", "Nc6"), best_mate=9)
    assert proof(FOOLS, "e2e4", reason) is None  # the line stops long before the mate


def test_the_proof_goes_on_until_all_that_the_sentence_names_has_fallen() -> None:
    # 5.Nxf7 gives a knight. The first pawn goes with it, the second one later.
    fen = "r1bqkbnr/pppp1pp1/2n4p/6N1/3pP3/8/PPP2PPP/RNBQKB1R w KQkq - 0 5"
    reply = ("Kxf7", "Bc4+", "d5", "Bxd5+", "Kg6", "O-O", "Kh7")
    reason, = why(fen, "g5f7", best=("Nf3",), reply=reply, again=(("Nf3",), reply), loss=15.0)
    assert (str(reason.gain), reason.gain.at) == ("a knight for two pawns", 1)
    assert proof(fen, "g5f7", reason)["line"] == ["Kxf7", "Bc4+", "d5", "Bxd5+", "Kg6"]


def test_good_moves_get_no_numbers_and_an_unplayable_line_makes_no_claim() -> None:
    assert say(FOOLS, "e2e4", "best") == "The best move here."
    assert say(FOOLS, "e2e3", "mistake", best=("e4",), reply=("Kxh8",)).startswith("e4 was better.")


def test_what_a_line_does_counts_the_move_it_answers() -> None:
    board = chess.Board("5rk1/8/6N1/8/8/8/8/4K3 w - - 0 1")
    assert does(board, ("Nxf8", "Kxf8")) == "Nxf8 wins a rook for a knight."
    # Kxf8 only takes back: the knight has taken a rook.
    assert does(board, ("Kxf8", "Kd2"), chess.Move.from_uci("g6f8")) is None
