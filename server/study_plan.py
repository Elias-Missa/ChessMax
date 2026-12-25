"""The study plan: what to do, for how long, and what it is plausibly worth.

Every other Insights surface answers "what happened". This one answers "what do
I do on Tuesday". Building it is pure over a computed metrics blob; saving one
and ticking sessions off lives in ``server/study_progress.py``.

**Three kinds of block.** *Facts*: positions you got wrong and games you lost are
worth going over whatever the statistics say, so those two blocks need no
evidence level. *Findings*: a claim about how you play comes from
``server/findings.py``, the same ranked list the verdict and the leak board
read, and only a ``clear`` one earns extra time. A ``maybe`` goes to
``watching`` with the number of games that would settle it. *The base*:
openings, puzzles and endgames are in every plan, because nobody improves on
repairs alone. Without a clear finding their block makes no claim; it says what
happened in these games and gets the time that cost earns.

**Sessions are short, and mixed.** Things to remember (openings, tactics, your
own mistakes) are cut small and spread over the week; an endgame or a
calculation needs a longer sitting. ``program`` names the exact drill for every
session of every week, and the daily check-in hands them out one at a time.

**Hours are a budget, not a wish list.** Blocks share the week in proportion to
what they cost the player; what does not fit is dropped.

**The player has the last word.** ``focus`` turns any part up, down or off
(``FOCUS``), after the split above is made. The clock starts switched off: its
rules stay, and its hours go to tactics until the player turns it on.

**The gain is a range.** Its low end counts only clear findings at the smallest
cost their interval allows. Its high end counts every block, capped by what was
measurably given away and by how fast anybody improves. How much an hour of
study recovers is an assumption (see the effort model), and the payload says so.

**Every block names the number it is meant to move** (``target``), so the next
report can say whether it did.

Voice follows ``insights_narrative``: none of ``BANNED_JARGON`` here.
"""

from __future__ import annotations

import math
from collections import defaultdict
from statistics import median
from typing import Any
from urllib.parse import urlencode

from server.findings import by_id, leaks, tactic_label
from core.endgame import CLOCK_CHOICES
from server.insights_pro import rating_difference

PLAN_SCHEMA = "plan-4"

DEFAULT_HOURS_PER_WEEK = 5.0
DEFAULT_WEEKS = 4
MIN_HOURS_PER_WEEK = 1.0
MAX_HOURS_PER_WEEK = 20.0
MIN_WEEKS = 1
MAX_WEEKS = 12

#: Minimum games in the run before a plan is worth building at all.
MIN_GAMES = 6
#: Blocks below this many hours a week are dropped, not shown as a token.
MIN_BLOCK_HOURS = 0.5
#: Nothing gets more than this share of the week, unless there is little else.
MAX_BLOCK_SHARE = 0.45
#: In every plan, with or without a finding about it.
BASE = ("openings", "tactics", "endgames")
#: The least of the week each of them gets. PLACEHOLDER: enough to come back most
#: days, and it leaves more than half the week for what the games ask for.
BASE_SHARE = 0.15
#: Games with an endgame in them before endgames join the base.
MIN_ENDGAMES = 3

#: The longest piece of one block in a session, in minutes. Memory work sticks
#: when it is short and frequent. PLACEHOLDER, as is the session length.
CHUNK_MINUTES = {"openings": 10, "tactics": 15, "mistakes": 15, "clock": 15}
DEFAULT_CHUNK_MINUTES = 30
SESSION_HOURS = 0.75
MIN_SESSIONS, MAX_SESSIONS = 2, 6

# ── The effort model ─────────────────────────────────────────────────────────
#
# PLACEHOLDERS. Nothing here is fitted: there is no dataset of "player did N
# hours of rook endings, gained M points". ``ceiling`` is the most of a measured
# leak that focused work can close, ``half_hours`` the hours to reach half of
# that. Recovery is ``ceiling * h / (h + half_hours)``, so doubling the hours
# never doubles the gain. The ordering is the actual claim: learning a line you
# already reach is fast, calculating better is slow. Saved plans record hours
# and outcome, which is what a fit would need.
STUDY_MODEL: dict[str, dict[str, float]] = {
    "openings": {"ceiling": 0.55, "half_hours": 5.0},
    "losses": {"ceiling": 0.25, "half_hours": 8.0},
    "tactics": {"ceiling": 0.45, "half_hours": 8.0},
    "mistakes": {"ceiling": 0.40, "half_hours": 6.0},
    "endgames": {"ceiling": 0.45, "half_hours": 10.0},
    "middlegame": {"ceiling": 0.35, "half_hours": 12.0},
    "calculation": {"ceiling": 0.35, "half_hours": 14.0},
    "clock": {"ceiling": 0.50, "half_hours": 6.0},
}

#: What the player can set for each part, and what it does to the hours.
#: PLACEHOLDER factors: one step has to be felt, and none may empty the week.
FOCUS = {"off": 0.0, "less": 0.5, "normal": 1.0, "more": 2.0}
#: Drills on a running clock are asked for, not given. The rules cost nothing
#: and stay, and the time goes to what the clock is short for.
DEFAULT_FOCUS = {"clock": "off"}
HOURS_GO_TO = {"clock": "tactics"}
MIX_NAMES = {
    "openings": "Openings", "tactics": "Tactics", "calculation": "Calculation",
    "endgames": "Endgames", "clock": "Drills on the clock", "middlegame": "Middlegame",
    "mistakes": "Your mistakes", "losses": "Your lost games",
}

#: Positions a set of the player's own needs before it is a drill.
MIN_OWN_SET = 3

#: Habits cost no study time — they are rules applied while playing. The clock is
#: one only when there is nothing to drill (see ``_clock_drills``). They are
#: modelled on weeks rather than hours, because what they need is repetition
#: until automatic, and they reach their ceiling at about a month.
HABIT_MODEL: dict[str, float] = {
    "blunders": 0.35,
    "clock": 0.50,
    "mental": 0.60,
}
HABIT_WEEKS_TO_STICK = 4.0

# ── The pace bound ───────────────────────────────────────────────────────────
#
# The recoverable pool answers "how much did you throw away", which on a bad
# window is enormous — a run of 24 games with a blunder in most of them says
# nearly 200 rating points are on the table. That is true and it is not a
# four-week forecast. Nobody absorbs 200 points in a month, and a plan that
# promises it is worthless however good its arithmetic.
#
# So the projection carries a second cap: rating points per week a player can
# plausibly convert. It decays with rating (the same work buys less higher up)
# and scales with the hours actually committed. PLACEHOLDER, like the effort
# model — it is a sanity bound, not a measurement, and the payload says when it
# is the binding constraint so the UI can show the larger pool separately.
WEEKLY_GAIN_AT_1200 = 22.0
PACE_REFERENCE_RATING = 1200.0
PACE_FLOOR_RATING = 800.0
#: Hours a week the pace bound treats as full effort.
PACE_FULL_EFFORT_HOURS = 5.0


