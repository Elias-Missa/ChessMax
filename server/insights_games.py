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

from core.grading import EXCELLENT_MAX, MISTAKE_MIN, is_blunder
from core.repertoire import position_key
from server.findings import (
    CRITICAL_VOLATILITY, PIECES, QUIET_VOLATILITY, WINNING_WIN_PROB, Game, MIN_GAMES,
    Move, is_backward, is_rushed, moved_piece, ran_low,
)

EXAMPLES = 8
#: Holding this much of the point counts as still being in the game.
STILL_IN_IT = 0.45

#: A position has to come up in this many games before its results are shown.
RECUR_GAMES = 3
#: Before this ply everybody shares positions; after it nobody does.
RECUR_FIRST_PLY, RECUR_LAST_PLY = 6, 40
#: Scoring no more than this from a position counts as going badly.
#: PLACEHOLDER, like the three above.
RECUR_SCORE = 0.25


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
        # The costliest, not all of them: count with "found".
        "games": sorted(rows, key=lambda r: -float(r["cost"]))[:40],
    }


def tactics(games: Sequence[Game]) -> dict[str, dict[str, int]]:
    """How many mistakes missed or allowed a tactic, for both sides."""

    out = {}
    for side, mine in (("you", True), ("they", False)):
        wrong = [m for g in games for m in g.moves if m.mine == mine and m.loss >= MISTAKE_MIN]
        out[side] = {
            "mistakes": len(wrong),
            "missed": sum(m.tactic == "missed" for m in wrong),
            "allowed": sum(m.tactic == "allowed" for m in wrong),
        }
    return out


