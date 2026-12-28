"""Guess the Elo — what is specific to it: the games and how they are made.

Players watch a game whose hidden rating they have to guess. The games are Maia
self-play at a known rating, generated offline by
``python -m scripts.generate_elo_games``; a set comes with the app. Matchmaking, scoring and the record are
shared with the other game in :mod:`server.duels`.
"""

from __future__ import annotations

import io
import json
import random
import sqlite3
from pathlib import Path

import chess
import chess.pgn

from server.duels import DuelKind

GUESS_MIN = 600
GUESS_MAX = 2600
BUNDLED = Path(__file__).resolve().parents[1] / "core" / "constants" / "elo_games.json"


def _visible(game: sqlite3.Row | None) -> dict[str, object]:
    """The moves only. The stored PGN's headers name the rating."""

    return {"moves": game_moves_san(game["pgn"]) if game else []}


KIND = DuelKind(
    key="elo",
    duels="elo_duels",
    pool="elo_games",
    item_column="game_id",
    truth_column="true_elo",
    seconds=120,
    guess_min=GUESS_MIN,
    guess_max=GUESS_MAX,
    points_scale=200.0,
    bot_sigma=220.0,
    bot_step=50,
    playable="plies >= 20",
    describe=_visible,
    reveal=lambda game: {},
    empty_message=(
        "There are no games to guess yet. Install Maia, then run "
        "python -m scripts.generate_elo_games."
    ),
)


def ensure_pool(conn: sqlite3.Connection) -> None:
    """Load the bundled games when there are none. Games made here come first:
    they may cover more ratings."""

    if conn.execute("SELECT 1 FROM elo_games LIMIT 1").fetchone():
        return
    rows = []
    for entry in json.loads(BUNDLED.read_text(encoding="utf-8"))["games"]:
        game = _new_game()
        node: chess.pgn.GameNode = game
        for uci in entry["moves"].split():
            node = node.add_variation(chess.Move.from_uci(uci))
        rows.append((entry["elo"], _pgn(game), node.ply(), "bundled"))
    conn.executemany("INSERT INTO elo_games (true_elo, pgn, plies, source) VALUES (?, ?, ?, ?)", rows)
    conn.commit()


def _new_game() -> chess.pgn.Game:
    game = chess.pgn.Game()
    game.headers["Event"] = "Guess the Elo Duel"
    # The players' names must not give the rating away.
    game.headers["White"] = "White"
    game.headers["Black"] = "Black"
    return game


def _pgn(game: chess.pgn.Game) -> str:
    return game.accept(chess.pgn.StringExporter(headers=True, variations=False, comments=False))


def ratings_for(policy: object) -> tuple[int, ...]:
    """The ratings a backend can really tell apart, every 100 points.

    Maia-2 puts everything from 2000 up in one bucket and everything below 1100
    in another, so a hidden rating outside that span would be unguessable. Maia-3
    is conditioned on the number itself.
    """

    if type(policy).__name__ == "Maia3Policy":
        return tuple(range(800, 2500, 100))
    return tuple(range(1100, 2000, 100))


# --------------------------------------------------------------------------- #
# Game generation (Maia-2 self-play) — offline pool builder                     #
# --------------------------------------------------------------------------- #


def _sample_move(
    board: chess.Board,
    dist: dict,
    legal: list,
    rng: random.Random,
    *,
    temperature: float,
    top_k: int,
    recent: set,
    undo: tuple,
    recent_from: set,
) -> object:
    """Sample from the policy over the top-``k`` moves, taming the shuffling that
    pure Maia sampling produces at low ratings (it reads as a broken generator).

    Guards: a move that reverses this side's own previous move (``undo``) is
    nearly forbidden; a move landing on a **recently-vacated square**
    (``recent_from`` — the whole knight-shuffle family) is strongly downweighted;
    and a move recreating a recent board placement is downweighted.
    """
    if not dist:
        return rng.choice(legal)
    ranked = sorted(legal, key=lambda m: dist.get(m, 0.0), reverse=True)[:top_k]
    weights: list[float] = []
    for move in ranked:
        w = max(0.0, float(dist.get(move, 0.0))) ** (1.0 / max(0.05, temperature))
        if move.from_square == undo[0] and move.to_square == undo[1]:
            w *= 0.001
        if move.to_square in recent_from:
            w *= 0.08
        board.push(move)
        repeats = board.board_fen() in recent
        board.pop()
        if repeats:
            w *= 0.02
        weights.append(w)
    if sum(weights) <= 0.0:
        return ranked[0] if ranked else rng.choice(legal)
    return rng.choices(ranked, weights=weights, k=1)[0]


