"""One ranked list of what sets this player apart, each with its evidence.

Every page that says something *about the player* - leak board, strengths,
verdict, study plan, film - reads this list, so no two of them can disagree.

What a finding is compared with
    The opponents in the same games. Everybody loses more per move in the
    middlegame than in the opening, so "your middlegame is worse than your
    opening" is true of nearly every player alive. The people you were paired
    with played the same positions at about the same strength, which makes them
    the fair yardstick. They also need no outside data.

    When opponents are stronger or weaker overall, that shows up everywhere at
    once. So the yardstick for one area is scaled by how the rest of the play in
    the same games compares: a finding is about *this* area, not about rating.

How sure it is
    ``server/evidence.py``. Only a ``clear`` finding is worded as a fact.
"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from functools import cached_property
from statistics import fmean, median
from typing import Any, NamedTuple

import chess

from core.coach import ALLOWED, MISSED, is_tactic, read_line, taken_by
from core.grading import MISTAKE_MIN, is_blunder
from server.evidence import (
    CLEAR, EARLY, MAYBE, Estimate, compare_groups, compare_with_zero, jackknife, with_levels,
)
from server.game_shape import CENTRE_LABELS, ENDGAME_LABELS

CRITICAL_VOLATILITY = 60.0
QUIET_VOLATILITY = 35.0
WINNING_WIN_PROB = 0.70

MOVE_WINDOWS = (("1-10", 1, 10), ("11-20", 11, 20), ("21-30", 21, 30),
                ("31-40", 31, 40), ("41+", 41, 10_000))
DAYPARTS = (("night", 0, 6), ("morning", 6, 12), ("afternoon", 12, 18), ("evening", 18, 24))
PIECES = {"N": "knight", "B": "bishop", "R": "rook", "Q": "queen", "K": "king"}

TACTIC_LABELS = {
    "fork": "forks",
    "pin": "pins",
    "skewer": "skewers",
    "deflection": "deflections",
    "discovered_attack": "discovered attacks",
    "back_rank": "back-rank mates",
    "overloaded_defender": "overloaded defenders",
    "zwischenzug": "in-between moves",
    "hanging_piece": "hanging pieces",
    "mate_threat": "mate threats",
    "trapped_piece": "trapped pieces",
}

#: Fewer than this and the check is not run at all.
MIN_MOVES = 20
MIN_GAMES = 8
MIN_GROUP_GAMES = 5
#: White scores about 54% between equal players; half of that edge per side.
FIRST_MOVE_EDGE = 0.04
#: Under this the opening itself is the trouble. PLACEHOLDER: a clear edge for
#: the opponent, about a pawn.
BEHIND = 0.42
#: Times as long over a sharp move as over a quiet one, from which on a player can
#: be said to slow down. PLACEHOLDER: less hardly shows in whole seconds.
SLOWS_DOWN = 1.25


@dataclass(frozen=True, slots=True)
class Move:
    ply: int
    mine: bool
    white: bool
    san: str
    uci: str
    loss: float
    win_prob: float | None
    phase: str
    volatility: float | None
    clock: float | None
    spent: float | None
    book: bool
    tags: tuple[str, ...]
    best_uci: str | None
    best_san: str | None
    fen: str | None
    findability: int | None = None
    #: For a mistake: ``missed`` when the best line won material or mated,
    #: ``allowed`` when the answer to it did, else ``None``.
    tactic: str | None = None

    @property
    def number(self) -> int:
        return (self.ply + 1) // 2


@dataclass(frozen=True)
class Game:
    fact: dict[str, Any]
    moves: list[Move]
    low_clock: float

    @cached_property
    def usual_seconds(self) -> dict[bool, float | None]:
        """Median thinking time a move, for the player (``True``) and the opponent.

        ``None`` under ten timed moves. Pace is judged against the same game, so
        bullet and rapid can be mixed.
        """

        out: dict[bool, float | None] = {}
        for mine in (True, False):
            times = [m.spent for m in self.moves if m.mine == mine and m.spent is not None and not m.book]
            out[mine] = max(0.5, median(times)) if len(times) >= 10 else None
        return out


def is_rushed(game: Game, move: Move) -> bool:
    """Played in under half the usual time for that side in that game."""

    usual = game.usual_seconds[move.mine]
    return usual is not None and move.spent is not None and move.spent < usual / 2


class Tactic(NamedTuple):
    #: ``core.coach.MISSED`` or ``ALLOWED``.
    kind: str
    #: In SAN, from the better move or from the answer to the move played.
    line: tuple[str, ...]


def tactics_of(detail: dict[str, Any], after: dict[str, Any] | None) -> list[Tactic]:
    """The tactics behind a mistake, one missed first.

    They cover every mistake; the named tags (fork, pin ...) are kept for the few
    that are beyond doubt. ``detail`` and ``after`` are two neighbouring stored
    moves. What the second look proved is stored (``reviews._second_look``); an
    older review has only its short first lines to read.
    """

    if "tactics" in detail:
        return [Tactic(t["kind"], tuple(t["line"])) for t in detail["tactics"]]
    out = []
    best = (detail.get("top_lines") or [{}])[0] or {}
    if _wins(detail.get("fen_before"), best, 0):
        out.append(Tactic(MISSED, tuple(best["pv_san"])))
    reply = ((after or {}).get("top_lines") or [{}])[0] or {}
    if after and _wins(after.get("fen_before"), reply, _taken(detail)):
        out.append(Tactic(ALLOWED, tuple(reply["pv_san"])))
    return out


def _wins(fen: str | None, line: dict[str, Any], taken: int) -> bool:
    if not fen or not line.get("pv_san"):
        return False
    try:
        return is_tactic(read_line(chess.Board(fen), line["pv_san"], taken))
    except ValueError:
        return False


def _taken(detail: dict[str, Any]) -> int:
    """What the move itself took, so that an even trade is not called a tactic."""

    fen, uci = detail.get("fen_before"), detail.get("move_uci")
    if not fen or not uci:
        return 0
    board, move = chess.Board(fen), chess.Move.from_uci(uci)
    return taken_by(board, move) if move in board.legal_moves else 0


def read_moves(rows: Sequence[Any], user_color: str) -> list[Move]:
    out = []
    previous: dict[str, Any] = {}
    for row in rows:
        try:
            detail = json.loads(row["detail"]) if row["detail"] else {}
        except (TypeError, json.JSONDecodeError):
            detail = {}
        try:
            tags = json.loads(row["tactic_tags"]) if row["tactic_tags"] else []
        except (TypeError, json.JSONDecodeError):
            tags = []
        lines = detail.get("top_lines") or []
        best = (lines[0] or {}) if lines else {}
        mine = bool(row["is_user_move"])
        out.append(Move(
            ply=int(row["ply"] or 0), mine=mine, white=mine == (user_color == "white"),
            san=str(row["san"] or ""), uci=str(detail.get("move_uci") or ""),
            loss=float(row["delta_w"] or 0.0),
            win_prob=None if row["win_prob"] is None else float(row["win_prob"]),
            phase=str(row["phase"] or "middlegame"),
            volatility=None if row["volatility"] is None else float(row["volatility"]),
            clock=None if row["clock_remaining"] is None else float(row["clock_remaining"]),
            spent=None if row["time_spent"] is None else float(row["time_spent"]),
            book=bool(row["is_book"]), tags=tuple(map(str, tags)) if isinstance(tags, list) else (),
            best_uci=best.get("uci"), best_san=best.get("san"), fen=detail.get("fen_before"),
            findability=None if row["findability"] is None else int(row["findability"]),
        ))
        # A mistake is only understood with the answer to it, which is this row.
        if len(out) > 1 and out[-2].loss >= MISTAKE_MIN:
            out[-2] = _with_tactic(out[-2], previous, detail)
        previous = detail
    if out and out[-1].loss >= MISTAKE_MIN:
        out[-1] = _with_tactic(out[-1], previous, None)
    return out


def _with_tactic(move: Move, detail: dict[str, Any], after: dict[str, Any] | None) -> Move:
    tactics = tactics_of(detail, after)
    return replace(move, tactic=tactics[0].kind if tactics else None)


# ── Checks on moves ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class MoveCheck:
    """A set of moves, compared between the player and the opponents.

    ``rate`` checks ask "how well do you play *in* this situation" (loss per
    move there). The others ask "how much does this cost you a game", which also
    counts how often you get into it - time trouble is mostly about that. Doing
    well there can mean never getting into it, so ``strength`` speaks of the cost
    and not of a skill: nobody without a move in time trouble is good at it.
    """

    id: str
    test: Callable[[Game, int], bool]
    leak: str
    strength: str
    where: str
    practice: str
    section: str
    rate: bool = True


def is_backward(move: Move) -> bool:
    if len(move.uci) < 4 or move.san[:1] not in PIECES or move.san.startswith("O"):
        return False
    step = int(move.uci[3]) - int(move.uci[1])
    return step < 0 if move.white else step > 0


def moved_piece(move: Move) -> str:
    return PIECES.get(move.san[:1], "king" if move.san[:1] in ("O", "0") else "pawn")


def _after_mistake(game: Game, i: int) -> bool:
    if i == 0:
        return False
    before = game.moves[i - 1]
    return before.mine != game.moves[i].mine and before.loss >= MISTAKE_MIN


def move_checks(games: Sequence[Game]) -> list[MoveCheck]:
    checks = [
        MoveCheck(
            f"phase:{phase}", lambda g, i, p=phase: g.moves[i].phase == p,
            f"The {phase} costs you more than it should", f"You do well in the {phase}",
            f"in the {phase}", practice, "quality",
        )
        for phase, practice in (
            ("opening", "openings"), ("middlegame", "mistakes"), ("endgame", "endgame"),
        )
    ]
    checks += [
        MoveCheck(
            "critical", lambda g, i: (g.moves[i].volatility or 0) >= CRITICAL_VOLATILITY,
            "Your accuracy drops in sharp positions", "Steady when it gets sharp",
            "in sharp positions", "forced", "critical",
        ),
        MoveCheck(
            "quiet",
            lambda g, i: g.moves[i].volatility is not None
            and g.moves[i].volatility <= QUIET_VOLATILITY,
            "You lose ground in quiet positions", "Solid when nothing is happening",
            "in quiet positions", "evalhold", "critical",
        ),
        MoveCheck(
            "punish", _after_mistake,
            "Opponents' mistakes go unpunished", "You punish mistakes",
            "right after an opponent's mistake", "mistakes", "critical",
        ),
        MoveCheck(
            "clock",
            lambda g, i: g.moves[i].clock is not None and g.moves[i].clock < g.low_clock,
            "Time trouble costs you points", "Time trouble costs you less than expected",
            "with under a tenth of your starting time left", "forced", "time", rate=False,
        ),
        MoveCheck(
            "rushed", lambda g, i: is_rushed(g, g.moves[i]),
            "Moving too fast costs you points", "Quick moves cost you less than expected",
            "on moves played in under half your usual time", "mistakes", "time", rate=False,
        ),
        MoveCheck(
            "tactics", lambda g, i: g.moves[i].tactic is not None,
            "Tactics cost you more than they should", "Tactics cost you less than expected",
            "on moves that miss or allow a tactic", "puzzles", "critical", rate=False,
        ),
        MoveCheck(
            "blunders", lambda g, i: is_blunder(g.moves[i].loss),
            "Big mistakes cost you more than they should", "Big mistakes cost you less than expected",
            "on outright blunders", "mistakes", "quality", rate=False,
        ),
        MoveCheck(
            "captures", lambda g, i: "x" in g.moves[i].san,
            "Captures cost you more than they should", "You trade well",
            "when you capture", "mistakes", "quality",
        ),
        MoveCheck(
            "backward", lambda g, i: is_backward(g.moves[i]),
            "Retreats cost you more than they should", "You retreat well",
            "when a piece goes backwards", "mistakes", "quality",
        ),
    ]
    checks += [
        MoveCheck(
            f"window:{label}",
            lambda g, i, a=low, b=high: a <= g.moves[i].number <= b,
            f"Moves {label} cost you more than they should", f"You do well in moves {label}",
            f"in moves {label}", "mistakes", "quality",
        )
        for label, low, high in MOVE_WINDOWS
    ]
    checks += [
        MoveCheck(
            f"piece:{piece}", lambda g, i, p=piece: moved_piece(g.moves[i]) == p,
            f"Your {piece} moves cost you", f"Your {piece} moves are a strength",
            f"with {piece} moves", "mistakes", "quality",
        )
        for piece in ("pawn", *PIECES.values())
    ]
    seen = Counter(tag for g in games for m in g.moves for tag in set(m.tags))
    checks += [
        MoveCheck(
            f"tactic:{tag}", lambda g, i, t=tag: t in g.moves[i].tags,
            f"You keep missing {tactic_label(tag)}",
            f"Missed {tactic_label(tag)} cost you less than expected",
            f"on missed {tactic_label(tag)}", "puzzles", "critical", rate=False,
        )
        for tag, n in seen.most_common() if n >= 6
    ]
    return checks


def tactic_label(tag: str) -> str:
    return TACTIC_LABELS.get(tag, tag.replace("_", " ") + "s")


def _excess(t: Sequence[float]) -> float | None:
    """Player's loss rate minus what the opponents' rate says to expect."""

    mine, n_mine, theirs, n_theirs, rest, n_rest, their_rest, n_their_rest = t
    if min(n_mine, n_theirs, n_rest, n_their_rest) <= 0:
        return None
    scale = 1.0
    if their_rest > 0:
        scale = min(2.0, max(0.5, (rest / n_rest) / (their_rest / n_their_rest)))
    return mine / n_mine - scale * theirs / n_theirs


def _run_move_check(check: MoveCheck, games: Sequence[Game]) -> dict[str, Any] | None:
    rows, hits, their_hits = [], 0, 0
    for game in games:
        row = [0.0] * 8
        for i, move in enumerate(game.moves):
            if move.book:
                continue
            inside = check.test(game, i)
            side = 0 if move.mine else 2
            if inside:
                row[side] += move.loss
                hits += move.mine
                their_hits += not move.mine
            else:
                row[side + 4] += move.loss
            if check.rate:
                row[side + 1 if inside else side + 5] += 1
            else:
                row[side + 1] += 1
                row[side + 5] += 1
        rows.append(row)
    if check.rate and min(hits, their_hits) < MIN_MOVES:
        return None
    if not check.rate and hits + their_hits < 6:
        return None
    used = [r for r in rows if r[1] or r[3]]
    if len(used) < MIN_GAMES:
        return None
    estimate = jackknife(rows, _excess)
    if estimate is None:
        return None
    totals = [sum(c) for c in zip(*rows, strict=True)]
    value = totals[0] / totals[1]
    baseline = value - estimate.value
    per_game = totals[1] / len(games)
    if check.rate:
        detail = (
            f"You give up {value:.1f} points of winning chances a move {check.where}. Going by "
            f"the rest of your play against the same opponents, {baseline:.1f} would be expected."
        )
        shown, expected, unit = value, baseline, "points of winning chances a move"
    else:
        shown, expected = value * per_game, baseline * per_game
        unit = "points of winning chances a game"
        detail = (
            f"You lose {shown:.1f} points of winning chances a game {check.where}. Going by the "
            f"rest of your play against the same opponents, {expected:.1f} would be expected."
        )
    return {
        "id": check.id, "estimate": estimate, "sign": -1,
        "titles": (check.leak, check.strength), "detail": detail,
        "impact": abs(estimate.value) * per_game,
        "value": shown, "baseline": expected, "unit": unit, "better": "lower",
        "n": hits if check.rate else hits, "n_unit": "moves",
        "practice": check.practice, "section": check.section,
        "evidence": {"yours": hits, "opponents": their_hits},
    }


# ── Checks on results ────────────────────────────────────────────────────────


def residual(fact: dict[str, Any]) -> float | None:
    """Result minus what the rating gap predicted."""

    if fact.get("points") is None:
        return None
    expected = fact.get("expected_points")
    return float(fact["points"]) - (0.5 if expected is None else float(expected))


def ran_low(moves: Sequence[Move], mine: bool, limit: float) -> bool:
    """Whether that side got short of time in these moves."""

    return any(m.mine == mine and m.clock is not None and m.clock < limit for m in moves)


def opening_par(color: str) -> float:
    """The chance of winning an opening should leave you with: what the colour
    starts with. With at least this it did its job, whatever happened later."""

    return 0.5 + FIRST_MOVE_EDGE * (0.5 if color == "white" else -0.5)


def _out_of_opening(
    games: Sequence[Game], inside: Callable[[dict[str, Any]], bool | None], color: str,
    losing: bool,
) -> tuple[dict[str, Any], str]:
    """Where the player stood when the opening was over, and what that says."""

    stood = [
        g.fact["after_opening"] for g in games
        if inside(g.fact) and g.fact.get("after_opening") is not None
    ]
    if len(stood) < MIN_GROUP_GAMES:
        return {}, ""
    chance = fmean(stood)
    fine = chance >= opening_par(color)
    text = f" When the opening was over you had a {chance * 100:.0f}% chance of winning"
    if losing and fine:
        text += ", so the points go later in the game"
    elif losing and chance < BEHIND:
        text += ", so the trouble starts in the opening"
    return {"after_opening": chance, "opening_fine": fine}, f"{text}."


def _result_check(
    games: Sequence[Game], check_id: str, inside: Callable[[dict[str, Any]], bool | None],
    *, titles: tuple[str, str], where: str, practice: str, section: str,
    minimum: int = MIN_GROUP_GAMES, evidence: dict[str, Any] | None = None,
    adjust: Callable[[dict[str, Any]], float] = lambda fact: 0.0, opening: str | None = None,
) -> dict[str, Any] | None:
    """Results inside a group against results in the player's other games."""

    a, b, points = [], [], []
    for game in games:
        r, member = residual(game.fact), inside(game.fact)
        if r is None or member is None:
            continue
        (a if member else b).append(r - adjust(game.fact))
        if member:
            points.append(float(game.fact["points"]))
    if len(a) < minimum or len(b) < minimum:
        return None
    estimate = compare_groups(a, b)
    if estimate is None:
        return None
    score = fmean(points)
    par = min(1.0, max(0.0, score - estimate.value))
    stood, after = (
        _out_of_opening(games, inside, opening, estimate.value < 0) if opening else ({}, "")
    )
    return {
        "id": check_id, "estimate": estimate, "sign": 1, "titles": titles,
        "detail": (
            f"You score {score * 100:.0f}% {where} over {len(a)} games. Your ratings and your "
            f"other games say {par * 100:.0f}%.{after}"
        ),
        "impact": abs(estimate.value) * 100 * len(a) / len(games),
        "value": score, "baseline": par, "unit": "score", "better": "higher",
        "n": len(a), "n_unit": "games", "practice": practice, "section": section,
        "evidence": {**(evidence or {}), **stood},
    }


