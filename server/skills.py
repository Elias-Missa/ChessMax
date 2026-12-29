"""Did practice reach the player's games? Each skill, before and after.

A drill says how a player does in drills. This reads the reviewed games instead:
how often a skill was asked for, and how it went, in the games before the player
began practising it and in the ones since.

What keeps it honest
    * What counts as a chance is decided by the position, never by the move that
      was played. A tactic counts when it was there and the game was not decided
      without it, found or not.
    * The game is the unit and the number of skills is corrected for
      (``server/evidence.py``), so only a ``clear`` change is called one. What the
      games at hand could show at all is said beside it.
    * Only games of one speed are compared, and the opponents' numbers in the same
      games stand next to the player's: when both moved, it was not the practice.
    * It says that the games changed, never why. A skill picked because it looked
      bad looks better afterwards by luck alone, and the page says so.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

import chess

from core.clocks import low_clock_seconds
from core.coach import LineFacts, is_tactic, material, read_line, taken_by
from core.evaluation import clamp_mate_cp, win_prob_cp
from core.grading import MISTAKE_MIN
from server import ideas
from server.evidence import CLEAR, MAYBE, Estimate, compare_rates, with_levels
from server.findings import CRITICAL_VOLATILITY, QUIET_VOLATILITY, WINNING_WIN_PROB

logger = logging.getLogger(__name__)

#: Raise this when a skill is read differently, and stored games are read again.
VERSION = 1
#: Where the answers for each block end up: table, time column, extra condition.
_PRACTICE = "card_id IN (SELECT id FROM practice_cards WHERE kind = '{}')"
ACTIVITY: dict[str, tuple[tuple[str, str, str], ...]] = {
    "mistakes": (("practice_reviews", "answered_at", _PRACTICE.format("mistake")),),
    "losses": (("practice_reviews", "answered_at", _PRACTICE.format("review")),
               ("debrief_moments", "answered_at", "reason IS NOT NULL")),
    "openings": (("repertoire_attempts", "timestamp", "1"),),
    "tactics": (
        ("attempts", "timestamp", "1"),
        ("practice_reviews", "answered_at",
         "card_id IN (SELECT c.id FROM practice_cards c JOIN mistake_puzzles m "
         "ON c.ref = CAST(m.id AS TEXT) WHERE c.kind = 'mistake' "
         "AND m.tactic IN ('allowed', 'missed'))"),
        ("safe_answers", "answered_at", "1"),
        ("twin_answers", "answered_at", "1"),
        ("idea_followups", "answered_at", "solved IS NOT NULL AND idea != ''"),
    ),
    "endgames": (("endgame_results", "created_at", "clock_seconds IS NULL"),),
    "clock": (("endgame_results", "created_at", "clock_seconds IS NOT NULL"),),
    "middlegame": (("hold_results", "timestamp", "mode = 'evalhold'"), ("plan_answers", "answered_at", "1")),
    "calculation": (("forced_attempts", "timestamp", "1"), ("thinking", "answered_at", "right IS NOT NULL")),
}

#: Games on each side of the first drill, the nearest before it and the latest after.
WINDOW = 150
#: Games with the skill in them, on each side, before a comparison is shown.
#: PLACEHOLDER: under this even a large change would not show.
MIN_GAMES = 10
#: Games read in one request, about 30 ms each. The page asks again for the rest.
READ_AT_ONCE = 40
#: A real change this many standard errors wide shows four times out of five.
SHOWS = 2.8
EXAMPLES = 3


@dataclass(frozen=True)
class Skill:
    name: str
    #: What the number is, after the number.
    measure: str
    unit: str  # share | per100 | points
    higher: bool
    #: Where the drills for it are counted, a key of ``ACTIVITY``.
    block: str
    route: str


SKILLS: dict[str, Skill] = {
    "found": Skill(
        "Finding tactics", "of the tactics that mattered, found", "share", True, "tactics", "/puzzles",
    ),
    "allowed": Skill(
        "Not allowing tactics", "of 100 moves let one through", "per100", False, "tactics",
        "/training/safe",
    ),
    "opening": Skill(
        "Openings", "points of winning chances lost a move", "points", False, "openings",
        "/openings/practice",
    ),
    "quiet": Skill(
        "Quiet positions", "points of winning chances lost a move", "points", False, "middlegame",
        "/training/plans",
    ),
    "sharp": Skill(
        "Sharp positions", "points of winning chances lost a move", "points", False, "calculation",
        "/training/forced",
    ),
    "endgame": Skill(
        "Endgames", "points of winning chances lost a move", "points", False, "endgames",
        "/training/endgame",
    ),
    "conversion": Skill(
        "Winning won games", "scored from winning positions", "share", True, "endgames",
        "/training/endgame",
    ),
    "clock": Skill(
        "Time", "of the moves made short of time", "share", False, "clock", "/training/endgame",
    ),
}


# --------------------------------------------------------------------------- #
# Reading one game                                                             #
# --------------------------------------------------------------------------- #


def _taken(detail: dict[str, Any]) -> int:
    board = chess.Board(detail["fen_before"])
    move = chess.Move.from_uci(detail["move_uci"])
    return taken_by(board, move) if move in board.legal_moves else 0


def _best(detail: dict[str, Any], taken: int) -> LineFacts | None:
    lines = detail.get("top_lines") or []
    if not lines or not lines[0].get("pv_san"):
        return None
    return read_line(chess.Board(detail["fen_before"]), lines[0]["pv_san"], taken)


def _mattered(detail: dict[str, Any], facts: LineFacts, taken: int) -> bool:
    """Was the game open without the tactic?

    A fork in a position that is won anyway asks nothing of anybody. Without it the
    position is worth what the tactic wins less, or for a mate the material there is.
    """

    best = detail["top_lines"][0]
    board = chess.Board(detail["fen_before"])
    with_it = clamp_mate_cp(best.get("eval_cp"), best.get("mate"))
    without = (
        100 * (material(board, board.turn) + taken) if facts.mate_in is not None
        else with_it - 100 * facts.gain
    )
    return 100 * (win_prob_cp(with_it) - win_prob_cp(without)) >= MISTAKE_MIN


def _idea(detail: dict[str, Any], taken: int, last_uci: str | None) -> str | None:
    board, line = chess.Board(detail["fen_before"]), []
    for san in detail["top_lines"][0]["pv_san"]:
        try:
            line.append(board.push_san(san).uci())
        except ValueError:
            break
    return ideas.idea_of(detail["fen_before"], line, taken=taken, last_uci=last_uci)


def read(
    rows: Sequence[sqlite3.Row], *, user_color: str, result: str | None, time_control: str | None
) -> dict[str, Any]:
    """``{skill: [mine, times, theirs, times]}`` for one reviewed game.

    A move without a known loss is left out: it is not a perfect one.
    """

    skills = {key: [0.0, 0, 0.0, 0] for key in SKILLS}
    by_idea: dict[str, list[float]] = {}
    missed: list[list[Any]] = []
    low = low_clock_seconds(time_control)
    details = [json.loads(row["detail"]) if row["detail"] else {} for row in rows]
    winning: set[bool] = set()

    def add(row: list[float], mine: bool, value: float) -> None:
        row[0 if mine else 2] += value
        row[1 if mine else 3] += 1

    for i, row in enumerate(rows):
        mine, loss, detail = bool(row["is_user_move"]), row["delta_w"], details[i]
        if row["clock_remaining"] is not None and not row["is_book"]:
            add(skills["clock"], mine, float(row["clock_remaining"]) < low)
        if (row["win_prob"] or 0) > WINNING_WIN_PROB:
            winning.add(mine)
        if loss is None:
            continue
        if row["phase"] == "opening":
            add(skills["opening"], mine, loss)
        if row["is_book"]:
            continue
        if row["phase"] == "endgame":
            add(skills["endgame"], mine, loss)
        if row["volatility"] is not None:
            if row["volatility"] <= QUIET_VOLATILITY:
                add(skills["quiet"], mine, loss)
            elif row["volatility"] >= CRITICAL_VOLATILITY:
                add(skills["sharp"], mine, loss)
        if not detail.get("fen_before") or not detail.get("move_uci"):
            continue
        before = details[i - 1] if i and details[i - 1].get("move_uci") else None
        taken = _taken(before) if before else 0
        facts = _best(detail, taken)
        if facts is not None and is_tactic(facts) and _mattered(detail, facts, taken):
            idea = _idea(detail, taken, before["move_uci"] if before else None)
            found = loss < MISTAKE_MIN
            add(skills["found"], mine, found)
            if idea:
                add(by_idea.setdefault(idea, [0.0, 0, 0.0, 0]), mine, found)
            if mine and not found:
                missed.append([row["ply"], idea])
        slipped = loss >= MISTAKE_MIN
        after = details[i + 1] if i + 1 < len(rows) else {}
        # Whether a mistake let a tactic through is only known from the answer to it.
        if not slipped or after.get("fen_before"):
            add(skills["allowed"], mine, slipped and is_tactic(_best(after, _taken(detail))))

    points = {"1-0": 1.0, "0-1": 0.0, "1/2-1/2": 0.5}.get(result or "")
    if points is not None:
        own = points if user_color == "white" else 1 - points
        for mine in winning:
            add(skills["conversion"], mine, own if mine else 1 - own)
    return {
        "skills": {key: value for key, value in skills.items() if value[1] or value[3]},
        "ideas": by_idea, "missed": missed,
    }


def read_games(connection: sqlite3.Connection, user_id: int, limit: int = READ_AT_ONCE) -> int:
    """Read the games not read yet, newest first. Returns how many are still left."""

    stale = connection.execute(
        "SELECT r.review_id, r.user_color, g.result, g.time_control, "
        f"'{VERSION}:' || COALESCE(r.grading_version, '') || ':' || COALESCE(r.updated_at, '') AS now "
        "FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "LEFT JOIN skill_facts f ON f.review_id = r.review_id "
        "WHERE r.user_id = ? AND length(g.played_at) > 10 AND g.time_class IS NOT NULL "
        "AND COALESCE(f.stamp, '') != now ORDER BY g.played_at DESC", (user_id,),
    ).fetchall()
    noted = []
    for game in stale[:limit]:
        rows = connection.execute(
            "SELECT ply, is_user_move, delta_w, is_book, phase, volatility, clock_remaining, win_prob, "
            "detail FROM review_moves WHERE review_id = ? ORDER BY ply", (game["review_id"],),
        ).fetchall()
        try:
            facts = read(
                rows, user_color=game["user_color"], result=game["result"],
                time_control=game["time_control"],
            )
        except (KeyError, TypeError, ValueError):
            # An old or partial review. It is noted as empty, so it is not tried again.
            logger.warning("no skills read from review %s", game["review_id"], exc_info=True)
            facts = {"skills": {}, "ideas": {}, "missed": []}
        noted.append((game["review_id"], game["now"], json.dumps(facts, separators=(",", ":"))))
    if noted:
        with connection:
            connection.executemany(
                "INSERT OR REPLACE INTO skill_facts (review_id, stamp, facts) VALUES (?, ?, ?)", noted
            )
    return max(0, len(stale) - limit)


# --------------------------------------------------------------------------- #
# Before and after                                                             #
# --------------------------------------------------------------------------- #


def practised(connection: sqlite3.Connection, user_id: int, block: str) -> tuple[str | None, int]:
    """When the first drill was answered, and how many have been."""

    first, count = None, 0
    for table, column, condition in ACTIVITY[block]:
        begun, n = connection.execute(
            # The modes write times in two formats; datetime() reads both.
            f"SELECT MIN(datetime({column})), COUNT(*) FROM {table} WHERE user_id = ? AND {condition}",
            (user_id,),
        ).fetchone()
        count += n
        if begun and (first is None or begun < first):
            first = begun
    return first, count


def _side(rows: Iterable[Sequence[float]], at: int) -> list[tuple[float, float]]:
    return [(r[at], r[at + 1]) for r in rows if r[at + 1] > 0]


def _rate(rows: Sequence[Sequence[float]]) -> dict[str, Any] | None:
    times = sum(r[1] for r in rows)
    if not times:
        return None
    return {"value": sum(r[0] for r in rows) / times, "games": len(rows), "times": int(times)}


def _shown(skill: Skill, value: float) -> str:
    return f"{value * 100:.0f}%" if skill.unit == "share" else (
        f"{value * 100:.1f}" if skill.unit == "per100" else f"{value:.1f}"
    )


def _size(skill: Skill, change: float) -> str:
    size = abs(change) * (1 if skill.unit == "points" else 100)
    return f"{size:.0f}" if skill.unit == "share" else f"{size:.1f}"


def _unit(skill: Skill, size: str) -> str:
    return "" if skill.unit != "share" else f" percentage point{'' if size == '1' else 's'}"


def _between(skill: Skill, estimate: Estimate) -> str:
    """Worst end first, whichever way is better: "3 percentage points worse and 21 better"."""

    ends = sorted((estimate.low, estimate.high), reverse=not skill.higher)
    words = []
    for end in ends:
        size = _size(skill, end)
        unit = "" if any(char.isdigit() for char in "".join(words)) else _unit(skill, size)
        words.append(
            f"{size}{unit} {'better' if (end > 0) == skill.higher else 'worse'}"
            if float(size) else "no change"
        )
    return " and ".join(words)


_VERDICTS = {
    (CLEAR, True): "Improved", (CLEAR, False): "Got worse",
    (MAYBE, True): "Maybe better", (MAYBE, False): "Maybe worse",
}


def _compared(skill: Skill, estimate: Estimate) -> dict[str, Any]:
    better = (estimate.value > 0) == skill.higher
    detail = f"Likely between {_between(skill, estimate)}."
    if estimate.level == CLEAR:
        detail += " Your games do not normally vary that much."
    else:
        if estimate.level == MAYBE:
            detail += " It can still be luck, because several skills are checked at once."
        size = _size(skill, SHOWS * estimate.se)
        detail += f" With this many games, only a change of {size}{_unit(skill, size)} or more would show."
    return {
        "state": "compared", "level": estimate.level, "better": better,
        "verdict": _VERDICTS.get((estimate.level, better), "No change shown yet"),
        "detail": detail, "change": round(estimate.value, 4),
        "low": round(estimate.low, 4), "high": round(estimate.high, 4),
    }


def _waiting(before: int, after: int) -> dict[str, Any]:
    if before < MIN_GAMES:
        detail = (
            f"{before} of the {MIN_GAMES} games needed from before you began. "
            "An Insights report over a longer period can add older ones."
        )
    else:
        detail = f"{after} of the {MIN_GAMES} games needed since you began."
    return {"state": "waiting", "verdict": "Too few games", "detail": detail}


def _judge(
    items: Sequence[tuple[Skill, list[Sequence[float]], list[Sequence[float]]]]
) -> list[dict[str, Any]]:
    """Each skill with its two sides, all judged together: more looks, more luck."""

    out: list[dict[str, Any]] = []
    estimates: list[tuple[int, Estimate]] = []
    for skill, before, after in items:
        a, b = _side(after, 0), _side(before, 0)
        entry: dict[str, Any] = {
            "before": _rate(b), "after": _rate(a),
            "opponents": {"before": _rate(_side(before, 2)), "after": _rate(_side(after, 2))},
        }
        estimate = compare_rates(a, b) if min(len(a), len(b)) >= MIN_GAMES else None
        if estimate is None:
            entry.update(_waiting(len(b), len(a)))
        else:
            estimates.append((len(out), estimate))
        out.append(entry)
    for (at, _), estimate in zip(estimates, with_levels([e for _, e in estimates]), strict=True):
        out[at].update(_compared(items[at][0], estimate))
    for (skill, _, _), entry in zip(items, out, strict=True):
        for side in (entry, entry["opponents"]):
            for when in ("before", "after"):
                if side[when]:
                    side[when]["text"] = _shown(skill, side[when]["value"])
    return out


def report(
    connection: sqlite3.Connection, user_id: int, time_class: str | None = None
) -> dict[str, Any]:
    left = read_games(connection, user_id)
    if left:
        return {"left": left}
    speeds = [
        {"id": r[0], "games": r[1]} for r in connection.execute(
            "SELECT g.time_class, COUNT(*) AS n FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
            "JOIN skill_facts f ON f.review_id = r.review_id "
            "WHERE r.user_id = ? AND length(g.played_at) > 10 AND g.time_class IS NOT NULL "
            "GROUP BY g.time_class ORDER BY n DESC, g.time_class", (user_id,),
        )
    ]
    if not speeds:
        return {"left": 0, "speeds": [], "skills": []}
    speed = time_class if time_class in {s["id"] for s in speeds} else speeds[0]["id"]
    games = [
        (r["at"], r["game_id"], json.loads(r["facts"])) for r in connection.execute(
            "SELECT datetime(g.played_at) AS at, g.game_id, f.facts FROM best_reviews r "
            "JOIN games g ON g.game_id = r.game_id JOIN skill_facts f ON f.review_id = r.review_id "
            "WHERE r.user_id = ? AND g.time_class = ? AND length(g.played_at) > 10 "
            "ORDER BY at", (user_id, speed),
        )
    ]
    begun = {block: practised(connection, user_id, block) for block in {s.block for s in SKILLS.values()}}

    def split(block: str) -> tuple[list[Any], list[Any]]:
        since = begun[block][0]
        return [g for g in games if g[0] < since][-WINDOW:], [g for g in games if g[0] > since][-WINDOW:]

    def rows(some: list[Any], part: str, key: str) -> list[Sequence[float]]:
        return [g[2][part][key] for g in some if key in g[2][part]]

    trained = [key for key, skill in SKILLS.items() if begun[skill.block][0]]
    judged = dict(zip(trained, _judge([
        (SKILLS[key], *(rows(side, "skills", key) for side in split(SKILLS[key].block)))
        for key in trained
    ]), strict=True))
    out = []
    for key, skill in SKILLS.items():
        since, drills = begun[skill.block]
        entry: dict[str, Any] = {
            "id": key, "name": skill.name, "measure": skill.measure, "route": skill.route,
            "drills": drills, "since": None if since is None else f"{since.replace(' ', 'T')}Z",
        }
        if since is None:
            now = _rate(_side(rows(games[-WINDOW:], "skills", key), 0))
            entry |= {
                "state": "not_practised", "verdict": "Not practised yet", "now": now,
            }
            if now:
                now["text"] = _shown(skill, now["value"])
        else:
            entry |= judged[key]
        out.append(entry)
    if "found" in judged:
        out[0] |= _tactics(*split("tactics"), rows)
    out.sort(key=lambda e: ("compared", "waiting", "not_practised").index(e["state"]))
    return {
        "left": 0, "speeds": speeds, "speed": speed, "games": len(games), "minimum": MIN_GAMES,
        "skills": out,
    }


def _tactics(before: list[Any], after: list[Any], rows: Any) -> dict[str, Any]:
    """The same, idea by idea, and the latest tactics that were missed."""

    seen = [k for k in ideas.IDEAS if rows(before, "ideas", k) or rows(after, "ideas", k)]
    judged = _judge([
        (SKILLS["found"], rows(before, "ideas", key), rows(after, "ideas", key)) for key in seen
    ])
    parts = [
        {"id": key, "name": ideas.IDEAS[key].name, **entry}
        for key, entry in zip(seen, judged, strict=True) if entry["before"] or entry["after"]
    ]
    parts.sort(key=lambda p: -sum((p[k] or {}).get("times", 0) for k in ("before", "after")))
    missed = [
        {"game_id": game, "ply": ply, "idea": ideas.IDEAS[idea].name if idea else None}
        for _, game, facts in reversed(after) for ply, idea in reversed(facts["missed"])
    ]
    return {"ideas": parts, "examples": missed[:EXAMPLES]}


__all__ = ["SKILLS", "practised", "read", "read_games", "report"]