def clock_race(games: Sequence[Game]) -> dict[str, Any]:
    """Who has more time as the game goes on, and what running low is worth.

    ``at`` compares both clocks at the same move of the same games. ``None``
    parts mean too few games got that far with their times recorded.
    """

    at = []
    for number in (10, 20, 30, 40):
        pairs = []
        for game in games:
            left = {m.mine: m.clock for m in game.moves if m.number == number}
            if left.get(True) is not None and left.get(False) is not None:
                pairs.append((left[True], left[False]))
        if len(pairs) >= MIN_GAMES:
            at.append({
                "move": number, "games": len(pairs),
                "you": median(p[0] for p in pairs), "they": median(p[1] for p in pairs),
            })
    low = [
        g for g in games
        if ran_low(g.moves, True, g.low_clock)
    ]
    flagged = [g for g in games if g.fact.get("lost_on_time")]
    ends = [g.fact.get("end_win_prob") for g in flagged]
    return {
        "at": at,
        "low": {
            "games": len(low),
            "score": sum(float(g.fact["points"]) for g in low) / len(low) if low else None,
        },
        "lost_on_time": len(flagged),
        "already_losing": sum(p is not None and p < 1 - WINNING_WIN_PROB for p in ends),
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


def recurring(games: Sequence[Game]) -> list[dict[str, Any]]:
    """Positions met in several games that went badly, the costliest first.

    Games that share a position share every one before it too, so of a chain of
    positions met in the same games only the last is listed.
    """

    met: dict[tuple[str, str], dict[str, tuple[int, int]]] = defaultdict(dict)
    for index, game in enumerate(games):
        if game.fact.get("points") is None:
            continue
        color = str(game.fact.get("user_color"))
        for at, move in enumerate(game.moves):
            if move.ply > RECUR_LAST_PLY:
                break
            if move.ply >= RECUR_FIRST_PLY and move.fen:
                met[color, position_key(move.fen)].setdefault(str(game.fact["game_id"]), (index, at))
    deepest: dict[tuple[str, frozenset[str]], list[tuple[int, int]]] = {}
    for (color, _), where in met.items():
        if len(where) < RECUR_GAMES:
            continue
        group, spots = (color, frozenset(where)), list(where.values())
        kept = deepest.get(group)
        if kept is None or spots[0][1] > kept[0][1]:
            deepest[group] = spots
    rows = []
    for spots in deepest.values():
        facts = [games[index].fact for index, _ in spots]
        score = sum(float(f["points"]) for f in facts) / len(facts)
        if score > RECUR_SCORE:
            continue
        game, at = games[spots[0][0]], spots[0][1]
        move = game.moves[at]
        moves = [m.uci for m in game.moves[:at]] if all(m.uci for m in game.moves[:at]) else None
        rows.append({
            "fen": move.fen, "user_color": game.fact.get("user_color"), "ply": move.ply,
            "line": [m.san for m in game.moves[:at]],
            "moves": moves,
            # The last point where it was the player's choice: their own last move
            # may be what is wrong with the position.
            "choose": moves[:at if move.mine else at - 1] if moves else None,
            "opening": game.fact.get("opening_name"),
            "family": game.fact.get("opening_family"),
            "n": len(facts),
            "losses": sum(f["points"] == 0.0 for f in facts),
            "wins": sum(f["points"] == 1.0 for f in facts),
            "score": round(score, 3),
            "games": [
                {
                    "game_id": games[index].fact.get("game_id"),
                    "opponent": games[index].fact.get("opponent"),
                    "ply": games[index].moves[spot].ply,
                }
                for index, spot in spots
            ],
        })
    rows.sort(key=lambda r: (-(0.5 - r["score"]) * r["n"], -r["ply"]))
    return rows[:EXAMPLES]


def free_points(games: Sequence[Game], elo: dict[str, Any]) -> dict[str, Any]:
    """Where the rating left on the board was lost, cut four ways.

    ``elo`` is the headline estimate; this shares the same recoverable points out
    over the moves that lost them, in proportion to what each cost. Every cut
    adds up to the whole, and a move is in exactly one part of each cut.
    """

    total = elo.get("points")
    parts: dict[str, dict[str, dict[str, Any]]] = {cut: {} for cut in CUTS}
    for game in games:
        points = game.fact.get("points")
        if points is None or points >= 1.0:
            continue
        mine = [m for m in game.moves if m.mine]
        findable = any(m.findability is not None for m in mine)
        # The same moves the headline counts (``_elo_left_on_board``).
        lost = [
            m for m in mine
            if ((m.findability or 0) > 60 if findable else is_blunder(m.loss)) and m.loss > 0
        ]
        pool = sum(m.loss for m in lost)
        if not pool:
            continue
        taken = min(1.0 - float(points), pool / 100.0)
        for move in lost:
            for cut, name in CUTS.items():
                part = parts[cut].setdefault(name(game, move), {"share": 0.0, "games": set(), "spots": []})
                part["share"] += taken * move.loss / pool
                part["games"].add(game.fact.get("game_id"))
                part["spots"].append(_spot(game, move))
    whole = sum(p["share"] for p in parts["phase"].values())
    cuts = []
    for cut, found in parts.items():
        order = sorted(found, key=lambda k: -found[k]["share"])
        shares = [found[k]["share"] / whole if whole else 0.0 for k in order]
        worth = _whole_parts(shares, total) if total else [None] * len(order)
        cuts.append({
            "id": cut,
            "parts": [
                {
                    "id": key, "share": round(share, 4), "points": value,
                    # Points of winning chances a game: what a study plan tracks.
                    "per_game": round(100 * found[key]["share"] / len(games), 2),
                    "moves": len(found[key]["spots"]), "games": len(found[key]["games"]),
                    "examples": sorted(found[key]["spots"], key=lambda s: -s["cost"])[:3],
                }
                for key, share, value in zip(order, shares, worth, strict=True)
            ],
        })
    return {"points": total, "basis": elo.get("basis"), "games": elo.get("games"), "cuts": cuts}


def _whole_parts(shares: Sequence[float], total: int) -> list[int]:
    """Whole numbers that add up to ``total`` (largest remainder)."""

    raw = [s * total for s in shares]
    out = [int(r) for r in raw]
    for i in sorted(range(len(raw)), key=lambda i: out[i] - raw[i])[: total - sum(out)]:
        out[i] += 1
    return out


def _moment_kind(game: Game, move: Move) -> str:
    """Why a move went wrong, as far as the board and the clock can tell. The
    first that fits: a tactic missed in time trouble is a clock problem."""

    if move.clock is not None and move.clock < game.low_clock:
        return "clock"
    if is_rushed(game, move):
        return "rushed"
    if move.tactic:
        return "tactic"
    if move.volatility is None:
        return "between"
    if move.volatility >= CRITICAL_VOLATILITY:
        return "sharp"
    return "quiet" if move.volatility <= QUIET_VOLATILITY else "between"


def _standing(game: Game, move: Move) -> str:
    chance = 0.5 if move.win_prob is None else move.win_prob
    return "winning" if chance > WINNING_WIN_PROB else "worse" if chance < 1 - WINNING_WIN_PROB else "level"


CUTS = {
    "phase": lambda game, move: move.phase,
    "moment": _moment_kind,
    "standing": _standing,
    "color": lambda game, move: str(game.fact.get("user_color")),
}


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
    "clock_race", "first_slips", "free_points", "missed_chances", "piece_habits", "recurring", "repeats",
    "repertoire_gap",
    "slide_start", "steering", "tactics", "time_use",
]