def _group_checks(
    games: Sequence[Game], field: str, build: Callable[[Any], dict[str, Any]],
    *, minimum: int = MIN_GROUP_GAMES,
) -> list[dict[str, Any] | None]:
    counts = Counter(g.fact.get(field) for g in games if g.fact.get(field) is not None)
    return [
        _result_check(
            games, inside=lambda f, v=value: None if f.get(field) is None else f[field] == v,
            minimum=minimum, **build(value),
        )
        for value, n in sorted(counts.items(), key=lambda kv: (-kv[1], str(kv[0]))) if n >= minimum
    ]


def daypart(hour: int | None) -> str | None:
    if hour is None:
        return None
    return next(name for name, low, high in DAYPARTS if low <= hour < high)


def _result_checks(games: Sequence[Game]) -> list[dict[str, Any] | None]:
    out: list[dict[str, Any] | None] = []

    known = [
        g.fact for g in games
        if not str(g.fact.get("opening_name") or "Unknown").startswith("Unknown")
    ]
    lines = Counter((f["user_color"], f["opening_name"]) for f in known)
    # An opening is also judged as a whole: split over ten names, none of them has
    # the games to show what all of them together do.
    named: dict[tuple[str, str], set[str]] = defaultdict(set)
    for f in known:
        if f.get("opening_family"):
            named[f["user_color"], f["opening_family"]].add(f["opening_name"])
    whole = Counter(
        (f["user_color"], f["opening_family"]) for f in known
        if len(named[f["user_color"], f.get("opening_family")]) > 1
    )
    for field, counts in (("opening_family", whole), ("opening_name", lines)):
        for (color, name), n in counts.most_common():
            if n < MIN_GROUP_GAMES:
                break
            side = color.capitalize()
            out.append(_result_check(
                games, f"opening:{color}:{name}",
                lambda f, c=color, o=name, k=field: (f["user_color"], f.get(k)) == (c, o),
                titles=(f"{name} is costing you points as {side}", f"{name} works for you as {side}"),
                where=f"in the {name} as {side}", practice="openings", section="openings",
                evidence={"opening": name, "color": color, "whole": field == "opening_family"},
                opening=color,
            ))

    # One check, not two: scoring badly as Black *is* scoring well as White.
    out.append(_result_check(
        games, "color:black", lambda f: f["user_color"] == "black",
        titles=("You score less with Black than you should",
                "Black suits you better than White"),
        where="as Black", practice="openings", section="openings", minimum=MIN_GAMES,
        adjust=lambda f: FIRST_MOVE_EDGE * (0.5 if f["user_color"] == "white" else -0.5),
        evidence={"color": "black"}, opening="black",
    ))
    out.append(_result_check(
        games, "tilt", lambda f: f.get("after_loss"),
        titles=("The game after a loss goes worse", "You bounce back after a loss"),
        where="in the game straight after a loss", practice="rest", section="time",
        minimum=MIN_GAMES,
    ))
    out.append(_result_check(
        games, "late_session",
        lambda f: None if f.get("session_index") is None else f["session_index"] >= 3,
        titles=("Results drop from the third game of a session",
                "You play yourself in: later games go better"),
        where="from the third game of a session on", practice="rest", section="time",
        minimum=MIN_GAMES,
    ))
    out += _group_checks(games, "daypart", lambda part: {
        "check_id": f"daypart:{part}",
        "titles": (f"Results dip {_at(part)}", f"You play your best chess {_at(part)}"),
        "where": _at(part), "practice": "rest", "section": "time",
        "evidence": {"daypart": part},
    }, minimum=MIN_GAMES)
    out += _group_checks(games, "centre", lambda centre: {
        "check_id": f"centre:{centre}",
        "titles": (f"Games with a {CENTRE_LABELS[centre]} go badly",
                   f"You play well with a {CENTRE_LABELS[centre]}"),
        "where": f"in games with a {CENTRE_LABELS[centre]}", "practice": "evalhold",
        "section": "quality", "evidence": {"centre": centre},
    }, minimum=MIN_GAMES)
    out += _ending_checks(games)
    out.append(_conversion_check(games))
    return out


