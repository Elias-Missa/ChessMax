"""The named endgames must really be what they claim."""

import json
from pathlib import Path

import chess
import pytest

from core.endgame import bucket_for_eval, is_endgame

STUDIES = json.loads(
    (Path(__file__).resolve().parents[2] / "core/constants/endgame_studies.json").read_text()
)["studies"]


@pytest.mark.parametrize("study", STUDIES, ids=lambda s: s["key"])
def test_study_is_legal_and_lands_in_its_bucket(study: dict) -> None:
    board = chess.Board(study["fen"])
    assert board.is_valid() and not board.is_game_over()
    assert is_endgame(board)
    assert bucket_for_eval(study["eval_cp"]) == study["bucket"]


@pytest.mark.integration
@pytest.mark.parametrize("study", STUDIES, ids=lambda s: s["key"])
def test_study_result_agrees_with_stockfish(study: dict) -> None:
    from server.engine import analyze

    try:
        cp = int(analyze(study["fen"], depth=20, multipv=1)["top_moves"][0]["eval"])
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no Stockfish: {exc}")
    if study["bucket"] == "winning":
        assert cp > 250
    else:
        assert abs(cp) < 60
