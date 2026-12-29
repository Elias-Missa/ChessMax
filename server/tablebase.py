"""What an ending with few pieces is worth: exact when the tables answer.

Lichess answers for every position with up to seven men
(https://tablebase.lichess.ovh). Only the position is sent. The service asks for
one question at a time, so there is a lock, and answers are kept while the server
runs. When it cannot be reached, :func:`by_engine` lets Stockfish say it, and the
answer names its source.
"""

from __future__ import annotations

import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from collections.abc import Callable
from typing import Any

import chess

from core.evaluation import win_prob_cp
from pipeline.lichess_explorer import request_headers

logger = logging.getLogger("server.tablebase")

URL = "https://tablebase.lichess.ovh/standard"
TIMEOUT = 4.0
#: How long to leave the service alone after it did not answer.
RETRY_SECONDS = 60.0
KEPT = 20_000
#: Wins the fifty-move rule stops ("cursed") are draws, as over the board.
_WORTH = {
    "win": 1, "maybe-win": 1, "syzygy-win": 1, "loss": -1, "maybe-loss": -1, "syzygy-loss": -1,
    "draw": 0, "cursed-win": 0, "blessed-loss": 0,
}

ENGINE_DEPTH = 16
#: From this winning chance on, Stockfish's word counts as "won", and from the same
#: distance to zero as "lost". Measured on 1,997 moves in 160 boards of the lessons:
#: with 0.65 to 0.75 it agreed with the tables on 99.9%, with 0.80 on 99.0%.
ENGINE_WINS = 0.70

_lock = threading.Lock()
_kept: OrderedDict[str, dict[str, Any]] = OrderedDict()
_failed_at = float("-inf")


def _fetch(fen: str) -> Any:
    request = urllib.request.Request(
        f"{URL}?{urllib.parse.urlencode({'fen': fen})}", headers=request_headers("chess-trainer/1.0")
    )
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:  # noqa: S310
        return json.loads(response.read())


#: Replaced in tests.
FETCH_JSON: Callable[[str], Any] = _fetch


def lookup(fen: str) -> dict[str, Any] | None:
    """``{"result", "moves": [{"uci", "result", "distance"}], "source"}``, or ``None``.

    ``result`` is 1, 0 or -1 for the side to move, and of a move for who plays it.
    ``distance`` is how long it takes to the end (larger is longer), when known.
    """

    global _failed_at
    board = chess.Board(fen)
    if chess.popcount(board.occupied) > 7:
        return None
    # The clock of the fifty-move rule does not matter here, and would split the answers.
    key = " ".join(fen.split()[:4]) + " 0 1"
    with _lock:
        if key in _kept:
            return _kept[key]
        if time.monotonic() - _failed_at < RETRY_SECONDS:
            return None
        try:
            answer = _read(FETCH_JSON(key))
        except (urllib.error.URLError, TimeoutError, OSError, ValueError, KeyError, TypeError) as exc:
            logger.warning("the endgame tables did not answer: %s", exc)
            _failed_at = time.monotonic()
            return None
        _kept[key] = answer
        if len(_kept) > KEPT:
            _kept.popitem(last=False)
        return answer


def _read(data: dict[str, Any]) -> dict[str, Any]:
    if data["checkmate"] or data["stalemate"]:
        return {"result": -1 if data["checkmate"] else 0, "moves": [], "source": "tables"}
    moves = []
    for move in data["moves"]:
        # After the move it is the other side's turn.
        end = move["dtm"] if move.get("dtm") is not None else move.get("dtz")
        moves.append({
            "uci": move["uci"], "result": -_WORTH[move["category"]],
            "distance": None if end is None else abs(int(end)),
        })
    return {"result": _WORTH[data["category"]], "moves": moves, "source": "tables"}


def by_engine(fen: str, analyzer: Callable[..., Any]) -> dict[str, Any] | None:
    """The same answer from Stockfish. Nearly always right, but not proof."""

    board = chess.Board(fen)
    legal = board.legal_moves.count()
    if not legal:
        return {"result": -1 if board.is_check() else 0, "moves": [], "source": "engine"}
    if board.is_insufficient_material():
        return {
            "result": 0, "source": "engine",
            "moves": [{"uci": m.uci(), "result": 0, "distance": None} for m in board.legal_moves],
        }
    try:
        top = analyzer(fen, depth=ENGINE_DEPTH, multipv=legal).get("top_moves", [])
    except (RuntimeError, OSError):
        logger.warning("Stockfish could not judge an ending", exc_info=True)
        return None
    moves = []
    for move in top:
        chance = win_prob_cp(int(move["eval"]))
        worth = 1 if chance >= ENGINE_WINS else -1 if chance <= 1 - ENGINE_WINS else 0
        moves.append({"uci": move["move"], "result": worth, "distance": None})
    if not moves:
        return None
    return {"result": max(m["result"] for m in moves), "moves": moves, "source": "engine"}


__all__ = ["ENGINE_WINS", "by_engine", "lookup"]
