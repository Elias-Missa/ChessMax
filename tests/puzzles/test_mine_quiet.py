import sqlite3
from io import StringIO
from typing import Any

import chess
import chess.engine
import chess.pgn
import pytest

from pipeline import mine_quiet
from pipeline.mine_quiet import (
    MOVE_WINDOWS,
    game_passes_filters,
    looks_quiet,
    mine_quiet_positions,
    mine_quiet_positions_parallel,
    positions_in_move_window,
    sample_quiet_position,
)


class FirstWindowFirstCandidateRng:
    def choice(self, values: Any) -> Any:
        if values == MOVE_WINDOWS:
            return (12, 15)
        return values[0]

    def shuffle(self, values: list[Any]) -> None:
        pass


class LateWindowFirstCandidateRng:
    def choice(self, values: Any) -> Any:
        if values == MOVE_WINDOWS:
            return (25, 30)
        return values[0]

    def shuffle(self, values: list[Any]) -> None:
        pass


def quiet_analysis(fen: str) -> dict[str, list[dict[str, int | str]]]:
    board = chess.Board(fen)
    moves = list(board.legal_moves)[:5]
    evals = [10, 20, 30, 40, 50]
    return {
        "top_moves": [
            {"move": move.uci(), "eval": eval_cp}
            for move, eval_cp in zip(moves, evals, strict=True)
        ]
    }


def lopsided_analysis(fen: str) -> dict[str, list[dict[str, int | str]]]:
    board = chess.Board(fen)
    moves = list(board.legal_moves)[:5]
    evals = [401, 20, 30, 40, 50]
    return {
        "top_moves": [
            {"move": move.uci(), "eval": eval_cp}
            for move, eval_cp in zip(moves, evals, strict=True)
        ]
    }


def test_game_passes_filters_accepts_eligible_game() -> None:
    game = make_game(white_elo="1800", black_elo="1900")

    assert game_passes_filters(game) is True


@pytest.mark.parametrize(
    ("white_elo", "black_elo", "expected"),
    [
        ("1499", "1900", False),
        ("1800", "2201", False),
        ("?", "1900", False),
        ("1800", "1900", True),
    ],
)
def test_game_passes_filters_checks_rating_range(
    white_elo: str,
    black_elo: str,
    expected: bool,
) -> None:
    game = make_game(white_elo=white_elo, black_elo=black_elo)

    assert game_passes_filters(game) is expected


def test_game_passes_filters_rejects_short_games() -> None:
    game = make_game(full_moves=24)

    assert game_passes_filters(game) is False


def test_positions_in_move_window_yields_both_colors() -> None:
    game = make_game(full_moves=30)

    boards = list(positions_in_move_window(game, range(12, 15)))

    # 3 target move numbers × 2 plies each = 6 positions
    assert len(boards) == 6
    # First yield in each pair is after White's move (Black to move)
    assert [board.turn for board in boards] == [
        chess.BLACK,
        chess.WHITE,
        chess.BLACK,
        chess.WHITE,
        chess.BLACK,
        chess.WHITE,
    ]


def test_sample_quiet_position_uses_one_random_window_and_one_position() -> None:
    seen_fens: list[str] = []

    def recording_analysis(fen: str) -> dict[str, list[dict[str, int | str]]]:
        seen_fens.append(fen)
        return quiet_analysis(fen)

    position = sample_quiet_position(
        make_game(full_moves=30),
        rng=FirstWindowFirstCandidateRng(),
        analysis_fn=recording_analysis,
    )

    assert position is not None
    # First candidate in window (12, 15) is the position after White's move 12 → Black to move.
    assert position.side_to_move == "b"
    assert chess.Move.from_uci(position.best_move) in chess.Board(position.fen).legal_moves
    assert position.best_eval == 10.0
    # The first quiet position in the (here unshuffled) window ends the search.
    assert len(seen_fens) == 1