def generate_elo_game(
    policy: object,
    elo: int,
    *,
    rng: random.Random,
    max_plies: int = 60,
    temperature: float = 0.8,
    top_k: int = 8,
) -> tuple[str, int]:
    """Play a full game with Maia-2 at ``elo`` on both sides, moves sampled from
    the policy (top-k trims only the degenerate tail; ``temperature`` ~1 keeps
    human variety and, importantly, longer meandering games). Returns
    ``(pgn, plies)``.
    """
    from collections import deque

    board = chess.Board()
    game = _new_game()
    node: chess.pgn.GameNode = game
    recent: deque = deque([board.board_fen()], maxlen=6)
    recent_from: deque = deque(maxlen=5)
    last_move: dict = {chess.WHITE: None, chess.BLACK: None}

    for _ in range(max_plies):
        if board.is_game_over(claim_draw=True):
            break
        legal = list(board.legal_moves)
        dist = policy(board.fen(), elo, legal)  # {move: prob}
        color = board.turn
        prev = last_move[color]
        undo = (prev.to_square, prev.from_square) if prev is not None else (None, None)
        move = _sample_move(
            board, dist, legal, rng,
            temperature=temperature, top_k=top_k,
            recent=set(recent), undo=undo, recent_from=set(recent_from),
        )
        last_move[color] = move
        recent_from.append(move.from_square)
        board.push(move)
        recent.append(board.board_fen())
        node = node.add_variation(move)

    return _pgn(game), board.ply()


def store_game(conn: sqlite3.Connection, true_elo: int, pgn: str, plies: int) -> int:
    cur = conn.execute(
        "INSERT INTO elo_games (true_elo, pgn, plies) VALUES (?, ?, ?)",
        (int(true_elo), pgn, int(plies)),
    )
    conn.commit()
    return int(cur.lastrowid)


def generate_and_store_pool(
    conn: sqlite3.Connection,
    policy: object,
    *,
    per_elo: int = 5,
    elos: tuple[int, ...] | None = None,
    seed: int = 0,
    on_game: object | None = None,
) -> int:
    """Populate ``elo_games`` with ``per_elo`` self-play games at each rating."""
    rng = random.Random(seed)
    elos = elos or ratings_for(policy)
    made = 0
    for elo in elos:
        for _ in range(per_elo):
            # Retry a few times so a quick decisive game (too short to guess
            # from) doesn't land in the pool; keep the last attempt regardless.
            for attempt in range(6):
                pgn, plies = generate_elo_game(policy, elo, rng=rng)
                if plies >= 24 or attempt == 5:
                    break
            store_game(conn, elo, pgn, plies)
            made += 1
            if callable(on_game):
                on_game(elo, plies, made)
    return made


def game_moves_san(pgn: str) -> list[str]:
    """SAN move list for the board replay."""

    game = chess.pgn.read_game(io.StringIO(pgn))
    if game is None:
        return []
    board = game.board()
    out: list[str] = []
    for move in game.mainline_moves():
        out.append(board.san(move))
        board.push(move)
    return out


__all__ = [
    "BUNDLED", "GUESS_MAX", "GUESS_MIN", "KIND", "ensure_pool", "game_moves_san", "generate_and_store_pool",
    "generate_elo_game", "ratings_for", "store_game",
]
