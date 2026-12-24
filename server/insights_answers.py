"""The questions a player actually asks, answered from one report.

"What makes me lose?", "am I losing my endgames?", "is it Black or White?" Each
question reads the findings that can settle it (``server/findings.py``) and the
plain facts about the games (``server/insights_games.py``). Nothing here measures
anything, so an answer can never disagree with the pages under it.

Every question is always answered, also when the answer is that it is not
settled yet: a question left out would read as "no problem there".

``verdict`` is the short answer, ``tone`` how it is drawn:

* ``bad``      yes, and it is certain
* ``warn``     it looks like it, more games will tell
* ``good``     no, and that is certain
* ``open``     nothing stands out, or not enough games to say
* ``fact``     not a yes-or-no question

``worth`` is the finding's cost turned into rating points. Answers overlap (an
endgame can be lost to the clock), so the worths do not add up, and ``note`` says
so on the page; the split that does add up is ``games_view.free_points``.

Voice follows ``insights_narrative``: none of ``BANNED_JARGON`` here.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import Any
from urllib.parse import urlencode

from server.findings import MIN_GAMES, by_id, opening_par, tactic_label
from server.game_shape import ENDGAME_LABELS
from server.insights_narrative import RULED_OUT_COST
from server.insights_pro import rating_difference
from server.study_plan import block_of, clock_text, drills_for, line_drills, own_tactic_drills

PHASES = ("opening", "middlegame", "endgame")
EXAMPLES = 3
OVERLAP = (
    "The points beside each answer overlap: an endgame lost short of time counts for both. "
    "Do not add them up."
)

CUT_TITLES = {
    "phase": "By part of the game", "moment": "By what went wrong",
    "standing": "By how you stood", "color": "By colour",
}
PART_LABELS = {
    "opening": "Opening", "middlegame": "Middlegame", "endgame": "Endgame",
    "clock": "Short of time", "rushed": "Moved too fast", "tactic": "Missed or allowed a tactic",
    "sharp": "Slip in a sharp position", "quiet": "Slip in a quiet position",
    "between": "Slip in an ordinary position",
    "winning": "While winning", "level": "While about level", "worse": "While already worse",
    "white": "As White", "black": "As Black",
}
MOMENT_WORDS = {
    "clock": "moves made short of time", "rushed": "moves played too fast",
    "tactic": "tactics you missed or allowed", "sharp": "mistakes in sharp positions",
    "quiet": "mistakes in quiet positions, where nothing seemed to be happening",
    "between": "mistakes in ordinary positions",
}


# ── Reading the findings ─────────────────────────────────────────────────────


class _Report:
    def __init__(self, metrics: dict[str, Any]) -> None:
        self.metrics = metrics
        self.pro = metrics.get("pro") or {}
        self.view = metrics.get("games_view") or {}
        self.findings = self.pro.get("findings") or []
        self.facts = metrics.get("game_explorer") or []
        self.headline = self.pro.get("headline") or {}
        self.elo = self.headline.get("elo_left_on_board") or {}

    def matching(self, *prefixes: str) -> list[dict[str, Any]]:
        """Findings by id, or by the part before the colon when that ends in one."""

        return [
            f for f in self.findings
            if any(f["id"].startswith(p) if p.endswith(":") else f["id"] == p for p in prefixes)
        ]

    def worth(self, finding: dict[str, Any] | None) -> int | None:
        """Rating points it would bring to play this area like the rest."""

        actual, free = self.elo.get("actual_score_pct"), self.elo.get("points")
        if finding is None or finding["kind"] != "leak" or actual is None or not free:
            return None
        better = min(0.999, actual + finding["impact_win_pct_per_game"] / 100.0)
        points = round(rating_difference(better) - rating_difference(actual))
        return min(points, int(free)) or None


def _leak(found: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """The worst leak that may be mentioned: certain ones first, then costly."""

    rows = [f for f in found if f["kind"] == "leak" and f["level"] != "early"]
    return min(
        rows, key=lambda f: (f["level"] != "clear", -f["impact_win_pct_per_game"]), default=None
    )


def _ruled_out(finding: dict[str, Any] | None) -> bool:
    if finding is None:
        return False
    if finding["kind"] == "strength" and finding["level"] == "clear":
        return True
    most = finding.get("cost_at_most")
    return most is not None and most <= RULED_OUT_COST


def _row(finding: dict[str, Any], label: str) -> dict[str, Any]:
    return {
        "label": label, "you": finding["value"], "expected": finding["baseline"],
        "unit": finding["unit"], "better": finding["better"], "n": finding["n"],
        "n_unit": finding["n_unit"], "kind": finding["kind"], "level": finding["level"],
    }


def _settle(finding: dict[str, Any] | None) -> str:
    more = (finding or {}).get("more_games")
    return f" About {more} more games would settle it." if more else ""


def _judge(
    found: Sequence[dict[str, Any]], *, bad: Callable[[dict[str, Any]], str],
    maybe: Callable[[dict[str, Any]], str], good: str, quiet: str, few: str,
) -> tuple[str, str, str, dict[str, Any] | None]:
    """``(tone, verdict, text, the finding behind it)`` for a yes-or-no question."""

    lead = _leak(found)
    if lead is not None and lead["level"] == "clear":
        return "bad", bad(lead), lead["detail"], lead
    if lead is not None:
        return "warn", maybe(lead), f"It looks that way, but it could still be chance. {lead['detail']}{_settle(lead)}", lead
    if not found:
        return "open", "Not enough games", few, None
    if all(_ruled_out(f) for f in found):
        return "good", "No", good, None
    lean = max(
        (f for f in found if f["kind"] == "leak" and f["impact_win_pct_per_game"] > 0),
        key=lambda f: f["impact_win_pct_per_game"], default=None,
    )
    if lean is not None:
        return "open", "Not settled yet", (
            f"The widest gap so far: {lean['detail']} With this many games that can still be chance."
        ), None
    return "open", "Nothing stands out", quiet, None


def _spots(rows: Sequence[dict[str, Any]], note: Callable[[dict[str, Any]], str]) -> list[dict[str, Any]]:
    """Moves to open in Game Review, one per game."""

    out, seen = [], set()
    for row in rows:
        game_id, ply = row.get("game_id"), row.get("ply")
        if not game_id or not ply or game_id in seen:
            continue
        seen.add(game_id)
        out.append({
            "game_id": game_id, "ply": ply, "opponent": row.get("opponent"),
            "move_no": (int(ply) + 1) // 2, "note": note(row),
            "fen": row.get("fen"), "best_san": row.get("best_san"), "san": row.get("san"),
        })
        if len(out) == EXAMPLES:
            break
    return out


def _part(report: _Report, cut: str, part: str) -> dict[str, Any] | None:
    cuts = (report.view.get("free_points") or {}).get("cuts") or []
    parts = next((c["parts"] for c in cuts if c["id"] == cut), [])
    return next((p for p in parts if p["id"] == part), None)


def _answer(
    report: _Report, answer_id: str, question: str, *, tone: str, verdict: str, text: str,
    finding: dict[str, Any] | None = None, rows: Sequence[dict[str, Any]] = (),
    examples: Sequence[dict[str, Any]] = (), section: str = "overview",
    drill: dict[str, Any] | None = None, worth: int | None = None,
) -> dict[str, Any]:
    if drill is None and finding is not None:
        block = block_of(finding)
        drills = drills_for(block, [finding], report.metrics) if block else []
        drill = next((d for d in drills if d["route"]), None) or next(iter(drills), None)
    return {
        "id": answer_id, "question": question, "tone": tone, "verdict": verdict, "text": text,
        "worth": worth if worth is not None else report.worth(finding),
        "rows": list(rows), "examples": list(examples), "section": section,
        "drill": drill, "finding": finding["id"] if finding else None,
    }


def _loss_note(row: dict[str, Any]) -> str:
    best = f"; {row['best_san']} was better" if row.get("best_san") else ""
    return f"You played {row.get('san') or 'another move'}{best}."


# ── The questions ────────────────────────────────────────────────────────────


def _why(report: _Report) -> dict[str, Any]:
    slips = report.view.get("first_slips") or {}
    losses, found = int(slips.get("losses") or 0), int(slips.get("found") or 0)
    lead = _leak([f for f in report.findings if f["impact_win_pct_per_game"] > 0])
    if not losses:
        return _answer(
            report, "why", "What makes me lose?", tone="good", verdict="You did not lose",
            text="There is no lost game in this report.",
        )
    by_phase = sorted((slips.get("by_phase") or {}).items(), key=lambda kv: -kv[1])
    facts = f"You lost {losses} of {len(report.facts)} games."
    if found:
        where = ", ".join(f"{n} in the {phase}" for phase, n in by_phase)
        facts += f" The slide began with one move in {found} of them: {where}."
    clear = lead is not None and lead["level"] == "clear"
    if clear:
        verdict, tone = lead["title"], "bad"
        text = f"{lead['detail']} {facts}"
    elif lead is not None:
        verdict, tone = f"Maybe: {lead['title'][0].lower()}{lead['title'][1:]}", "warn"
        text = f"{facts} The likeliest reason is not certain yet. {lead['detail']}{_settle(lead)}"
    else:
        verdict, tone = "No single habit", "open"
        text = f"{facts} No one habit explains them so far, so start with those moves."
        cuts = (report.view.get("free_points") or {}).get("cuts") or []
        kinds = next((c["parts"] for c in cuts if c["id"] == "moment"), [])
        if kinds and kinds[0]["points"]:
            text += (
                f" The largest share of what you gave away went on this: "
                f"{MOMENT_WORDS[kinds[0]['id']]} ({kinds[0]['points']} of {report.elo['points']} points)."
            )
    return _answer(
        report, "why", "What makes me lose?", tone=tone, verdict=verdict, text=text, finding=lead,
        examples=_spots(sorted(slips.get("games") or [], key=lambda r: -r["cost"]), _loss_note),
        section="quality",
        drill=None if lead else {
            "kind": "trainer", "label": "Practise your own mistakes", "detail": "", "minutes": 15,
            "route": "/training/mistakes", "game_id": None, "ply": None, "count": None,
        },
    )


def _phase(report: _Report) -> dict[str, Any]:
    found = [f for p in PHASES if (f := by_id(report.findings, f"phase:{p}"))]
    tone, verdict, text, lead = _judge(
        found,
        bad=lambda f: f"Your {f['id'].split(':')[1]}",
        maybe=lambda f: f"Maybe your {f['id'].split(':')[1]}",
        good="All three hold up against how your opponents played the same games.",
        quiet="No part of the game stands out from how your opponents played it.",
        few="Your opponents' moves in the same games are the yardstick, and there are too few yet.",
    )
    parts = [(p, _part(report, "phase", p)) for p in PHASES]
    counted = [(p, part) for p, part in parts if part and part["points"]]
    if counted:
        name, most = max(counted, key=lambda kv: kv[1]["points"])
        text += (
            f" Of the rating you left on the board, {most['points']} of "
            f"{report.elo.get('points')} points went in the {name}."
        )
    return _answer(
        report, "phase", "Is it my opening, middlegame or endgame?", tone=tone,
        verdict="None of them" if verdict == "No" else verdict, text=text, finding=lead,
        rows=[_row(f, f["id"].split(":")[1].capitalize()) for f in found], section="quality",
    )


def _on_the_clock(verdict: str, lead: dict[str, Any] | None) -> str:
    """Name the clock when the games with enough time are fine."""

    if lead is None or not lead["evidence"].get("clock_only"):
        return verdict
    return f"{verdict}, when short of time"


def _endgames(report: _Report) -> dict[str, Any]:
    endings = report.matching("ending:")
    general = by_id(report.findings, "phase:endgame")
    reached = [f for f in report.facts if f.get("endgame_type") and f.get("points") is not None]
    lost = [f for f in reached if f["points"] == 0.0]
    tone, verdict, text, lead = _judge(
        [*endings, *([general] if general else [])],
        bad=lambda f: "Yes" if f is general else f"Yes, {ENDGAME_LABELS[f['id'].split(':')[1]]}",
        maybe=lambda f: "Maybe" if f is general else f"Maybe {ENDGAME_LABELS[f['id'].split(':')[1]]}",
        good="You get out of your endgames what they were worth when they began.",
        quiet="Your results fit what the endgames were worth when they began, as far as these "
        "games can tell.",
        few="Too few of these games reached an endgame to say.",
    )
    if reached:
        text = (
            f"{len(reached)} of your {len(report.facts)} games reached an endgame and you lost "
            f"{len(lost)} of those. {text}"
        )
    return _answer(
        report, "endgames", "Am I losing my endgames?", tone=tone,
        verdict=_on_the_clock(verdict, lead), text=text,
        finding=lead, rows=[_row(f, _cap(ENDGAME_LABELS[f["id"].split(":")[1]])) for f in endings],
        examples=_spots(
            [
                {**f, "ply": f.get("slide_ply")} for f in lost
                if f.get("slide_ply")
            ], lambda f: f"Lost in {_article(ENDGAME_LABELS[f['endgame_type']])}.",
        ),
        section="openings",
    )


def _article(ending: str) -> str:
    one = ending.removesuffix("s")
    return f"{'an' if one[0] in 'aeiou' else 'a'} {one}"


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def _opening_drill(report: _Report, lead: dict[str, Any]) -> dict[str, Any] | None:
    """The line that keeps losing there, else the games when the opening itself went well."""

    about = lead["evidence"]
    lines = line_drills([
        r for r in report.view.get("recurring") or []
        if r["user_color"] == about.get("color")
        and about.get("opening") in (None, r["opening"], r.get("family"))
    ])
    if lines:
        return lines[0]
    if block_of(lead) == "middlegame":
        return next(iter(drills_for("middlegame", [lead], report.metrics)), None)
    return None


def _stood(report: _Report) -> str:
    """How each colour came out of the opening: is it the moves learnt, or what follows?"""

    chances = {}
    for side in ("white", "black"):
        values = [
            f["after_opening"] for f in report.facts
            if f.get("user_color") == side and f.get("after_opening") is not None
        ]
        if len(values) >= MIN_GAMES:
            chances[side] = sum(values) / len(values)
    if len(chances) < 2:
        return ""
    text = " When the opening was over your chance of winning was " + " and ".join(
        f"{c * 100:.0f}% as {side.capitalize()}" for side, c in chances.items()
    )
    if all(c >= opening_par(side) for side, c in chances.items()):
        return f"{text}. That is a good start with both, so the points go later in the game."
    return f"{text}."


def _color(report: _Report) -> dict[str, Any]:
    finding = by_id(report.findings, "color:black")
    scores = {}
    for side in ("white", "black"):
        points = [f["points"] for f in report.facts if f.get("user_color") == side and f.get("points") is not None]
        scores[side] = (sum(points) / len(points), len(points)) if points else None
    numbers = " and ".join(
        f"{s[0] * 100:.0f}% as {side.capitalize()} ({s[1]} games)" for side, s in scores.items() if s
    )
    text = f"You score {numbers}." if numbers else "No finished games in this report."
    lead = finding if finding and finding["level"] != "early" else None
    worth = None
    if lead is None:
        few = finding is None
        tone, verdict = "open", "Not enough games" if few else "No clear difference"
        text += " White usually scores a little better, and that is counted in." if not few else (
            f" At least {MIN_GAMES} games with each colour are needed to compare them."
        )
    else:
        worse = "Black" if lead["kind"] == "leak" else "White"
        sure = lead["level"] == "clear"
        tone, verdict = ("bad", worse) if sure else ("warn", f"Maybe {worse}")
        text += (
            f" That is more than the usual edge for White, so {worse} is where you lose points."
            if sure else f" It leans towards {worse}, but it could still be chance.{_settle(lead)}"
        )
        # Scoring well with Black is scoring badly with White: the same gap.
        worth = report.worth({**lead, "kind": "leak"})
    text += _stood(report)
    return _answer(
        report, "color", "Black or White?", tone=tone, verdict=verdict, text=text, finding=lead,
        rows=[
            {
                "label": side.capitalize(), "you": s[0], "expected": None, "unit": "score",
                "better": "higher", "n": s[1], "n_unit": "games", "kind": None, "level": None,
            }
            for side, s in scores.items() if s
        ],
        section="openings", worth=worth,
        drill=None if lead is None else (
            _opening_drill(report, lead) if lead["kind"] == "leak" else None
        ) or _link_drill(
            f"Work on your {worse} repertoire", "/openings/build", color=worse.lower()
        ),
    )


def _link_drill(label: str, path: str, **query: Any) -> dict[str, Any]:
    tail = urlencode({k: v for k, v in query.items() if v})
    return {
        "kind": "trainer", "label": label, "detail": "", "minutes": None,
        "route": f"{path}?{tail}" if tail else path, "game_id": None, "ply": None, "count": None,
    }


def _openings(report: _Report) -> dict[str, Any]:
    found = report.matching("opening:")

    def name(f: dict[str, Any]) -> str:
        return f"{f['evidence']['opening']} as {str(f['evidence']['color']).capitalize()}"

    tone, verdict, text, lead = _judge(
        found, bad=name, maybe=lambda f: f"Maybe the {name(f)}",
        good="Every opening you play often gives you what your other games do.",
        quiet="None of the openings you play often stands out from your other games.",
        few="No opening came up often enough to judge on its own. Try a longer period.",
    )
    gap = report.view.get("repertoire") or {}
    if gap.get("games_left"):
        text += (
            f" In {gap['games_left']} of {gap['games_reached']} games you left the moves saved in "
            "your repertoire."
        )
    # No opening is certain without a finding, but a line lost six times out of
    # eight is a fact either way.
    drill = _opening_drill(report, lead) if lead else next(
        iter(line_drills(report.view.get("recurring") or [])), None
    )
    if drill is None and (lead or gap.get("games_left")):
        drill = _link_drill("See where your games left your repertoire", "/openings/games")
    order = sorted(found, key=lambda f: (f["kind"] != "leak", -f["impact_win_pct_per_game"]))
    return _answer(
        report, "openings", "Do certain openings cost me games?", tone=tone, verdict=verdict,
        text=text, finding=lead, rows=[
            _row(f, name(f) + (" (all lines)" if f["evidence"].get("whole") else ""))
            for f in order[:6]
        ], section="openings",
        drill=drill,
    )


def _tactics(report: _Report) -> dict[str, Any]:
    whole = by_id(report.findings, "tactics")
    kinds = report.matching("tactic:")
    tone, verdict, text, lead = _judge(
        [*kinds, *([whole] if whole else [])],
        bad=lambda f: "Yes" if f is whole else f"Yes, {tactic_label(f['id'].split(':')[1])}",
        maybe=lambda f: "Maybe" if f is whole else f"Maybe {tactic_label(f['id'].split(':')[1])}",
        good="They cost you no more than they cost the people you play.",
        quiet="They cost you about as much as they cost the people you play.",
        few="Too few tactics came up in these games to say.",
    )
    both = report.view.get("tactics") or {}
    you, they = both.get("you") or {}, both.get("they") or {}
    if you.get("mistakes") and they.get("mistakes"):
        def share(side: dict[str, int]) -> int:
            return round(100 * (side["missed"] + side["allowed"]) / side["mistakes"])

        text += (
            f" {share(you)}% of your {you['mistakes']} mistakes were tactics, against {share(they)}% of "
            f"theirs: {you['missed']} times you missed a win of material or mate, and "
            f"{you['allowed']} times you let one happen."
        )
        if verdict == "No":
            # Being level with equal opponents is no reason to stop solving puzzles.
            verdict = "No more than your opponents"
    missed = [t for t in (report.metrics.get("missed_tactics") or {}).get("tags") or [] if t.get("n")]
    if missed:
        text += " The ones with a clear name: " + ", ".join(
            f"{t['n']} {_one_or_more(tactic_label(str(t['tag'])), int(t['n']))}" for t in missed[:4]
        ) + "."
    part = _part(report, "moment", "tactic")
    items = (report.metrics.get("practice_flags") or {}).get("items") or []
    tag = lead["id"].split(":")[1] if lead and ":" in lead["id"] else None
    return _answer(
        report, "tactics", "Am I just missing tactics?", tone=tone, verdict=verdict, text=text,
        finding=lead, rows=[_row(f, _cap(tactic_label(f["id"].split(":")[1]))) for f in kinds[:6]],
        examples=_spots(
            [i for i in items if i.get("tags") and (tag is None or tag in i["tags"])]
            or (part or {}).get("examples") or [], _loss_note,
        ),
        section="critical",
        drill=next(iter(own_tactic_drills(report.metrics)), None)
        or (None if lead else _link_drill("Solve puzzles", "/puzzles")),
    )


def _one_or_more(label: str, n: int) -> str:
    return label if n != 1 else label.removesuffix("s")


def _sharp(report: _Report) -> dict[str, Any]:
    critical, quiet = by_id(report.findings, "critical"), by_id(report.findings, "quiet")
    found = [f for f in (critical, quiet) if f]
    tone, verdict, text, lead = _judge(
        found,
        bad=lambda f: "Sharp ones" if f is critical else "Quiet ones",
        maybe=lambda f: "Maybe sharp ones" if f is critical else "Maybe quiet ones",
        good="You hold your own in both.",
        quiet="You play both about as well as the rest of your game.",
        few="Too few sharp or quiet positions in these games to compare.",
    )
    return _answer(
        report, "sharp", "Do I do worse in sharp or in quiet positions?", tone=tone,
        verdict="Neither" if verdict == "No" else verdict, text=text,
        finding=lead,
        rows=[_row(f, label) for f, label in ((critical, "Sharp"), (quiet, "Quiet")) if f],
        examples=_spots(
            (_part(report, "moment", "sharp" if lead is critical else "quiet") or {}).get("examples")
            or [], _loss_note,
        ) if lead else [],
        section="critical",
    )


def _behind(race: dict[str, Any]) -> str:
    """The move where the two clocks are furthest apart, whoever is ahead."""

    at = max(race.get("at") or [], key=lambda r: abs(r["they"] - r["you"]), default=None)
    if at is None:
        return ""
    return (
        f" At move {at['move']} you usually have {clock_text(at['you'])} left and your opponent "
        f"{clock_text(at['they'])}."
    )


def _low(race: dict[str, Any]) -> str:
    low, flagged = race.get("low") or {}, int(race.get("lost_on_time") or 0)
    text = ""
    if int(low.get("games") or 0) >= MIN_GAMES:
        text += f" You ran that low in {low['games']} games and scored {round(low['score'] * 100)}% in them."
    if flagged:
        lost = int(race.get("already_losing") or 0)
        text += f" You lost {flagged} {'game' if flagged == 1 else 'games'} on time"
        text += f"; in {lost} of them you were already losing." if lost else "."
    return text


def _time(report: _Report) -> dict[str, Any]:
    clock, rushed = by_id(report.findings, "clock"), by_id(report.findings, "rushed")
    spread = by_id(report.findings, "time_allocation")
    words = {
        "clock": "You run short of time", "rushed": "You move too fast",
        "time_allocation": "You spend it in the wrong places",
    }
    found = [f for f in (clock, rushed) if f]
    # Where the time goes has no measured cost, so it only speaks when the
    # findings that do have one are quiet.
    if _leak(found) is None and spread is not None:
        found = [*found, spread]
    tone, verdict, text, lead = _judge(
        found, bad=lambda f: words[f["id"]],
        maybe=lambda f: f"Maybe: {words[f['id']][0].lower()}{words[f['id']][1:]}",
        good="Neither time trouble nor quick moves cost you more than they cost your opponents.",
        quiet="Your use of the clock does not stand out from your opponents'.",
        few="These games have too few clock times to say.",
    )
    race = report.view.get("clock_race") or {}
    text += _behind(race) + _low(race)
    use = report.view.get("time_use") or {}
    fast, slow = use.get("too_fast") or {}, use.get("too_slow") or {}
    if fast.get("n"):
        text += f" {fast['n']} of your mistakes were played in under half your usual time."
    if slow.get("n"):
        text += (
            f" {slow['n']} times you thought long over a quiet move that needed no thought, "
            f"{max(1, round(slow['seconds'] / 60))} minutes in all."
        )
    labels = {"clock": "Short of time", "rushed": "Moved too fast"}
    return _answer(
        report, "time", "Do I spend too much time, or too little?", tone=tone,
        verdict="Neither" if verdict == "No" else verdict, text=text, finding=lead,
        rows=[_row(f, labels[f["id"]]) for f in (clock, rushed) if f],
        examples=_spots(fast.get("examples") or [], lambda r: f"{r['san']} in {max(1, round(r['seconds']))} s; your usual was {round(r['usual_seconds'])} s."),
        section="time",
    )


def _tilt(report: _Report) -> dict[str, Any]:
    labels = {"tilt": "The game after a loss", "late_session": "From the third game in a row"}
    core = [f for key in labels if (f := by_id(report.findings, key))]
    parts = report.matching("daypart:")
    tone, verdict, text, lead = _judge(
        [*core, *[f for f in parts if f["kind"] == "leak" and f["level"] != "early"]],
        bad=lambda f: "Yes" if f["id"] == "tilt" else _cap(f["title"]),
        maybe=lambda f: "Maybe" if f["id"] == "tilt" else f"Maybe: {f['title'][0].lower()}{f['title'][1:]}",
        good="You play as well after a loss, and late in a session, as at any other time.",
        quiet="Your results after a loss and late in a session do not stand out.",
        few=f"This compares at least {MIN_GAMES} games played straight after a loss with the others. "
        "There are not enough yet.",
    )
    return _answer(
        report, "tilt", "Do I go on tilt?", tone=tone, verdict=verdict, text=text, finding=lead,
        rows=[_row(f, labels[f["id"]]) for f in core]
        + [_row(f, _cap(f["id"].split(":")[1])) for f in parts], section="time",
    )


def _winning(report: _Report) -> dict[str, Any]:
    finding = by_id(report.findings, "conversion")
    tone, verdict, text, lead = _judge(
        [finding] if finding else [], bad=lambda f: "Yes", maybe=lambda f: "Maybe",
        good=finding["detail"] if finding else "", quiet=finding["detail"] if finding else "",
        few="You and your opponents need more games with a winning position to compare.",
    )
    part = _part(report, "standing", "winning")
    if part and part["points"]:
        text += (
            f" Mistakes made while you were winning account for {part['points']} of the "
            f"{report.elo.get('points')} points you left on the board."
        )
    return _answer(
        report, "winning", "Do I throw away won games?", tone=tone,
        verdict=_on_the_clock(verdict, lead), text=text,
        finding=lead, rows=[_row(finding, "From winning positions")] if finding else [],
        examples=_spots((part or {}).get("examples") or [], _loss_note), section="openings",
    )


def _punish(report: _Report) -> dict[str, Any]:
    finding = by_id(report.findings, "punish")
    tone, verdict, text, lead = _judge(
        [finding] if finding else [], bad=lambda f: "Yes", maybe=lambda f: "Maybe",
        good="You take what they give you.", quiet="You let about as many go as they do.",
        few="Too few of their mistakes in these games to say.",
    )
    chances = report.view.get("missed_chances") or {}
    if chances.get("chances"):
        text += (
            f" They went wrong {chances['chances']} times, and {chances['missed']} times you gave "
            "it straight back."
        )
    return _answer(
        report, "punish", "Do I let their mistakes go?", tone=tone, verdict=verdict, text=text,
        finding=lead, rows=[_row(finding, "After their mistake")] if finding else [],
        examples=_spots(
            chances.get("examples") or [],
            lambda r: f"They played {r['their_move']}, you answered {r['san']}.",
        ),
        section="critical",
    )


def _positions(report: _Report) -> dict[str, Any]:
    """Facts, not a habit: the same position, more than once."""

    repeats = report.view.get("repeats") or []
    recurring = report.view.get("recurring") or []
    centres = _leak(report.matching("centre:"))
    text = []
    if repeats:
        text.append(
            f"{len(repeats)} position{'s' if len(repeats) != 1 else ''} came up more than once "
            f"and went wrong each time."
        )
    if recurring:
        worst = recurring[0]
        text.append(
            f"You reached one position from the {worst['family'] or worst['opening']} {worst['n']} times and lost "
            f"{worst['losses']} of them."
        )
    if centres and centres["level"] == "clear":
        text.append(f"{centres['title']}. {centres['detail']}")
    if not text:
        text.append(
            "No position came up often enough and went badly enough to name. A longer period "
            "finds more."
        )
    # Each board below links to its own place in the repertoire.
    drill = _link_drill("Practise your own mistakes", "/training/mistakes") if repeats else next(
        iter(line_drills(recurring)), None
    )
    known = len(repeats) + len(recurring)
    return {
        **_answer(
            report, "positions", "Which positions do I keep losing?",
            tone="bad" if repeats or (centres and centres["level"] == "clear") else
            "warn" if recurring else "open",
            verdict=f"{known} position{'s' if known != 1 else ''}" if known else
            centres["title"] if centres and centres["level"] == "clear" else "None so far",
            text=" ".join(text), section="openings", drill=drill,
            examples=_spots(
                repeats, lambda r: f"Met {r['times']} times. You played {' and '.join(r['played'])}"
                + (f"; {r['best_san']} was better." if r.get("best_san") else "."),
            ),
        ),
        "boards": recurring[:EXAMPLES],
    }


QUESTIONS = (
    _why, _phase, _openings, _tactics, _endgames, _positions, _color, _sharp, _time, _winning,
    _punish, _tilt,
)
_TONE_RANK = {"bad": 0, "warn": 1, "open": 2, "good": 3}


def build_answers(metrics: dict[str, Any]) -> dict[str, Any]:
    """Every question, the certain and costly ones first after "what makes me lose"."""

    report = _Report(metrics)
    if not report.facts:
        return {"free": None, "questions": [], "note": None}
    first, *rest = [ask(report) for ask in QUESTIONS]
    rest.sort(key=lambda a: (_TONE_RANK[a["tone"]], -(a["worth"] or 0)))
    asked = [first, *rest]
    return {
        "free": _free(report), "questions": asked,
        "note": OVERLAP if sum(bool(a["worth"]) for a in asked) > 1 else None,
    }


def _free(report: _Report) -> dict[str, Any]:
    found = report.view.get("free_points") or {}
    points = found.get("points")
    if points is None:
        text = "There are no finished games to work it out from."
    elif not points:
        text = "Big mistakes did not cost you any results in these games."
    else:
        text = (
            f"With the same games and without the "
            f"{'moves you could have found' if found.get('basis') == 'findability' else 'big mistakes'}, "
            f"your results would be those of a player rated about {points} points higher. It is what "
            "these games gave away, not a forecast: nobody stops making mistakes."
        )
    return {
        "points": points, "text": text,
        "cuts": [
            {
                "id": cut["id"], "title": CUT_TITLES[cut["id"]],
                "parts": [
                    {
                        **{k: part[k] for k in ("id", "points", "share", "moves", "games")},
                        "label": PART_LABELS.get(part["id"], _cap(part["id"])),
                        "examples": _spots(part["examples"], _loss_note),
                    }
                    for part in cut["parts"]
                ],
            }
            for cut in found.get("cuts") or [] if points
        ],
    }


def answer_strings(answers: dict[str, Any] | None) -> list[str]:
    """Every sentence a player reads here: the input to the jargon guard."""

    answers = answers or {}
    out = [(answers.get("free") or {}).get("text"), answers.get("note")]
    for item in answers.get("questions") or []:
        out += [item["question"], item["verdict"], item["text"]]
        out += [e["note"] for e in item["examples"]] + [r["label"] for r in item["rows"]]
    return [s for s in out if s]


__all__ = ["answer_strings", "build_answers"]