def test_sample_quiet_position_searches_on_until_a_quiet_one() -> None:
    seen_fens: list[str] = []

    def third_is_quiet(fen: str) -> dict[str, list[dict[str, int | str]]]:
        seen_fens.append(fen)
        return quiet_analysis(fen) if len(seen_fens) == 3 else lopsided_analysis(fen)

    position = sample_quiet_position(
        make_game(full_moves=30),
        rng=FirstWindowFirstCandidateRng(),
        analysis_fn=third_is_quiet,
    )

    assert position is not None
    assert position.fen == seen_fens[2]


def test_screen_skips_the_full_search_for_positions_that_are_not_quiet() -> None:
    full: list[str] = []
    screened: list[str] = []

    def screen(fen: str) -> dict[str, list[dict[str, int | str]]]:
        screened.append(fen)
        return quiet_analysis(fen) if len(screened) == 4 else lopsided_analysis(fen)

    def analysis(fen: str) -> dict[str, list[dict[str, int | str]]]:
        full.append(fen)
        return quiet_analysis(fen)

    position = sample_quiet_position(
        make_game(full_moves=30),
        rng=FirstWindowFirstCandidateRng(),
        analysis_fn=analysis,
        screen_fn=screen,
    )

    assert position is not None
    assert len(screened) == 4
    assert full == [screened[3]]


def test_screen_is_wider_than_the_quiet_test() -> None:
    def evals(*values: int) -> dict[str, list[dict[str, int | str]]]:
        return {"top_moves": [{"move": "e2e4", "eval": v} for v in values]}

    assert looks_quiet(evals(140, 120, 110, 190, -190))
    assert not looks_quiet(evals(160, 20, 30, 40, 50))
    assert not looks_quiet(evals(10, 20, 30, 40))


@pytest.mark.integration
def test_parallel_workers_insert_quiet_positions() -> None:
    from server.engine import StockfishAnalyzer

    try:
        with StockfishAnalyzer():
            pass
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"no Stockfish: {exc}")
    pgn_file = StringIO("\n\n".join(export_game(make_game(full_moves=30)) for _ in range(4)))
    connection = sqlite3.connect(":memory:")

    inserted = mine_quiet_positions_parallel(
        pgn_file,
        connection,
        workers=2,
        depth=8,
        screen_depth=4,
        target_count=1,
        batch_size=1,
    )

    assert inserted == 1
    assert connection.execute(
        "SELECT source, classification FROM positions"
    ).fetchall() == [("pipeline_quiet", "quiet")]


def test_parallel_mining_without_stockfish_says_so_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    from chess_vol.engine import EngineNotFoundError

    def missing() -> str:
        raise EngineNotFoundError("no Stockfish")

    monkeypatch.setattr(mine_quiet, "resolve_engine_command", missing)
    pgn_file = StringIO(export_game(make_game(full_moves=30)))

    with pytest.raises(EngineNotFoundError):
        mine_quiet_positions_parallel(pgn_file, sqlite3.connect(":memory:"), workers=2)
    assert pgn_file.tell() == 0


def test_parallel_mining_stops_when_every_game_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    class Failed:
        def ready(self) -> bool:
            return True

        def get(self) -> None:
            raise OSError("engine will not start")

    class FakePool:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            pass

        def __enter__(self) -> "FakePool":
            return self

        def __exit__(self, *exc: object) -> None:
            pass

        def apply_async(self, *args: Any) -> Failed:
            return Failed()

    monkeypatch.setattr(mine_quiet, "resolve_engine_command", lambda: "stockfish")
    monkeypatch.setattr(mine_quiet, "Pool", FakePool)
    pgn_file = StringIO("\n\n".join([export_game(make_game(full_moves=30))] * 60))

    with pytest.raises(RuntimeError, match="failed games in a row"):
        mine_quiet_positions_parallel(pgn_file, sqlite3.connect(":memory:"), workers=2)
    assert "[Event " in pgn_file.read()  # the rest was not read