def _at(part: str) -> str:
    return "at night" if part == "night" else f"in the {part}"


def _clock_split(
    rows: Sequence[tuple[float, float, bool]], par: float = 0.0
) -> tuple[dict[str, Any], str]:
    """The same results with and without time trouble: ``(result, start, low)``.

    ``clock_only`` when the games without time trouble are at least at ``par``,
    so nothing is left for the chess to explain.
    """

    low, rest = [r for r in rows if r[2]], [r for r in rows if not r[2]]
    if min(len(low), len(rest)) < MIN_GROUP_GAMES:
        return {}, ""
    split = {
        "low_clock": {"n": len(low), "score": fmean(r[0] for r in low)},
        "enough_time": {"n": len(rest), "score": fmean(r[0] for r in rest)},
        "clock_only": fmean(r[0] - r[1] for r in rest) >= par,
    }
    return split, (
        f" In {len(low)} of those games you got short of time and scored "
        f"{split['low_clock']['score'] * 100:.0f}%; in the other {len(rest)}, "
        f"{split['enough_time']['score'] * 100:.0f}%."
    )


def _ending_checks(games: Sequence[Game]) -> list[dict[str, Any] | None]:
    """Endgame results against the evaluation the endgame started with.

    Losing an ending you entered lost says nothing about how you play endings,
    so the yardstick is the chance you had when it began.
    """

    groups: dict[str, list[tuple[float, float, bool]]] = defaultdict(list)
    for game in games:
        kind, points = game.fact.get("endgame_type"), game.fact.get("points")
        entry = next((
            m.win_prob if m.mine else 1.0 - m.win_prob
            for m in game.moves if m.phase == "endgame" and m.win_prob is not None
        ), None)
        if kind is not None and points is not None and entry is not None:
            ending = [m for m in game.moves if m.phase == "endgame"]
            groups[kind].append((float(points), entry, ran_low(ending, True, game.low_clock)))
    everything = [p - e for rows in groups.values() for p, e, _ in rows]
    out = []
    for kind, rows in sorted(groups.items()):
        if len(rows) < MIN_GROUP_GAMES:
            continue
        estimate = compare_with_zero([p - e for p, e, _ in rows], everything)
        if estimate is None:
            continue
        label = ENDGAME_LABELS[kind]
        score, entry = fmean(r[0] for r in rows), fmean(r[1] for r in rows)
        split, clock = _clock_split(rows)
        out.append({
            "id": f"ending:{kind}", "estimate": estimate, "sign": 1,
            "titles": (f"{label[0].upper()}{label[1:]} cost you points",
                       f"You are strong in {label}"),
            "detail": (
                f"You score {score * 100:.0f}% in {label} over {len(rows)} games. Your positions "
                f"when they began were worth {entry * 100:.0f}%.{clock}"
            ),
            "impact": abs(estimate.value) * 100 * len(rows) / len(games),
            "value": score, "baseline": entry, "unit": "score", "better": "higher",
            "n": len(rows), "n_unit": "games", "practice": "endgame", "section": "quality",
            "evidence": {"endgame_type": kind, **split},
        })
    return out