def _pace_ceiling(rating: float | None, weeks: int, total_hours: float) -> float:
    """Rating points this plan could plausibly deliver in the time given."""

    base = float(rating or PACE_REFERENCE_RATING)
    scale = (PACE_REFERENCE_RATING / max(PACE_FLOOR_RATING, base)) ** 1.5
    effort = min(1.0, (total_hours / max(1.0, weeks * PACE_FULL_EFFORT_HOURS)) ** 0.5)
    return WEEKLY_GAIN_AT_1200 * scale * weeks * max(0.35, effort)


#: Which block a finding belongs to, by the part of its id before the colon.
#: ``phase:*`` is split by phase below.
BLOCK_OF = {
    "phase:opening": "openings", "opening": "openings", "color": "openings",
    "tactic": "tactics", "tactics": "tactics",
    "phase:endgame": "endgames", "ending": "endgames", "conversion": "endgames",
    "quiet": "middlegame", "phase:middlegame": "middlegame", "centre": "middlegame", "window": "middlegame",
    "piece": "middlegame", "captures": "middlegame", "backward": "middlegame",
    "punish": "calculation", "critical": "calculation",
    "blunders": "blunders",
    "clock": "clock", "rushed": "clock", "time_allocation": "clock",
    "tilt": "mental", "late_session": "mental", "daypart": "mental",
}
CHAPTERS = {
    "mistakes": "Your own games", "losses": "Your own games", "openings": "Openings",
    "tactics": "Tactics", "middlegame": "Middlegame", "endgames": "Endgames",
    "calculation": "Calculation", "blunders": "Blunder-proofing", "clock": "The clock",
    "mental": "Habits",
}
HABITS = frozenset(HABIT_MODEL)

#: Our tactic tags in the words the puzzle set uses, for the drill links.
PUZZLE_THEMES = {
    "fork": "fork", "pin": "pin", "skewer": "skewer", "deflection": "deflection",
    "discovered_attack": "discoveredAttack", "back_rank": "backRankMate",
    "overloaded_defender": "deflection", "zwischenzug": "intermezzo",
    "hanging_piece": "hangingPiece", "trapped_piece": "trappedPiece",
}
#: Lost lines that get their own drill.
LINES = 2
MISTAKES_COUNTED = 40
#: Endgame types with a named study in the arena.
ENDING_STUDY = {"rook": "lucena", "pawn": "opposition", "minor": "wrong_bishop"}


def clean_focus(raw: Any) -> dict[str, str]:
    """Every part with its setting, from whatever was stored or sent."""

    raw = raw if isinstance(raw, dict) else {}
    return {
        k: raw[k] if raw.get(k) in FOCUS else DEFAULT_FOCUS.get(k, "normal") for k in STUDY_MODEL
    }


def _link(path: str, **query: Any) -> str:
    return f"{path}?{urlencode({k: v for k, v in query.items() if v})}"


def block_of(finding: dict[str, Any]) -> str | None:
    kind, evidence = finding["id"].split(":", 1)[0], finding["evidence"]
    if evidence.get("clock_only"):
        return "clock"
    if evidence.get("opening_fine"):
        # They come out of it well, so more opening moves would not help.
        return "middlegame"
    return BLOCK_OF.get(finding["id"]) or BLOCK_OF.get(kind)


# ── Small helpers ────────────────────────────────────────────────────────────


def _num(value: Any) -> float | None:
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else many or word + 's'}"


def _round_quarter(hours: float) -> float:
    return round(hours * 4) / 4


def _minutes(hours: float) -> int:
    return int(round(hours * 60))


def _study_recovery(block_id: str, hours: float) -> float:
    model = STUDY_MODEL.get(block_id)
    if not model or hours <= 0:
        return 0.0
    return model["ceiling"] * hours / (hours + model["half_hours"])


def _habit_recovery(block_id: str, weeks: int) -> float:
    ceiling = HABIT_MODEL.get(block_id)
    if ceiling is None:
        return 0.0
    return ceiling * min(1.0, weeks / HABIT_WEEKS_TO_STICK)


def _drill(
    kind: str,
    label: str,
    detail: str,
    *,
    minutes: int | None = None,
    route: str | None = None,
    game_id: str | None = None,
    ply: int | None = None,
    count: int | None = None,
) -> dict[str, Any]:
    """One thing to do. ``review`` opens a game at a ply, ``trainer`` opens an
    app route; ``study`` and ``rule`` are done away from a button."""

    return {
        "kind": kind, "label": label, "detail": detail, "minutes": minutes,
        "route": route, "game_id": game_id, "ply": ply, "count": count,
    }


