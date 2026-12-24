"""The shared Stockfish pool: clean exit, and a player never queues behind a warm-up."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import threading

import chess
import pytest

from server import engine
from server.engine import SharedStockfishAnalyzer, background_work


class SlowFake:
    """Stands in for one Stockfish process; a search blocks until released."""

    release = threading.Event()
    running = 0
    lock = threading.Lock()

    def __init__(self, command: str) -> None: ...
    def __enter__(self): return self
    def __exit__(self, *args): ...

    def analyze(self, fen, depth, multipv):
        with self.lock:
            SlowFake.running += 1
        if fen == "slow":
            self.release.wait(5)
        return {"top_moves": []}


def test_background_searches_leave_an_engine_for_the_player(monkeypatch) -> None:
    monkeypatch.setattr(engine, "StockfishAnalyzer", SlowFake)
    SlowFake.release.clear()
    pool = SharedStockfishAnalyzer(size=2)

    def background() -> None:
        with background_work():
            pool("slow")

    workers = [threading.Thread(target=background) for _ in range(3)]
    for worker in workers:
        worker.start()
    answered = threading.Event()
    player = threading.Thread(target=lambda: (pool("fast"), answered.set()))
    player.start()
    try:
        assert answered.wait(2), "the player's search waited for background work"
    finally:
        SlowFake.release.set()
        for thread in [*workers, player]:
            thread.join(5)


@pytest.mark.integration
def test_engines_that_died_while_idle_are_replaced() -> None:
    from server.engine import resolve_engine_command, StockfishAnalyzer

    try:
        resolve_engine_command()
    except Exception:  # noqa: BLE001 — not installed here
        pytest.skip("Stockfish is not installed")
    pool = SharedStockfishAnalyzer(size=2)
    pool._idle = [StockfishAnalyzer().__enter__() for _ in range(2)]
    for analyzer in pool._idle:
        os.kill(analyzer.engine.transport.get_pid(), signal.SIGKILL)
    try:
        assert pool(chess.STARTING_FEN, depth=4, multipv=1)["top_moves"]
        assert len(pool._idle) == 1
    finally:
        pool.close()


@pytest.mark.integration
def test_a_program_that_used_the_engine_can_exit() -> None:
    code = (
        "from server.engine import analyze, resolve_engine_command\n"
        "try:\n    resolve_engine_command()\n"
        "except Exception:\n    raise SystemExit(77)\n"
        "analyze('8/8/4k3/8/8/4K3/4P3/8 w - - 0 1', depth=4, multipv=1)\n"
    )
    result = subprocess.run([sys.executable, "-c", code], timeout=20)
    if result.returncode == 77:
        pytest.skip("no Stockfish")
    assert result.returncode == 0
