from __future__ import annotations

from server.replay import mainline, position_keys


def test_mainline_reads_moves_and_ignores_variations() -> None:
    line = mainline("1. e4 {[%clk 0:03:00]} e5 (1... c5 2. Nf3) 2. Nf3 *")
    assert line is not None and line.from_start
    assert line.moves == ("e2e4", "e7e5", "g1f3")
    assert mainline("") is None


def test_a_set_up_position_is_not_the_start() -> None:
    line = mainline('[SetUp "1"]\n[FEN "8/8/8/4k3/8/8/4P3/4K3 w - - 0 1"]\n\n1. e4 *')
    assert line is not None and not line.from_start and line.moves == ("e2e4",)


def test_position_keys_include_the_last_position_and_merge_transpositions() -> None:
    one, two = position_keys("1. d4 d5 2. c4 *", 16), position_keys("1. c4 d5 2. d4 *", 16)
    assert len(one) == 4
    assert one[-1] == two[-1] and one[1] != two[1]
    assert len(position_keys("1. d4 d5 2. c4 *", 2)) == 3
