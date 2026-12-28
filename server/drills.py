"""What to do about a finding: exercises, positions and rules, each with its link.

Pure over a computed report. A drill answers "what would help with this"; which
one to do today is decided in one place only, ``server/chooser.py``.
"""

from __future__ import annotations

from statistics import median
from typing import Any
from urllib.parse import urlencode

from core.endgame import CLOCK_CHOICES
from server.findings import tactic_label

#: Positions a set of the player's own needs before it is a drill.
MIN_OWN_SET = 3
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
#: Our tactic tags in the words the puzzle set uses, for the drill links.
PUZZLE_THEMES = {
    "fork": "fork", "pin": "pin", "skewer": "skewer", "deflection": "deflection",
    "discovered_attack": "discoveredAttack", "back_rank": "backRankMate",
    "overloaded_defender": "deflection", "zwischenzug": "intermezzo",
    "hanging_piece": "hangingPiece", "trapped_piece": "trappedPiece",
}
#: Lost lines that get their own drill.
LINES = 2
#: Endgame types with a named study in the arena.
ENDING_STUDY = {"rook": "lucena", "pawn": "opposition", "minor": "wrong_bishop"}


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


def _plural(n: int, word: str, many: str | None = None) -> str:
    return f"{n} {word if n == 1 else many or word + 's'}"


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


__all__ = ["block_of", "clock_text", "drill_clock", "drills_for", "line_drills", "own_tactic_drills"]