def _block(
    block_id: str,
    *,
    title: str,
    why: str,
    impact: float,
    impact_low: float,
    drills: list[dict[str, Any]],
    target: dict[str, Any],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    return {
        "id": block_id,
        "kind": "habit" if block_id in HABITS and not any(d["kind"] == "trainer" for d in drills)
        else "study",
        "chapter": CHAPTERS[block_id],
        "title": title,
        "why": why,
        "impact": round(max(0.0, impact), 2),
        "impact_low": round(max(0.0, impact_low), 2),
        "drills": drills,
        "target": target,
        "measure": target["text"],
        "evidence": evidence,
        # Filled in by the allocator once the budget is known.
        "hours_per_week": 0.0,
        "hours_total": 0.0,
        "recovery": 0.0,
        "rating_gain": None,
    }


def _review_drills(
    spots: list[dict[str, Any]], detail: Any, *, limit: int = 3, minutes: int = 10
) -> list[dict[str, Any]]:
    """Hand-offs into Game Review on the exact move. One per game: two flagged
    moves from one game are one thing to sit down and do."""

    drills, seen = [], set()
    for spot in spots:
        game_id, ply = spot.get("game_id"), spot.get("ply")
        if not game_id or not ply or game_id in seen:
            continue
        seen.add(game_id)
        drills.append(_drill(
            "review",
            f"vs {spot.get('opponent') or 'your opponent'}, move {(int(ply) + 1) // 2}",
            detail(spot) if callable(detail) else detail,
            minutes=minutes, game_id=game_id, ply=int(ply),
        ))
        if len(drills) == limit:
            break
    return drills


# ── What the next report is compared on ──────────────────────────────────────


def target_value(metrics: dict[str, Any], key: str) -> float | None:
    """The number a target tracks, read from any report."""

    headline = (metrics.get("pro") or {}).get("headline") or {}
    if key.startswith("finding:"):
        found = by_id((metrics.get("pro") or {}).get("findings") or [], key[8:])
        return _num(found["value"]) if found else None
    if key == "blunders_per_100":
        return _num((headline.get("error_rates") or {}).get("blunders_per_100"))
    if key.startswith("given:"):
        # Points given away in one part of the game, or for one reason.
        _, cut, part = key.split(":")
        cuts = ((metrics.get("games_view") or {}).get("free_points") or {}).get("cuts") or []
        parts = next((c["parts"] for c in cuts if c["id"] == cut), None)
        if not parts:
            return None
        return next((_num(p.get("per_game")) for p in parts if p["id"] == part), 0.0)
    if key == "loss_per_game":
        return _num((headline.get("loss") or {}).get("total_per_game"))
    return None


def _goal_text(start: float, goal: float, unit: str) -> str:
    if unit == "score":
        return f"From {start * 100:.0f}% to {goal * 100:.0f}% in the next report."
    return f"From {start:.1f} to {goal:.1f} {unit} in the next report."


def _finding_target(finding: dict[str, Any]) -> dict[str, Any]:
    """Halfway from where the player is to where their other play says."""

    value, baseline = float(finding["value"]), float(finding["baseline"])
    goal = round((value + baseline) / 2, 4)
    unit = finding["unit"]
    return {
        "key": f"finding:{finding['id']}", "unit": unit, "better": finding["better"],
        "start": value, "goal": goal,
        "text": _goal_text(value, goal, unit),
    }


def _metric_target(
    metrics: dict[str, Any], key: str, unit: str, share: float
) -> dict[str, Any]:
    start = target_value(metrics, key)
    if start is None:
        return {
            "key": key, "unit": unit, "better": "lower", "start": None, "goal": None,
            "text": "Get each of them right twice, a few days apart.",
        }
    goal = round(start * share, 2)
    return {
        "key": key, "unit": unit, "better": "lower", "start": start, "goal": goal,
        "text": _goal_text(start, goal, unit),
    }


# ── Blocks from facts ────────────────────────────────────────────────────────


def _mistakes_block(metrics: dict[str, Any], games: int) -> dict[str, Any] | None:
    """The positions themselves, the repeated ones first."""

    items = [
        i for i in (metrics.get("practice_flags") or {}).get("items") or [] if i.get("fen")
    ]
    repeats = (metrics.get("games_view") or {}).get("repeats") or []
    if len(items) < 4 and not repeats:
        return None
    why = (
        f"{_plural(len(items), 'position')} from your own games where a clearly better move "
        "was on the board."
    )
    if repeats:
        why += (
            f" {_plural(len(repeats), 'position')} came up more than once and went wrong each "
            "time, so start there."
        )
    drills = [_drill(
        "trainer", f"Work the set: {_plural(len(items), 'position')}",
        "What you miss comes back in a few minutes, then after a few days.",
        minutes=30, route="/training/mistakes", count=len(items),
    )] if items else []
    drills += _review_drills(
        repeats,
        lambda r: f"You reached this position {r['times']} times and played "
        f"{' and '.join(r['played'])}.",
    )
    drills += _review_drills(
        [i for i in items if i.get("game_id") not in {d["game_id"] for d in drills}],
        lambda i: f"You played {i.get('san') or 'another move'} here.",
        limit=max(0, 3 - (len(drills) - bool(items))) or 1,
    )
    # The costliest ones, about what a week of this gets through. All of them
    # would count again what the other blocks are for.
    cost = sum(float(i.get("delta_w") or 0) for i in items[:MISTAKES_COUNTED]) / games
    return _block(
        "mistakes", title="Drill the misses from your own games first", why=why,
        impact=cost, impact_low=0.0, drills=drills,
        target=_metric_target(metrics, "blunders_per_100", "blunders per 100 moves", 0.8),
        evidence={
            "positions": len(items), "repeated": len(repeats),
            "blunders_per_100": target_value(metrics, "blunders_per_100"),
        },
    )


def _losses_block(metrics: dict[str, Any], games: int) -> dict[str, Any] | None:
    """Every loss, opened at the move that started it."""

    slips = (metrics.get("games_view") or {}).get("first_slips") or {}
    rows = slips.get("games") or []
    if len(rows) < 2:
        return None
    middle = slips.get("median_move")
    losses = int(slips.get("losses") or 0)
    found = int(slips.get("found") or len(rows))
    which = f"all {losses}" if found == losses else f"{found} of your {losses}"
    why = f"In {which} losses, one move started the slide."
    if middle:
        why += f" Half of them came by move {math.ceil(middle)}."
    phases = sorted((slips.get("by_phase") or {}).items(), key=lambda kv: -kv[1])
    return _block(
        "losses", title="Go back to where each loss began", why=why,
        impact=sum(float(r["cost"]) for r in rows) / games, impact_low=0.0,
        drills=_review_drills(
            sorted(rows, key=lambda r: -float(r["cost"])),
            lambda r: f"You played {r['san']}. Find something better before you look.",
            limit=5, minutes=15,
        ),
        target=_metric_target(
            metrics, "loss_per_game", "points of winning chances given away a game", 0.9
        ),
        evidence={
            "losses": slips.get("losses"), "found": found, "median_move": middle,
            "by_phase": [{"phase": p, "n": n} for p, n in phases],
        },
    )


# ── The base: openings, puzzles and endgames in every plan ───────────────────

_BASE_PART = {
    "openings": ("phase", "opening", "in the opening"),
    "tactics": ("moment", "tactic", "by missing tactics"),
    "endgames": ("phase", "endgame", "in endgames"),
}


def _base_block(block_id: str, metrics: dict[str, Any]) -> dict[str, Any] | None:
    cut, part, words = _BASE_PART[block_id]
    key = f"given:{cut}:{part}"
    cost = target_value(metrics, key)
    facts = metrics.get("game_explorer") or []
    view = metrics.get("games_view") or {}
    evidence: dict[str, Any] = {"given_away": cost}
    if block_id == "openings":
        title = "Know your first moves"
        gap = view.get("repertoire") or {}
        if gap.get("games_reached"):
            why = (
                f"You left the moves you saved in {gap['games_left']} of {gap['games_reached']} "
                "games. A few minutes every session keeps them in memory."
            )
            evidence |= {"left": gap["games_left"], "reached": gap["games_reached"]}
        else:
            why = (
                "You have no saved moves that these games reached. Save one answer to every "
                "common reply, then a few minutes every session keeps them in memory."
            )
    elif block_id == "tactics":
        title = "Puzzles, a little every session"
        tags = [t for t in (metrics.get("missed_tactics") or {}).get("tags") or [] if t.get("n")]
        why = "Short and often is what makes patterns stick."
        you = (view.get("tactics") or {}).get("you") or {}
        if you.get("allowed") or you.get("missed"):
            why += (
                f" In these games you let a tactic happen {_plural(you['allowed'], 'time')} and "
                f"missed your own {_plural(you['missed'], 'time')}."
            )
        if tags:
            why += f" With a clear name, {tactic_label(str(tags[0]['tag']))} came up most."
            evidence["missed"] = tags[0]["n"]
    else:
        reached = [f for f in facts if f.get("endgame_type")]
        if len(reached) < MIN_ENDGAMES:
            return None
        title = "Endgames against an opponent"
        lost = sum(f.get("points") == 0.0 for f in reached)
        why = (
            f"{len(reached)} of your {len(facts)} games reached an endgame and you lost {lost} "
            "of those."
        )
        evidence |= {"reached": len(reached), "lost": lost}
    drills = _base_drills(block_id, metrics)
    return _block(
        block_id, title=title, why=why, impact=cost or 0.0, impact_low=0.0, drills=drills,
        target=_metric_target(
            metrics, key, f"points of winning chances given away a game {words}", 0.7
        ) if cost else {
            "key": key, "unit": "points", "better": "lower", "start": None, "goal": None,
            "text": "Keep it up: you gave nothing away here in this report.",
        },
        evidence=evidence,
    )


def _base_drills(block_id: str, metrics: dict[str, Any]) -> list[dict[str, Any]]:
    if block_id == "openings":
        out = _opening_drills([], metrics)
        if not ((metrics.get("games_view") or {}).get("repertoire") or {}).get("games_reached"):
            # Nothing saved, so there is nothing to check the games against yet.
            build = _drill(
                "trainer", "Build your repertoire",
                "The gaps your opponents reach most often come first.",
                minutes=15, route="/openings/build",
            )
            out = [build if d["route"] == "/openings/games" else d for d in out]
        return out
    if block_id == "tactics":
        tags = [str(t["tag"]) for t in (metrics.get("missed_tactics") or {}).get("tags") or [] if t.get("n")]
        own = own_tactic_drills(metrics)
        return [safe_drill()] + own[:1] + [_drill(
            "trainer", "Mixed puzzles",
            "Not knowing which tactic it is, or whether there is one, is the exercise.",
            minutes=15, route="/puzzles",
        )] + own[1:] + [
            _drill(
                "trainer", f"Puzzles on {tactic_label(tag)} only",
                "Short and often beats long and rare for patterns.",
                minutes=15, route=_link("/puzzles", theme=PUZZLE_THEMES[tag]),
            )
            for tag in tags[:2] if tag in PUZZLE_THEMES
        ]
    return _endgame_drills([], metrics)


# ── Blocks from findings ─────────────────────────────────────────────────────


def _finding_block(
    block_id: str, found: list[dict[str, Any]], metrics: dict[str, Any]
) -> dict[str, Any]:
    lead = found[0]
    why = lead["detail"]
    if len(found) > 1:
        others = "; ".join(f["title"][0].lower() + f["title"][1:] for f in found[1:3])
        why += f" Related: {others}."
    return _block(
        block_id, title=lead["title"], why=why,
        # Findings in one block describe the same losses from several sides, so
        # the block costs what the largest of them costs, not their sum.
        impact=max(float(f["impact_win_pct_per_game"]) for f in found),
        impact_low=max(float(f.get("cost_at_least") or 0.0) for f in found),
        drills=_DRILLS[block_id](found, metrics),
        target=_finding_target(lead),
        evidence={"findings": [
            {
                k: f[k] for k in (
                    "id", "title", "value", "baseline", "unit", "better", "n", "n_unit", "level",
                )
            }
            for f in found
        ]},
    )


def _facts(metrics: dict[str, Any], test: Any) -> list[dict[str, Any]]:
    """Lost games of one kind, as spots a review can open."""

    out = []
    for fact in metrics.get("game_explorer") or []:
        if fact.get("points") != 0.0 or not test(fact):
            continue
        out.append({
            "game_id": fact.get("game_id"), "opponent": fact.get("opponent"),
            "ply": fact.get("slide_ply") or (fact.get("biggest_miss") or {}).get("ply"),
        })
    return out


def same_opening(fact: dict[str, Any], evidence: dict[str, Any]) -> bool:
    """Whether a game is one of those an opening or colour finding is about."""

    name = fact.get("opening_family" if evidence.get("whole") else "opening_name")
    return fact.get("user_color") == evidence.get("color") and evidence.get("opening") in (None, name)


def line_drills(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The exact lines that keep losing, opened at the move to choose."""

    out, used = [], []
    for row in rows:
        choose, line = row.get("choose"), row["line"]
        # One line further down the same road is the same lesson.
        if not choose or any(a[:len(b)] == b for u in used for a, b in ((choose, u), (u, choose))):
            continue
        used.append(choose)
        opening = row.get("family") or row["opening"]
        before = _moves_text(line[:len(choose)])
        out.append(_drill(
            "trainer",
            f"Another move than {_last_move(line)} in the {opening}" if len(choose) < len(line)
            else f"Your move after {_last_move(line)} in the {opening}",
            f"You lost {row['losses']} of the {row['n']} games that went {_moves_text(line)}. "
            f"Choose what to play after {before} and save it.",
            minutes=10, route=_link("/openings/build", color=row["user_color"], line=",".join(choose)),
        ))
    return out


def _last_move(line: list[str]) -> str:
    return f"{(len(line) + 1) // 2}{'.' if len(line) % 2 else '...'}{line[-1]}"


def _moves_text(line: list[str]) -> str:
    return " ".join(f"{i // 2 + 1}.{san}" if i % 2 == 0 else san for i, san in enumerate(line))


def _opening_drills(found: list[dict[str, Any]], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    out = line_drills((metrics.get("games_view") or {}).get("recurring") or [])[:LINES]
    for finding in found[:2]:
        name = finding["evidence"].get("opening")
        if name is None:
            continue
        out += _review_drills(
            _facts(metrics, lambda f, e=finding["evidence"]: same_opening(f, e)),
            f"A loss in the {name}, opened where it turned.", limit=2,
        )
    out.append(_drill(
        "trainer", "Choose your move where it goes wrong",
        "Openings lists where your own games left your repertoire. Save one move for each "
        "and it joins your practice.",
        minutes=20, route="/openings/games",
    ))
    out.append(_drill(
        "trainer", "Drill your repertoire", "What you miss comes back sooner.",
        minutes=15, route="/openings/practice",
    ))
    return out


def own_tactic_drills(metrics: dict[str, Any]) -> list[dict[str, Any]]:
    """The player's own tactics as drills, the larger set first."""

    items = (metrics.get("practice_flags") or {}).get("items") or []
    count = {k: sum(i.get("tactic") == k for i in items) for k in ("allowed", "missed")}
    words = {
        "allowed": (
            "What are they threatening?",
            "a tactic got through. Find it for your opponent, then play a move that stops it.",
        ),
        "missed": ("Tactics you missed", "a win of material or mate was there. Find it this time."),
    }
    return [
        _drill(
            "trainer", words[k][0],
            f"{_plural(count[k], 'position')} from your games where {words[k][1]}",
            minutes=15, route=_link("/training/mistakes", tactics=k), count=count[k],
        )
        for k in sorted(count, key=lambda k: -count[k]) if count[k] >= MIN_OWN_SET
    ]


def safe_drill() -> dict[str, Any]:
    return _drill(
        "trainer", "Is this safe?",
        "A move from your games. Say whether it loses something, and show why. "
        "It is the check to make before every move.",
        minutes=10, route="/training/safe",
    )


def _tactic_drills(found: list[dict[str, Any]], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    own = own_tactic_drills(metrics)
    out = [safe_drill(), *own]
    items = (metrics.get("practice_flags") or {}).get("items") or []
    for finding in found[:3]:
        if finding["id"] == "tactics":
            out.append(_drill(
                "trainer", "Mixed puzzles",
                "Not knowing which tactic it is, or whether there is one, is the exercise.",
                minutes=15, route="/puzzles",
            ))
            continue
        tag = finding["id"].split(":", 1)[1]
        theme = PUZZLE_THEMES.get(tag)
        if theme:
            out.append(_drill(
                "trainer", f"Puzzles on {tactic_label(tag)} only",
                "Short and often beats long and rare for patterns.",
                minutes=15, route=_link("/puzzles", theme=theme),
            ))
        out += _review_drills(
            [i for i in items if tag in (i.get("tags") or [])],
            f"One of the {tactic_label(tag)} you missed.", limit=2, minutes=8,
        )
    # Two motifs can share a move; a game is still only listed once.
    seen: set[Any] = set()
    return [
        d for d in out
        if d["kind"] != "review" or not (d["game_id"] in seen or seen.add(d["game_id"]))
    ]


def _endgame_drills(found: list[dict[str, Any]], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    out, kinds = [], []
    for finding in found:
        kind = finding["evidence"].get("endgame_type")
        if finding["id"] == "conversion":
            out.append(_drill(
                "trainer", "Convert won endgames",
                "The arena deals winning positions against an opponent a level above yours.",
                minutes=20, route=_link("/training/endgame", bucket="winning"),
            ))
        elif kind:
            kinds.append(kind)
            if kind in ENDING_STUDY:
                out.append(_drill(
                    "trainer", "Play the textbook position first",
                    "The one with a known result, until you can do it without thinking.",
                    minutes=15, route=_link("/training/endgame", study=ENDING_STUDY[kind]),
                ))
    out.append(_drill(
        "trainer", "Endgames against an opponent at your level",
        "Mined from real games, yours included.", minutes=20, route="/training/endgame",
    ))
    return out + _review_drills(
        _facts(metrics, lambda f: (
            f.get("endgame_type") in kinds if kinds else f.get("endgame_type") is not None
        )),
        "Lost in the endgame, opened where it turned.", limit=2,
    )


def _middlegame_drills(
    found: list[dict[str, Any]], metrics: dict[str, Any]
) -> list[dict[str, Any]]:
    centres = [f["evidence"]["centre"] for f in found if f["evidence"].get("centre")]
    openings = [f["evidence"] for f in found if f["evidence"].get("color")]

    def about(fact: dict[str, Any]) -> bool:
        return not (centres or openings) or fact.get("centre") in centres or any(
            same_opening(fact, e) for e in openings
        )

    return _review_drills(
        _facts(metrics, about),
        "Stop before the move that turned it and write down a plan.", minutes=15,
    ) + [_drill(
        "trainer", "Plans for your pawn structures",
        "What to do in the middlegames your openings lead to, and master games to guess along with.",
        minutes=15, route="/training/plans",
    ), _drill(
        "trainer", "Hold a level position",
        "Eval Hold gives you quiet positions with nothing forced in them.",
        minutes=20, route="/training/eval-hold",
    )]


def _calculation_drills(
    found: list[dict[str, Any]], metrics: dict[str, Any]
) -> list[dict[str, Any]]:
    chances = ((metrics.get("games_view") or {}).get("missed_chances") or {}).get("examples") or []
    return [_drill(
        "trainer", "Forced Lines",
        "Calculate to the end of the line before you move.", minutes=20,
        route="/training/forced",
    )] + _review_drills(
        chances, lambda c: f"They had just played {c['their_move']}, a mistake. What does it allow?",
    )


def _blunder_drills(found: list[dict[str, Any]], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        _drill(
            "rule", "Before every move: what did their last move attack?",
            "Not what you want to do. What changed.",
        ),
        _drill(
            "rule", "Then look at their checks and captures after your move",
            "One look for each, every move, also when the move seems obvious.",
        ),
    ]


def clock_text(seconds: float) -> str:
    return f"{int(seconds) // 60}:{int(seconds) % 60:02d}"


def drill_clock(metrics: dict[str, Any]) -> int:
    """Seconds for a drill on the clock: about a fifth of the usual starting time,
    so it begins calm and ends in time trouble. PLACEHOLDER."""

    usual = [f["starting_time"] for f in metrics.get("game_explorer") or [] if f.get("starting_time")]
    wanted = median(usual) / 5 if usual else 120
    return min(CLOCK_CHOICES, key=lambda s: abs(s - wanted))


def _clock_drills(found: list[dict[str, Any]], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    use = (metrics.get("games_view") or {}).get("time_use") or {}
    slow, fast = use.get("too_slow") or {}, use.get("too_fast") or {}
    race = ((metrics.get("games_view") or {}).get("clock_race") or {}).get("at") or []
    out = []
    # Quick moves need the opposite of a clock running down.
    if any(f["id"] != "rushed" and f["id"] != "time_allocation" for f in found):
        seconds = drill_clock(metrics)
        out.append(_drill(
            "trainer", f"Convert won endgames with {clock_text(seconds)} on your clock",
            "Your clock runs, your opponent's does not. Run out and it is a loss.",
            minutes=15, route=_link("/training/endgame", bucket="winning", clock=seconds),
        ))
    # The first point where the player is a tenth behind: late enough to matter,
    # early enough to still do something about it.
    behind = next((r for r in race if r["you"] < 0.9 * r["they"]), None)
    if behind:
        out.append(_drill(
            "rule", f"Look at your clock at move {behind['move']}: have {clock_text(behind['they'])} left",
            f"That is what your opponents have. You usually have {clock_text(behind['you'])}.",
        ))
    if slow.get("n"):
        out.append(_drill(
            "rule", "Do not think long over a quiet move",
            f"{_plural(int(slow['n']), 'time')} you took over three times your usual pace in a "
            f"calm position, {round(slow['seconds'] / 60)} minutes in all.",
        ))
    out.append(_drill(
        "rule", "Spend time where something can be taken or checked",
        f"{_plural(int(fast['n']), 'mistake')} came from moves played in under half your usual "
        "time." if fast.get("n") else "Those are the positions where a minute pays.",
    ))
    return out + _review_drills(
        fast.get("examples") or [], lambda r: f"Played in {r['seconds']:.0f} seconds.",
    )


def _mental_drills(found: list[dict[str, Any]], metrics: dict[str, Any]) -> list[dict[str, Any]]:
    rules = {
        "tilt": ("After a loss, take a break before the next game", "Ten minutes is enough."),
        "late_session": ("Stop after two rated games", "Do puzzles instead if you want more."),
    }
    out = []
    for finding in found:
        rule = rules.get(finding["id"])
        if rule is None:
            part = finding["evidence"].get("daypart")
            at = "at night" if part == "night" else f"in the {part}"
            rule = (f"Play rated games at another time than {at}", "Keep that slot for study.")
        out.append(_drill("rule", *rule))
    return out


_DRILLS = {
    "openings": _opening_drills, "tactics": _tactic_drills, "endgames": _endgame_drills,
    "middlegame": _middlegame_drills, "calculation": _calculation_drills,
    "blunders": _blunder_drills, "clock": _clock_drills, "mental": _mental_drills,
}


def drills_for(
    block_id: str, found: list[dict[str, Any]], metrics: dict[str, Any]
) -> list[dict[str, Any]]:
    """What to do about these findings, all of one block."""

    return _DRILLS[block_id](found, metrics)


def _watching(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "id": f["id"], "title": f["title"], "detail": f["detail"],
            "more_games": f["more_games"],
        }
        for f in leaks(findings) if f["level"] != "clear"
    ][:4]


# ── Budget, projection, schedule ─────────────────────────────────────────────


def _without_drills(block: dict[str, Any]) -> dict[str, Any]:
    """A part the player switched off that still has rules worth keeping."""

    return {**block, "kind": "habit", "drills": [d for d in block["drills"] if d["kind"] == "rule"]}


def _allocate(
    blocks: list[dict[str, Any]], hours_per_week: float, weeks: int, focus: dict[str, str]
) -> list[dict[str, Any]]:
    """Split the weekly budget across the study blocks, then drop what doesn't fit.

    Proportional to what each block costs the player, floored so nothing appears
    as a token fifteen minutes, and capped so one block cannot eat the week. If
    the floors do not fit in the budget the lowest-impact blocks are removed
    rather than everything being shaved — a plan with four things in it that
    cannot be done is worse than a plan with two that can. What the player set
    (``focus``) is applied to that split, so one step always changes something.
    """

    every = {b["id"]: b for b in blocks if b["kind"] == "study"}
    habits = [b for b in blocks if b["kind"] != "study"]
    for b in habits:
        b["recovery"] = _habit_recovery(b["id"], weeks)
    # A rule alone is not worth what the drills were, and nobody has measured
    # what it is worth, so no gain is counted for a part that is switched off.
    habits += [
        _without_drills(b) for k, b in every.items()
        if focus[k] == "off" and any(d["kind"] == "rule" for d in b["drills"])
    ]
    on = {k for k in every if focus[k] != "off"}
    study = [b for k, b in every.items() if k in on or HOURS_GO_TO.get(k) in on]
    if not on:
        return habits

    study.sort(key=lambda b: -b["impact"])
    kept = study[: max(1, int(hours_per_week // MIN_BLOCK_HOURS))]

    cap = max(MIN_BLOCK_HOURS, hours_per_week * max(MAX_BLOCK_SHARE, 1 / len(kept)))
    # A run where nothing is measurably costly still splits the week evenly
    # rather than dividing by zero.
    weight = {b["id"]: b["impact"] for b in kept}
    if not sum(weight.values()):
        weight = {b["id"]: 1.0 for b in kept}
    span = sum(weight.values())
    hours = {b["id"]: hours_per_week * weight[b["id"]] / span for b in kept}

    floor = {
        b["id"]: max(MIN_BLOCK_HOURS, hours_per_week * BASE_SHARE if b["id"] in BASE else 0.0)
        for b in kept
    }
    if sum(floor.values()) > hours_per_week:
        floor = dict.fromkeys(floor, MIN_BLOCK_HOURS)

    # Water-fill: clamp to [floor, cap], hand the slack back to whatever is
    # still between the two bounds. Converges in a couple of passes for the
    # handful of blocks a plan ever has.
    for _ in range(6):
        clamped = {k: min(cap, max(floor[k], v)) for k, v in hours.items()}
        slack = hours_per_week - sum(clamped.values())
        free = [k for k, v in clamped.items() if floor[k] < v < cap]
        if abs(slack) < 0.01 or not free:
            hours = clamped
            break
        share = slack / len(free)
        hours = {k: (v + share if k in free else v) for k, v in clamped.items()}

    total = sum(hours.values())
    for giver, heir in HOURS_GO_TO.items():
        if giver in hours and giver not in on:
            hours[heir] = hours.get(heir, 0.0) + hours.pop(giver)
    kept = [every[k] for k in hours]
    if any(focus[k] != "normal" for k in hours):
        wanted = {k: v * FOCUS[focus[k]] for k, v in hours.items()}
        hours = {k: max(MIN_BLOCK_HOURS, total * v / sum(wanted.values())) for k, v in wanted.items()}

    rounded = {k: _round_quarter(v) for k, v in hours.items()}
    # Several blocks rounded up together would be more than the player offered.
    while sum(rounded.values()) > hours_per_week:
        spare = [k for k, v in rounded.items() if v > MIN_BLOCK_HOURS]
        if not spare:
            break
        rounded[max(spare, key=lambda k: rounded[k] - hours[k])] -= 0.25
    for b in kept:
        b["hours_per_week"] = rounded[b["id"]]
        b["hours_total"] = round(b["hours_per_week"] * weeks, 2)
        b["recovery"] = _study_recovery(b["id"], b["hours_total"])

    return [b for b in kept if b["hours_per_week"] >= MIN_BLOCK_HOURS] + habits


def _projection(
    blocks: list[dict[str, Any]], headline: dict[str, Any], weeks: int, sure_but_off: str | None
) -> dict[str, Any]:
    elo = headline.get("elo_left_on_board") or {}
    record = headline.get("record") or {}
    rating = headline.get("rating") or {}
    decided = int(record.get("decided") or 0)
    actual = _num(record.get("score_pct"))
    pool = _num(elo.get("recoverable_score"))
    games = int(elo.get("games") or 0)
    current = _num(rating.get("end")) or _num(rating.get("mean"))
    out: dict[str, Any] = {
        "rating_gain": None, "rating_gain_low": None, "rating_gain_high": None,
        "current_rating": current, "projected_rating": None,
        "ceiling": _num(elo.get("points")), "basis": elo.get("basis"),
        "limited_by": None, "weeks": weeks,
        "note": (
            "Not enough finished, rated games in this window to put a number on it. "
            "The plan still holds; the estimate needs more games."
        ),
    }
    if not decided or actual is None or pool is None or not games:
        return out

    pace = _pace_ceiling(current, weeks, sum(float(b["hours_total"]) for b in blocks))

    def points(field: str) -> tuple[float, str | None]:
        gain = sum(float(b[field]) * float(b["recovery"]) for b in blocks) / 100.0
        limit = "measured" if gain > pool / games else None
        potential = min(0.999, actual + min(gain, pool / games))
        value = max(0.0, rating_difference(potential) - rating_difference(actual))
        return (pace, "pace") if value > pace else (value, limit)

    high, limited_by = points("impact")
    low = min(high, points("impact_low")[0])
    middle = (low + high) / 2
    total = sum(float(b["impact"]) * float(b["recovery"]) for b in blocks) or 1.0
    for block in blocks:
        block["rating_gain"] = round(
            middle * float(block["impact"]) * float(block["recovery"]) / total
        )
    if sure_but_off:
        why = f"No gain is counted for {sure_but_off.lower()}, which you have switched off."
    elif low < 1:
        why = "The low end is zero because no weakness in these games is certain yet."
    else:
        why = "The low end counts only what these games show clearly."
    limits = {
        "pace": "The high end is held down by how fast players usually improve.",
        "measured": "The high end is everything you measurably gave away in these games.",
    }
    out.update({
        "rating_gain": round(middle), "rating_gain_low": round(low),
        "rating_gain_high": round(high), "pace_ceiling": round(pace),
        "limited_by": limited_by,
        "projected_rating": round(current + middle) if current is not None else None,
        "note": " ".join(filter(None, [
            f"Over {_plural(weeks, 'week')}, if you follow the plan.", why,
            limits.get(limited_by or ""),
        ])),
    })
    return out


def _schedule(blocks: list[dict[str, Any]], hours_per_week: float) -> list[dict[str, Any]]:
    """Turn weekly hours into named sessions you could actually sit down to.

    Work is cut into chunks (``CHUNK_MINUTES``) and dealt largest-first across
    the sessions, one block to a session where that is possible, so no session is
    one long grind and memory work comes back on as many days as it can.
    """

    study = [b for b in blocks if b["kind"] == "study" and b["hours_per_week"] > 0]
    if not study:
        return []
    count = max(MIN_SESSIONS, min(MAX_SESSIONS, round(hours_per_week / SESSION_HOURS)))

    chunks: list[dict[str, Any]] = []
    for b in study:
        left = _minutes(b["hours_per_week"])
        size = CHUNK_MINUTES.get(b["id"], DEFAULT_CHUNK_MINUTES)
        while left > 0:
            take = min(size, left)
            if left - take < size / 2:
                take = left
            chunks.append({"block": b["id"], "title": b["title"], "minutes": take})
            left -= take
    chunks.sort(key=lambda c: -c["minutes"])

    sessions: list[dict[str, Any]] = [
        {"label": f"Session {i + 1}", "minutes": 0, "items": []} for i in range(count)
    ]
    for chunk in chunks:
        target = min(sessions, key=lambda s: (
            any(i["block"] == chunk["block"] for i in s["items"]), s["minutes"],
        ))
        # Two chunks of one block landing in the same session are one sitting,
        # not two — listing the same title twice reads as a scheduling bug.
        same = next((i for i in target["items"] if i["block"] == chunk["block"]), None)
        if same is not None:
            same["minutes"] += chunk["minutes"]
        else:
            target["items"].append(dict(chunk))
        target["minutes"] += chunk["minutes"]
    for session in sessions:
        session["items"].sort(key=lambda i: _ORDER.index(i["block"]))
    # The week begins with what costs most, for whoever does not finish it.
    first = max(study, key=lambda b: b["impact"])["id"]
    sessions = [s for s in sessions if s["items"]]
    sessions.sort(key=lambda s: all(i["block"] != first for i in s["items"]))
    return [{**s, "label": f"Session {n}"} for n, s in enumerate(sessions, 1)]


#: Within a session: recall first, while fresh; your own games last.
_ORDER = (
    "openings", "tactics", "calculation", "endgames", "clock", "middlegame", "mistakes", "losses",
)


def program(plan: dict[str, Any]) -> list[list[list[int]]]:
    """``[week][session][item]`` -> which of that block's drills it is.

    Drills take turns from session to session, so week three is not week one
    again. A block's trainer drills come first; its games only when it has
    nothing else, because a game is looked at once.
    """

    pools = {}
    for block in plan.get("blocks") or []:
        drills = block.get("drills") or []
        kinds = "trainer" if any(d["kind"] == "trainer" for d in drills) else "review"
        pools[block["id"]] = [i for i, d in enumerate(drills) if d["kind"] == kinds]
    turn: dict[str, int] = defaultdict(int)
    weeks = []
    for _ in range(int(plan.get("weeks") or 0)):
        sessions = []
        for session in plan.get("schedule") or []:
            row = []
            for item in session["items"]:
                pool = pools.get(item["block"]) or [0]
                row.append(pool[turn[item["block"]] % len(pool)])
                turn[item["block"]] += 1
            sessions.append(row)
        weeks.append(sessions)
    return weeks


# ── Public API───────────────────────────────────────────────────────────────


def _clamp_inputs(hours_per_week: Any, weeks: Any) -> tuple[float, int]:
    hpw = _num(hours_per_week)
    hpw = DEFAULT_HOURS_PER_WEEK if hpw is None else hpw
    wks = _num(weeks)
    wks = DEFAULT_WEEKS if wks is None else wks
    return (
        min(MAX_HOURS_PER_WEEK, max(MIN_HOURS_PER_WEEK, round(hpw * 2) / 2)),
        int(min(MAX_WEEKS, max(MIN_WEEKS, round(wks)))),
    )


def build_study_plan(
    metrics: dict[str, Any] | None,
    *,
    hours_per_week: float = DEFAULT_HOURS_PER_WEEK,
    weeks: int = DEFAULT_WEEKS,
    focus: dict[str, str] | None = None,
) -> dict[str, Any]:
    """The plan. Always the same shape; ``available`` is ``False`` with a stated
    reason when the window is too thin, because an invented plan is worse than
    none."""

    hours_per_week, weeks = _clamp_inputs(hours_per_week, weeks)
    focus = clean_focus(focus)
    metrics = metrics or {}
    pro = metrics.get("pro") or {}
    games = len(metrics.get("game_explorer") or [])
    findings = pro.get("findings") or []

    base: dict[str, Any] = {
        "schema": PLAN_SCHEMA,
        "available": False,
        "reason": None,
        "hours_per_week": hours_per_week,
        "weeks": weeks,
        "total_hours": 0.0,
        "blocks": [],
        "habits": [],
        "watching": [],
        "schedule": [],
        "program": [],
        "arc": [],
        "mix": [],
        "projection": None,
        "games": games,
        "model": (
            "How much an hour of study brings back is an assumption, not a measurement. "
            "The target under each block is what tells you whether it worked."
        ),
    }
    if games < MIN_GAMES:
        base["reason"] = (
            f"A plan needs at least {MIN_GAMES} analyzed games to name anything "
            f"specific. This run has {games}."
        )
        return base
    base["watching"] = _watching(findings)

    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for finding in leaks(findings, only_clear=True):
        block_id = block_of(finding)
        if block_id is not None:
            grouped[block_id].append(finding)
    blocks = [b for b in (_mistakes_block(metrics, games), _losses_block(metrics, games)) if b]
    blocks += [_finding_block(k, found, metrics) for k, found in grouped.items()]
    blocks += [b for k in BASE if k not in grouped and (b := _base_block(k, metrics))]
    offered = {b["id"] for b in blocks if b["kind"] == "study"}
    sure_but_off = next((
        MIX_NAMES[b["id"]] for b in blocks
        if b["id"] in offered and focus[b["id"]] == "off" and b["impact_low"]
    ), None)
    blocks = _allocate(blocks, hours_per_week, weeks, focus)
    hours = {b["id"]: b["hours_per_week"] for b in blocks if b["kind"] == "study"}
    base["mix"] = [
        {"id": k, "name": name, "focus": focus[k], "hours_per_week": hours.get(k, 0.0)}
        for k, name in MIX_NAMES.items() if k in offered
    ]
    if not hours:
        base["reason"] = "Every part is switched off. Turn at least one on."
        return base
    blocks.sort(key=lambda b: (b["kind"] != "study", -b["impact"]))
    projection = _projection(blocks, pro.get("headline") or {}, weeks, sure_but_off)
    for i, b in enumerate(blocks):
        b["priority"] = i + 1
    study = [b for b in blocks if b["kind"] == "study"]
    habits = [b for b in blocks if b["kind"] != "study"]

    base.update({
        "available": True,
        "blocks": study,
        "habits": habits,
        "schedule": _schedule(blocks, hours_per_week),
        "arc": _arc(study, habits, weeks),
        "projection": projection,
        "total_hours": round(sum(b["hours_per_week"] for b in study) * weeks, 2),
    })
    base["program"] = program(base)
    return base


def _arc(
    study: list[dict[str, Any]],
    habits: list[dict[str, Any]],
    weeks: int,
) -> list[dict[str, Any]]:
    """One line per week: what leads, and what is being checked at the end of it.

    The lead rotates through the study blocks so a four-week plan is not four
    identical weeks, and week one always leads with the biggest item — the point
    at which people are most likely to still be doing this.
    """

    if not study:
        return []
    out = []
    for i in range(weeks):
        lead = study[i % len(study)]
        habit = habits[i % len(habits)] if habits else None
        # "The clock" would otherwise read "with the the clock rule".
        habit_name = (
            habit["chapter"].lower().removeprefix("the ").strip() if habit else ""
        )
        out.append({
            "week": i + 1,
            "lead": lead["id"],
            "title": lead["title"],
            "focus": (
                f"{lead['chapter']} leads the week"
                + (f", with the {habit_name} rule running underneath" if habit else "")
                + "."
            ),
            "checkpoint": lead["measure"],
        })
    return out


def plan_strings(plan: dict[str, Any] | None) -> list[str]:
    """Every string a player reads: the input to the jargon guard."""

    plan = plan or {}
    out = [plan.get("reason"), plan.get("model"), (plan.get("projection") or {}).get("note")]
    for block in (plan.get("blocks") or []) + (plan.get("habits") or []):
        out += [block.get(k) for k in ("title", "why", "measure", "chapter")]
        out += [d.get(k) for d in block.get("drills") or [] for k in ("label", "detail")]
    for week in plan.get("arc") or []:
        out += [week.get(k) for k in ("title", "focus", "checkpoint")]
    out += [part.get("name") for part in plan.get("mix") or []]
    for item in plan.get("watching") or []:
        out += [item.get("title"), item.get("detail")]
    return [s for s in out if isinstance(s, str) and s]


def ensure_study_plan(metrics: dict[str, Any] | None) -> dict[str, Any] | None:
    """Attach a default-shaped plan to a metrics blob that predates it.

    Same contract as ``insights_narrative.ensure_narrative``: pure over stored
    metrics, so an old run gains the tab on read without a rebuild.
    """

    if not isinstance(metrics, dict):
        return metrics
    plan = metrics.get("study_plan")
    if isinstance(plan, dict) and plan.get("schema") == PLAN_SCHEMA:
        return metrics
    metrics["study_plan"] = build_study_plan(metrics)
    return metrics