def _conversion_check(games: Sequence[Game]) -> dict[str, Any] | None:
    """From the first winning position on: your results against your opponents'."""

    mine: list[tuple[float, float, bool]] = []
    theirs: list[tuple[float, float, bool]] = []
    for game in games:
        points = game.fact.get("points")
        if points is None:
            continue
        for bucket, own, result in ((mine, True, points), (theirs, False, 1.0 - points)):
            at = next((
                i for i, m in enumerate(game.moves)
                if m.mine == own and (m.win_prob or 0) > WINNING_WIN_PROB
            ), None)
            if at is not None:
                low = ran_low(game.moves[at:], own, game.low_clock)
                bucket.append((float(result), game.moves[at].win_prob, low))
    if len(mine) < MIN_GAMES or len(theirs) < MIN_GAMES:
        return None
    estimate = compare_groups([p - e for p, e, _ in mine], [p - e for p, e, _ in theirs])
    if estimate is None:
        return None
    score, other = fmean(r[0] for r in mine), fmean(r[0] for r in theirs)
    # Without time trouble on either side, so it is the same comparison.
    calm = [p - e for p, e, low in theirs if not low]
    split, clock = _clock_split(mine, fmean(calm)) if len(calm) >= MIN_GROUP_GAMES else ({}, "")
    return {
        "id": "conversion", "estimate": estimate, "sign": 1,
        "titles": ("Winning positions slip away", "You finish what you start"),
        "detail": (
            f"You reached a winning position in {len(mine)} games and scored {score * 100:.0f}% "
            f"from there. Your opponents scored {other * 100:.0f}% from theirs.{clock}"
        ),
        "impact": abs(estimate.value) * 100 * len(mine) / len(games),
        "value": score, "baseline": other, "unit": "score", "better": "higher",
        "n": len(mine), "n_unit": "games", "practice": "convert", "section": "openings",
        "evidence": {"games": len(mine), "opponents": len(theirs), **split},
    }


