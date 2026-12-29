"""Twins and thinking: the rules, and that the bundled boards keep to them."""

import json

import chess
import pytest

from core import thinking, twins
from server import thinking as shown_thinking
from server import twins as shown_twins


def _search(chances):
    """An engine that knows the boards in ``chances``: board part -> (move, chance, line)."""

    def search(fen, lines):
        return chances[" ".join(fen.split()[:2])][:lines]

    return search


def _key(fen, *moves):
    return " ".join(twins.after(fen, *moves).fen().split()[:2])


def test_a_twin_is_the_same_move_after_another_sensible_one():
    before = "rnbk1b1r/ppp2ppp/5n2/4N3/4P3/8/PPP2PPP/RNB1KB1R b KQ - 0 6"
    fork = ["e5f7", "d8e8", "f7h8", "f8d6", "f1c4"]
    known = {
        _key(before, "f6e4"): [("e5f7", 0.9, fork)],
        _key(before, "d8e8"): [("e5c4", 0.6, ["e5c4"])],
        _key(before, "d8e8", "e5f7"): [("e8f7", 0.8, ["e8f7", "f1c4"]), ("h8g8", 0.3, ["h8g8"])],
    }
    twin = twins.twin_of(before, "f6e4", fork, ["f6e4", "d8e8"], _search(known))
    assert twin is not None
    assert (twin.move, twin.works, twin.fails, twin.replies, twin.loss) == ("e5f7", "f6e4", "d8e8", ("e8f7",), 40)
    # Still winning, or refuted by nearly anything: nothing to tell apart.
    known[_key(before, "d8e8", "e5f7")] = [("e8f7", 0.4, ["e8f7", "f1c4"])]
    assert twins.twin_of(before, "f6e4", fork, ["d8e8"], _search(known)) is None
    known[_key(before, "d8e8", "e5f7")] = [(m, 0.8, [m]) for m in ("e8f7", "h8g8", "e8e7", "f6e4")]
    assert twins.twin_of(before, "f6e4", fork, ["d8e8"], _search(known)) is None


def test_taking_back_is_not_tempting():
    board = chess.Board("4k3/8/8/3p4/4P3/8/8/4K3 w - - 0 1")
    takes = chess.Move.from_uci("e4d5")
    assert twins.tempting(board, takes, chess.Move.from_uci("d6d4"))
    assert not twins.tempting(board, takes, chess.Move.from_uci("c6d5"))


JUDGED = thinking.read("g1f3:0:b8c6 d1h5:14:g8f6 a2a3:16:e7e5,* b1c3:0:b8c6")
START = "rnbqkbnr/pppp1ppp/8/4p3/4P3/8/PPPP1PPP/RNBQKBNR w KQkq - 0 2"


def test_a_move_that_is_no_mistake_breaks_nothing():
    v = thinking.verdict(START, thinking.read("g1f3:0:b8c6 a2a3:9:e7e5 h2h4:10:b8c6"), ["a2a3"], "a2a3", "h7h6")
    assert (v.right, v.close, v.cause) == (False, True, None)
    v = thinking.verdict(START, thinking.read("g1f3:0:b8c6 h2h4:10:b8c6"), ["h2h4"], "h2h4", "b8c6")
    assert (v.close, v.cause) == (False, "unseen")


@pytest.mark.parametrize("listed, chosen, reply, right, expected, cause", [
    (["g1f3", "d1h5"], "g1f3", "b8c6", True, True, None),
    (["g1f3"], "g1f3", "a7a6", True, False, None),
    (["d1h5", "a2a3"], "d1h5", "g8f6", False, True, "unseen"),
    (["g1f3", "d1h5"], "d1h5", "a7a6", False, False, "reply"),
    (["g1f3", "d1h5"], "d1h5", "g8f6", False, True, "judged"),
    # Nearly anything answers a2a3, so there was no answer to expect.
    (["g1f3", "a2a3"], "a2a3", "h7h6", False, None, "judged"),
])
def test_every_miss_has_one_cause(listed, chosen, reply, right, expected, cause):
    v = thinking.verdict(START, JUDGED, listed, chosen, reply)
    assert (v.right, v.expected, v.cause) == (right, expected, cause)


def test_steps_cannot_be_left_out():
    for listed, chosen, reply in (
        ([], "g1f3", "b8c6"), (["g1f3"], "d1h5", "b8c6"), (["g1f3"], "g1f3", None), (["g1f3"], "g1f3", "e2e4"),
        (["g1f3", "d1h5", "a2a3", "b1c3", "h2h4"], "g1f3", "b8c6"),
    ):
        with pytest.raises(ValueError):
            thinking.verdict(START, JUDGED, listed, chosen, reply)


def test_a_usual_cause_needs_a_lead():
    assert shown_thinking.usual(["unseen"] * 5) == (None, "early")
    assert shown_thinking.usual(["unseen"] * 30 + ["reply"] * 8 + ["judged"] * 7) == ("unseen", "clear")
    assert shown_thinking.usual(["unseen", "reply", "judged"] * 15)[1] == "early"


# ── The bundled boards ───────────────────────────────────────────────────
@pytest.mark.parametrize("pair", shown_twins.bundled(), ids=lambda p: p["id"])
def test_a_bundled_pair_can_be_asked(pair):
    move = chess.Move.from_uci(pair["move"])
    assert pair["works"] != pair["fails"] and pair["loss"] >= 10
    assert 1 <= len(pair["replies"].split()) <= twins.MOST_REPLIES
    for side in ("works", "fails"):
        board = twins.after(pair["before"], pair[side])
        assert board.is_valid() and not board.is_check()
        assert twins.tempting(board, move, chess.Move.from_uci(pair[side]))
        line = pair[f"{side}_line"].split()
        assert line[0] == pair["move"]
        twins.after(board.fen(), *line)
        if side == "works":
            taken = twins.taken_by(chess.Board(pair["before"]), chess.Move.from_uci(pair[side]))
            assert twins.wins(board, line, taken)
        else:
            assert line[1] in pair["replies"].split()
            after = twins.after(board.fen(), pair["move"])
            assert twins.wins(after, line[1:], twins.taken_by(board, move))


def test_thinking_boards_are_judged_move_by_move():
    boards = shown_thinking.bundled()
    kinds = [b["kind"] for b in boards.values()]
    assert len(set(map(kinds.count, shown_thinking.KINDS))) == 1 and len(kinds) >= 300
    pairs = {" ".join(twins.after(p["before"], p[s]).fen().split()[:2])
             for p in shown_twins.bundled() for s in ("works", "fails")}
    for b in boards.values():
        board, moves = chess.Board(b["fen"]), thinking.read(b["moves"])
        assert board.is_valid() and not board.is_check(), b["id"]
        assert set(moves) == {m.uci() for m in board.legal_moves}
        assert {m for m, x in moves.items() if x.loss == 0} == set(b["keeps"]) and b["line"][0] == b["keeps"][0]
        assert (b["rating"] is None) == (b["kind"] == "quiet")
        assert " ".join(b["fen"].split()[:2]) not in pairs, "one board in two exercises"
        for uci, x in moves.items():
            after = twins.after(b["fen"], uci)
            assert all(chess.Move.from_uci(r) in after.legal_moves for r in x.replies)
            assert after.is_game_over() or x.replies
    json.dumps(boards)
