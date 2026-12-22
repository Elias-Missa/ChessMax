"""What happened in these games: counts and positions, not claims about habits.

Everything here is a plain fact about the analysed games ("you met this position
twice and slipped both times"), so none of it needs a significance level. What
it says about the *player* is decided in ``server/findings.py``.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Sequence
from statistics import median
from typing import Any

from core.grading import EXCELLENT_MAX, MISTAKE_MIN
from core.repertoire import position_key
from server.findings import CRITICAL_VOLATILITY, PIECES, Game, Move, is_backward, moved_piece

EXAMPLES = 8
#: Holding this much of the point counts as still being in the game.
STILL_IN_IT = 0.45


def _spot(game: Game, move: Move, **extra: Any) -> dict[str, Any]:
    """A move the interface can open: which game, which ply, what to show."""

    return {
        "game_id": game.fact.get("game_id"),
        "review_id": game.fact.get("review_id"),
        "opponent": game.fact.get("opponent"),
        "user_color": game.fact.get("user_color"),
        "ply": move.ply,
        "move_no": move.number,
        "san": move.san,
        "move_uci": move.uci or None,
        "best_uci": move.best_uci,
        "best_san": move.best_san,
        "fen": move.fen,
        "cost": round(move.loss, 1),
        **extra,
    }


def slide_start(moves: Sequence[Move]) -> Move | None:
    """The player's move that began the slide in a lost game.

    The biggest single drop often comes when the game is long gone. This is the
    first real error made from the last moment the player still had about half
    the point.
    """

    mine = [m for m in moves if m.mine]
    alive = [i for i, m in enumerate(mine) if (m.win_prob or 0.0) >= STILL_IN_IT]
    start = alive[-1] if alive else 0
    return next((m for m in mine[start:] if m.loss >= MISTAKE_MIN), None)


def first_slips(games: Sequence[Game]) -> dict[str, Any]:
    rows = []
    for game in games:
        if game.fact.get("outcome") != "loss":
            continue
        move = slide_start(game.moves)
        if move is not None:
            rows.append(_spot(
                game, move, phase=move.phase, opening=game.fact.get("opening_name"),
            ))
    by_phase: dict[str, int] = defaultdict(int)
    for row in rows:
        by_phase[row["phase"]] += 1
    return {
        "losses": sum(1 for g in games if g.fact.get("outcome") == "loss"),
        "found": len(rows),
        "median_move": median(r["move_no"] for r in rows) if rows else None,
        "by_phase": dict(by_phase),
        "games": rows[:40],
    }


def time_use(games: Sequence[Game]) -> dict[str, Any]:
    """Seconds spent against how much the move mattered.

    "Fast" and "slow" are relative to the player's own pace in that game (under
    half, or over twice, the median move), so bullet and rapid can be mixed.
    """

    cells: dict[tuple[str, str], dict[str, float]] = defaultdict(
        lambda: {"moves": 0, "loss": 0.0, "mistakes": 0, "seconds": 0.0}
    )
    too_fast, too_slow = [], []
    for game in games:
        timed = [
            m for m in game.moves
            if m.mine and not m.book and m.spent is not None and m.volatility is not None
        ]
        if len(timed) < 10:
            continue
        usual = max(0.5, median(m.spent for m in timed))
        for move in timed:
            pace = "fast" if move.spent < usual / 2 else "slow" if move.spent > usual * 2 else "usual"
            sharp = move.volatility >= CRITICAL_VOLATILITY
            cell = cells["sharp" if sharp else "calm", pace]
            cell["moves"] += 1
            cell["loss"] += move.loss
            cell["mistakes"] += move.loss >= MISTAKE_MIN
            cell["seconds"] += move.spent
            seconds = {"seconds": round(move.spent, 1), "usual_seconds": round(usual, 1)}
            if pace == "fast" and move.loss >= MISTAKE_MIN:
                too_fast.append(_spot(game, move, **seconds))
            if move.spent > usual * 3 and not sharp and move.loss <= EXCELLENT_MAX:
                too_slow.append(_spot(game, move, **seconds))
    too_fast.sort(key=lambda r: -r["cost"])
    too_slow.sort(key=lambda r: -r["seconds"])
    return {
        "rows": [
            {
                "position": position, "pace": pace, "moves": int(cell["moves"]),
                "loss_per_move": cell["loss"] / cell["moves"],
                "mistake_rate": cell["mistakes"] / cell["moves"],
                "mean_seconds": cell["seconds"] / cell["moves"],
            }
            for position in ("sharp", "calm") for pace in ("fast", "usual", "slow")
            if (cell := cells.get((position, pace))) and cell["moves"]
        ],
        "too_fast": {"n": len(too_fast), "examples": too_fast[:EXAMPLES]},
        "too_slow": {
            "n": len(too_slow), "seconds": round(sum(r["seconds"] for r in too_slow)),
            "examples": too_slow[:EXAMPLES],
        },
    }


def missed_chances(games: Sequence[Game]) -> dict[str, Any]:
    """How often one side erred and the other gave it straight back."""

    counts = {True: [0, 0], False: [0, 0]}
    examples = []
    for game in games:
        for before, move in zip(game.moves, game.moves[1:], strict=False):
            if before.mine == move.mine or before.loss < MISTAKE_MIN:
                continue
            missed = move.loss >= MISTAKE_MIN
            counts[move.mine][0] += 1
            counts[move.mine][1] += missed
            if missed and move.mine:
                examples.append(_spot(game, move, their_move=before.san))
    examples.sort(key=lambda r: -r["cost"])
    (chances, missed), (theirs, their_missed) = counts[True], counts[False]
    return {
        "chances": chances, "missed": missed,
        "miss_rate": missed / chances if chances else None,
        "opponent_chances": theirs, "opponent_missed": their_missed,
        "opponent_miss_rate": their_missed / theirs if theirs else None,
        "examples": examples[:EXAMPLES],
    }


def piece_habits(games: Sequence[Game]) -> list[dict[str, Any]]:
    tests = [(p, lambda m, p=p: moved_piece(m) == p) for p in ("pawn", *PIECES.values())]
    tests += [("captures", lambda m: "x" in m.san), ("retreats", is_backward)]
    out = []
    moves = [m for g in games for m in g.moves if not m.book]
    for key, test in tests:
        mine = [m for m in moves if m.mine and test(m)]
        theirs = [m for m in moves if not m.mine and test(m)]
        if len(mine) < 5:
            continue
        out.append({
            "key": key, "moves": len(mine),
            "loss_per_move": sum(m.loss for m in mine) / len(mine),
            "mistake_rate": sum(m.loss >= MISTAKE_MIN for m in mine) / len(mine),
            "opponent_mistake_rate": (
                sum(m.loss >= MISTAKE_MIN for m in theirs) / len(theirs) if theirs else None
            ),
        })
    return out


def repeats(games: Sequence[Game]) -> list[dict[str, Any]]:
    """Positions slipped in more than once: the best drill there is."""

    seen: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for game in games:
        for move in game.moves:
            if move.mine and move.fen and move.loss >= MISTAKE_MIN:
                seen[position_key(move.fen)].append(_spot(game, move))
    rows = []
    for spots in seen.values():
        if len({s["game_id"] for s in spots}) < 2:
            continue
        rows.append({
            **spots[0], "times": len(spots),
            "total_cost": round(sum(s["cost"] for s in spots), 1),
            "played": sorted({s["san"] for s in spots}),
            "games": [{"game_id": s["game_id"], "ply": s["ply"]} for s in spots],
        })
    rows.sort(key=lambda r: -r["total_cost"])
    return rows[:20]


def repertoire_gap(
    connection: sqlite3.Connection, user_id: int | None, games: Sequence[Game]
) -> dict[str, Any] | None:
    """Games where the player left the moves saved in the opening builder.

    ``None`` when nothing is saved: no repertoire is not a perfect one.
    """

    if user_id is None:
        return None
    chosen: dict[tuple[str, str], dict[str, str]] = defaultdict(dict)
    for row in connection.execute(
        "SELECT n.color, n.fen_key, e.uci, e.san FROM opening_edges e "
        "JOIN opening_nodes n ON n.id = e.node_id WHERE e.user_id = ? AND e.role = 'mine'",
        (user_id,),
    ):
        chosen[str(row["color"]), str(row["fen_key"])][str(row["uci"])] = str(row["san"])
    if not chosen:
        return None
    reached, left = 0, []
    for game in games:
        color = str(game.fact.get("user_color"))
        met = False
        for move in game.moves[:40]:
            if not (move.mine and move.fen):
                continue
            saved = chosen.get((color, position_key(move.fen)))
            if saved is None:
                continue
            met = True
            if move.uci not in saved:
                left.append(_spot(
                    game, move, saved=sorted(saved.values()),
                    opening=game.fact.get("opening_name"), outcome=game.fact.get("outcome"),
                ))
                break
        reached += met
    left.sort(key=lambda r: -r["cost"])
    return {
        "games_reached": reached, "games_left": len(left),
        "cost_per_game": round(sum(r["cost"] for r in left) / len(left), 1) if left else None,
        "examples": left[:20],
    }


def steering(games: Sequence[Game]) -> dict[str, Any]:
    """Do the player's moves make the game sharper or calmer?

    Measured as the change from the position before a move to the position it
    leaves. The sharpness *before* the move, which this used to report, was
    mostly the opponent's doing.
    """

    change: dict[bool, list[float]] = {True: [], False: []}
    for game in games:
        for move, after in zip(game.moves, game.moves[1:], strict=False):
            if move.volatility is None or after.volatility is None or move.book:
                continue
            change[move.mine].append(after.volatility - move.volatility)
    if not change[True] or not change[False]:
        return {"mean_change": None, "opponent_mean_change": None, "n": len(change[True])}
    return {
        "mean_change": sum(change[True]) / len(change[True]),
        "opponent_mean_change": sum(change[False]) / len(change[False]),
        "n": len(change[True]),
    }


__all__ = [
    "first_slips", "missed_chances", "piece_habits", "repeats", "repertoire_gap",
    "slide_start", "steering", "time_use",
]