def _time_check(games: Sequence[Game]) -> dict[str, Any] | None:
    """Is thinking time spent where it matters, compared with the opponents?"""

    rows = []
    for game in games:
        row = [0.0] * 8
        for move in game.moves:
            if move.spent is None or move.volatility is None or move.book:
                continue
            slot = (
                0 if move.volatility >= CRITICAL_VOLATILITY
                else 2 if move.volatility <= QUIET_VOLATILITY else None
            )
            if slot is not None:
                slot += 0 if move.mine else 4
                row[slot] += move.spent
                row[slot + 1] += 1
        rows.append(row)
    totals = [sum(c) for c in zip(*rows, strict=True)] if rows else [0.0] * 8
    if min(totals[1::2]) < MIN_MOVES or min(totals[0::2]) <= 0:
        return None

    def ratio_gap(t: Sequence[float]) -> float | None:
        if min(t) <= 0:
            return None
        return (t[0] / t[1]) / (t[2] / t[3]) - (t[4] / t[5]) / (t[6] / t[7])

    estimate = jackknife(rows, ratio_gap)
    if estimate is None:
        return None
    sharp, quiet = totals[0] / totals[1], totals[2] / totals[3]
    if estimate.value > 0 and sharp < SLOWS_DOWN * quiet:
        # Opponents who hurry the sharp moves make nobody a careful player.
        return None
    return {
        "id": "time_allocation", "estimate": estimate, "sign": 1,
        "titles": ("You slow down less for sharp moves than your opponents",
                   "You slow down for sharp moves, more than your opponents"),
        "detail": (
            f"You take {sharp:.0f} seconds over sharp moves and {quiet:.0f} over quiet ones. Your "
            f"opponents take {totals[4] / totals[5]:.0f} and {totals[6] / totals[7]:.0f}."
        ),
        # What it costs is not measured, so it never outranks a measured cost.
        "impact": 0.0,
        "value": sharp / quiet, "baseline": sharp / quiet - estimate.value,
        "unit": "times as long", "better": "higher",
        "n": int(totals[1]), "n_unit": "moves", "practice": "mistakes", "section": "time",
        "evidence": {"sharp_seconds": sharp, "quiet_seconds": quiet},
    }


