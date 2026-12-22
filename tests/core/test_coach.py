from __future__ import annotations

from core.coach import explain


def say(fen, move, label="blunder", best=("Nf3",), reply=(), tags=()):
    return explain(fen, move, label, before=0.6, after=0.2, best_line=best, reply_line=reply, tags=tags)


FOOLS = "rnbqkbnr/pppp1ppp/8/4p3/8/5P2/PPPPP1PP/RNBQKBNR w KQkq - 0 2"


def test_a_move_that_allows_mate_says_so_and_names_the_better_move() -> None:
    text = say(FOOLS, "g2g4", best=("e4",), reply=("Qh4#",))
    assert text == (
        "It allows Qh4#, which is mate. e4 was better. Winning chances went from 60% to 20%."
    )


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


def test_the_missed_win_is_counted_from_the_line_and_uses_the_tactic_name() -> None:
    # Nc7+ forks king and rook.
    fen = "r3k3/8/8/1N6/8/8/8/4K3 w - - 0 1"
    text = say(fen, "b5d4", "miss", best=("Nc7+", "Kd7", "Nxa8", "Kc8"), tags=("fork",))
    assert text.startswith("Nc7+ would win a rook with a fork.")


def test_good_moves_get_no_numbers_and_an_unplayable_line_makes_no_claim() -> None:
    assert say(FOOLS, "e2e4", "best") == "The best move here."
    assert say(FOOLS, "e2e3", "mistake", best=("e4",), reply=("Kxh8",)).startswith("e4 was better.")
