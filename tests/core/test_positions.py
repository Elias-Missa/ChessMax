import chess
import pytest

from core.positions import check_searchable
from server.engine import StockfishAnalyzer

#: Black is to move and White is in check: Stockfish 16 crashes on it every time.
OPPOSITE_CHECK = "6k1/5ppp/8/8/8/8/r4PPP/1r4K1 b - - 0 1"


@pytest.mark.parametrize("fen", [
    OPPOSITE_CHECK,
    "8/8/8/8/8/8/5PPP/6K1 w - - 0 1",
    "P5k1/8/8/8/8/8/8/6K1 w - - 0 1",
])
def test_positions_that_crash_the_engine_are_refused(fen):
    with pytest.raises(ValueError, match="not legal"):
        check_searchable(chess.Board(fen))


@pytest.mark.parametrize("fen", [
    chess.STARTING_FEN,
    "6k1/5ppp/8/8/8/8/8/6K1 w KQkq - 0 1",  # castling rights that cannot be
])
def test_odd_but_harmless_positions_are_searched(fen):
    check_searchable(chess.Board(fen))


def test_the_engine_is_never_asked():
    analyzer = StockfishAnalyzer()
    analyzer.engine = object()  # any search would fail on this
    with pytest.raises(ValueError, match="not legal"):
        analyzer.analyze(OPPOSITE_CHECK)


def test_the_page_is_told_in_words(tmp_path):
    from fastapi.testclient import TestClient

    from chess_vol.server import create_app

    answer = TestClient(create_app()).post("/analyze/fen", json={"fen": OPPOSITE_CHECK})
    assert answer.status_code == 400
    assert "not legal" in answer.json()["detail"]