# ── The list ─────────────────────────────────────────────────────────────────


def build_findings(games: Sequence[Game]) -> list[dict[str, Any]]:
    """Every check that had enough data, best evidence and biggest cost first."""

    if len(games) < MIN_GAMES:
        return []
    raw = [_run_move_check(check, games) for check in move_checks(games)]
    raw += _result_checks(games)
    raw.append(_time_check(games))
    found = [r for r in raw if r is not None]
    levels = with_levels([r["estimate"] for r in found])
    # A single area cannot cost more than everything that was lost.
    ceiling = sum(m.loss for g in games for m in g.moves if m.mine) / len(games)

    out = []
    for item, estimate in zip(found, levels, strict=True):
        good = estimate.value * item["sign"] > 0
        out.append(_present(item, estimate, good, ceiling, len(games)))
    rank = {CLEAR: 0, MAYBE: 1, EARLY: 2}
    out.sort(key=lambda f: (rank[f["level"]], -f["impact_win_pct_per_game"], f["p"]))
    return out


def _present(
    item: dict[str, Any], estimate: Estimate, good: bool, ceiling: float, games: int
) -> dict[str, Any]:
    leak, strength = item["titles"]
    # The areas that stand out are partly the ones that got lucky or unlucky, so
    # the estimate is pulled back by how noisy it is (James-Stein).
    strength_of_signal = (estimate.value / estimate.se) ** 2 if estimate.se > 1e-12 else None
    keep = 1.0 if strength_of_signal is None else max(0.0, 1.0 - 1.0 / max(strength_of_signal, 1e-9))
    impact = min(item["impact"] * keep, ceiling)
    # The most this could plausibly be costing. A small number here is the only
    # honest ground for telling somebody that an area is *not* the problem.
    worst = estimate.high if item["sign"] < 0 else -estimate.low
    least = estimate.low if item["sign"] < 0 else -estimate.high
    per_unit = item["impact"] / abs(estimate.value) if estimate.value else 0.0
    return {
        "id": item["id"],
        "kind": "strength" if good else "leak",
        "level": estimate.level,
        "title": strength if good else leak,
        "detail": item["detail"],
        "impact_win_pct_per_game": round(impact, 1),
        "cost_at_least": round(max(0.0, least) * per_unit, 1) if per_unit else None,
        "cost_at_most": round(max(0.0, worst) * per_unit, 1) if per_unit else None,
        "severity": "high" if impact >= 8 else "medium" if impact >= 3 else "low",
        "value": round(item["value"], 4),
        "baseline": round(item["baseline"], 4),
        "unit": item["unit"],
        "better": item["better"],
        "difference": round(estimate.value, 4),
        "low": round(estimate.low, 4),
        "high": round(estimate.high, 4),
        "p": round(estimate.p, 6),
        "n": item["n"],
        "n_unit": item["n_unit"],
        "games": games,
        "more_games": (
            max(0, (estimate.games_needed() or 0) - estimate.n)
            if estimate.level == MAYBE else None
        ),
        "practice": item["practice"],
        "section": item["section"],
        "evidence": item["evidence"],
    }


def leaks(findings: Sequence[dict[str, Any]], *, only_clear: bool = False) -> list[dict[str, Any]]:
    wanted = (CLEAR,) if only_clear else (CLEAR, MAYBE)
    return [f for f in findings if f["kind"] == "leak" and f["level"] in wanted]


def strengths(findings: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    return [f for f in findings if f["kind"] == "strength" and f["level"] == CLEAR]


def by_id(findings: Sequence[dict[str, Any]], finding_id: str) -> dict[str, Any] | None:
    return next((f for f in findings if f["id"] == finding_id), None)


__all__ = [
    "CRITICAL_VOLATILITY", "Game", "Move", "QUIET_VOLATILITY", "WINNING_WIN_PROB",
    "build_findings", "by_id", "daypart", "is_backward", "is_rushed", "leaks", "moved_piece", "opening_par", "ran_low", "read_moves", "residual", "strengths",
    "tactic_label",
]