def test_a_dead_engine_is_opened_again_for_the_next_game(monkeypatch: pytest.MonkeyPatch) -> None:
    opened: list[int] = []

    def search(fen: str) -> dict[str, list[dict[str, int | str]]]:
        if len(opened) == 1:
            raise chess.engine.EngineTerminatedError("engine process died")
        return quiet_analysis(fen)

    def open_engine() -> None:
        opened.append(1)
        mine_quiet._WORKER.update(analysis=search, screen=None)

    monkeypatch.setattr(mine_quiet, "_WORKER", {})
    monkeypatch.setattr(mine_quiet, "_open_worker_engine", open_engine)
    game = export_game(make_game(full_moves=30))

    with pytest.raises(chess.engine.EngineTerminatedError):
        mine_quiet._sample_in_worker(game, 1)
    assert mine_quiet._sample_in_worker(game, 1) is not None
    assert len(opened) == 2


def test_sample_quiet_position_rejects_lopsided_positions() -> None:
    position = sample_quiet_position(
        make_game(full_moves=30),
        rng=FirstWindowFirstCandidateRng(),
        analysis_fn=lopsided_analysis,
    )

    assert position is None


def test_mine_quiet_positions_filters_games_and_inserts_rows() -> None:
    pgn_file = StringIO(
        export_game(make_game(white_elo="1800", black_elo="1900"))
        + "\n\n"
        + export_game(make_game(white_elo="1400", black_elo="1900"))
    )
    connection = sqlite3.connect(":memory:")

    inserted = mine_quiet_positions(
        pgn_file,
        connection,
        target_count=5,
        batch_size=1,
        rng=FirstWindowFirstCandidateRng(),
        analysis_fn=quiet_analysis,
    )

    assert inserted == 1
    rows = connection.execute(
        """
        SELECT source, classification, opening_tag, best_eval,
               solution_moves, themes, rating, rating_deviation
        FROM positions
        """
    ).fetchall()
    assert rows == [
        (
            "pipeline_quiet",
            "quiet",
            None,
            10.0,
            None,
            None,
            1200,  # every choice is equally good, so it starts easy
            None,
        )
    ]


def test_mine_quiet_positions_stops_at_target_count() -> None:
    pgn_file = StringIO(
        export_game(make_game())
        + "\n\n"
        + export_game(make_game())
    )
    connection = sqlite3.connect(":memory:")

    inserted = mine_quiet_positions(
        pgn_file,
        connection,
        target_count=1,
        rng=LateWindowFirstCandidateRng(),
        analysis_fn=quiet_analysis,
    )

    assert inserted == 1
    count = connection.execute("SELECT COUNT(*) FROM positions").fetchone()[0]
    assert count == 1


def test_mine_quiet_positions_validates_arguments() -> None:
    with pytest.raises(ValueError, match="target_count"):
        mine_quiet_positions(StringIO(""), sqlite3.connect(":memory:"), target_count=0)

    with pytest.raises(ValueError, match="batch_size"):
        mine_quiet_positions(StringIO(""), sqlite3.connect(":memory:"), batch_size=0)


def make_game(
    full_moves: int = 25,
    white_elo: str = "1800",
    black_elo: str = "1900",
) -> chess.pgn.Game:
    game = chess.pgn.Game()
    game.headers["Event"] = "Test game"
    game.headers["WhiteElo"] = white_elo
    game.headers["BlackElo"] = black_elo

    board = game.board()
    node = game
    for full_move_index in range(full_moves):
        move_pair = (
            ("g1f3", "g8f6")
            if full_move_index % 2 == 0
            else ("f3g1", "f6g8")
        )
        for uci in move_pair:
            move = chess.Move.from_uci(uci)
            assert move in board.legal_moves
            node = node.add_variation(move)
            board.push(move)

    return game


def export_game(game: chess.pgn.Game) -> str:
    return str(game)
