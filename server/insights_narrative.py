"""Insights narrative layer — the story a player reads first.

The catalogue in ``insights_metrics`` / ``insights_pro`` is a dashboard.
This module turns that same blob into ``metrics.narrative``: a verdict,
a why-you-lose argument, and a short list of fixes. The frontend renders
it; it does not invent the story.

What it may say about the *player* comes from one list, ``pro.findings``: a
``clear`` finding is stated, a ``maybe`` is marked as one, and with neither the
story sticks to what happened in these games. The same list builds the study
plan, so the two cannot contradict each other.

Voice is enforced here. Verdict / Why / How copy may not contain Δw,
volatility, findability, or "expectation-adjusted" — those belong on the
Deep Dive.
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from server.findings import WINNING_WIN_PROB, by_id, leaks, tactic_label

MIN_GAMES = 8
MIN_LOSSES = 3
MIN_STAGE_N = 3
SPINE_POINTS = 20
NARRATIVE_SCHEMA = "story-4"

_GENERIC_OPENING_PREFIXES = (
    "Queens Pawn Opening ",
    "Queen's Pawn Opening ",
    "Queens Pawn Game ",
    "Queen's Pawn Game ",
    "Kings Pawn Opening ",
    "King's Pawn Opening ",
    "Kings Pawn Game ",
    "King's Pawn Game ",
)


def _short_opening(name: Any, *, limit: int = 36) -> str:
    """Display form: drop the generic ECO prefix, then cap the rest."""

    s = " ".join(str(name or "").split())
    if not s:
        return "Unknown opening"
    for prefix in _GENERIC_OPENING_PREFIXES:
        if s.startswith(prefix) and len(s) > len(prefix) + 3:
            s = s[len(prefix):]
            break
    if len(s) <= limit:
        return s
    cut = s.rfind(" ", 0, limit)
    stem = s[:cut] if cut >= 14 else s[:limit]
    return stem.rstrip(" -:,") + "…"


def _narrative_is_current(narrative: Any) -> bool:
    """Older runs stored a different shape; the story UI cannot render it."""

    return isinstance(narrative, dict) and narrative.get("schema") == NARRATIVE_SCHEMA


def ensure_narrative(metrics: dict[str, Any] | None) -> dict[str, Any] | None:
    """Attach ``narrative`` when missing or from an older schema. Pure; does not persist."""

    if metrics is None:
        return None
    if not _narrative_is_current(metrics.get("narrative")):
        metrics["narrative"] = build_narrative(metrics)
    return metrics

SHAPE_LABELS = {
    "converted_then_lost": "Winning, then blundered",
    "cliff": "Even, then one blunder",
    "scramble": "Fell apart short of time",
    "never_in_it": "Never in the game",
    "bleed": "Lost slowly",
}

SHAPE_CAPTIONS = {
    "converted_then_lost": "You had the game, then gave it back.",
    "cliff": "The position was fine until a single move ended it.",
    "scramble": "Most of what you gave away went with little time left.",
    "never_in_it": "You were worse before the middlegame started.",
    "bleed": "No explosion — just a slow slide you never reversed.",
}

#: Areas worth ruling out by name, once they have been ruled out.
RULED_OUT = {
    "phase:opening": "You are not getting outplayed in the opening.",
    "phase:endgame": "Your endgames hold up.",
    "clock": "Time trouble is not what costs you games.",
    "critical": "Sharp positions are not the problem.",
    "conversion": "You convert the winning positions you reach.",
    "tilt": "You do not play worse after a loss.",
}
#: An area is ruled out when it plausibly costs less than this, in points of
#: winning chances a game. PLACEHOLDER: about one inaccuracy every other game.
RULED_OUT_COST = 3.0

BANNED_JARGON = (
    "Δw",
    "delta_w",
    "volatility",
    "findability",
    "expectation-adjusted",
    "win% / game",
    "win%/move",
    "win% per",
)


def _pct(value: float | None) -> str:
    if value is None:
        return "—"
    return f"{round(float(value) * 100)}%"


def build_narrative(metrics: dict[str, Any] | None) -> dict[str, Any]:
    """Compose the story payload from an already-computed metrics blob."""

    metrics = metrics or {}
    facts = list(metrics.get("game_explorer") or [])
    pro = metrics.get("pro") or {}
    headline = pro.get("headline") or {}
    record = headline.get("record") or {}
    findings = list(pro.get("findings") or [])
    openings = pro.get("openings") or {}
    missed = metrics.get("missed_tactics") or {}
    practice = metrics.get("practice_flags") or {}
    view = metrics.get("games_view") or {}
    tax = (metrics.get("loss_taxonomy") or {}).get("counts") or {}

    games = int(record.get("games") or len(facts) or metrics.get("games") or 0)
    wins = int(record.get("wins") or 0)
    draws = int(record.get("draws") or 0)
    losses_n = int(record.get("losses") or 0)
    if not losses_n and facts:
        losses_n = sum(1 for f in facts if f.get("outcome") == "loss")
        wins = wins or sum(1 for f in facts if f.get("outcome") == "win")
        draws = draws or sum(1 for f in facts if f.get("outcome") == "draw")

    losses = [f for f in facts if f.get("outcome") == "loss"]
    sufficiency = _sufficiency(games, losses_n)

    shapes = _loss_shapes(losses, tax)
    funnel = _funnel(games, losses, shapes)
    opening_split = _opening_split(openings, facts)
    tactics = _tactics(missed, facts, practice, findings)
    habits = _habits(findings)
    phase = _phase(pro.get("move_quality") or {}, pro.get("endgame") or {}, findings)
    moments = _moments(facts, practice, losses)
    twins = _twin_games(facts)
    spine = _spine(facts)
    verdict = _verdict(
        games=games,
        wins=wins,
        draws=draws,
        losses_n=losses_n,
        losses=losses,
        shapes=shapes,
        worst_opening=opening_split["worst"],
        findings=findings,
        headline=headline,
        sufficiency=sufficiency,
    )
    how = _how_you_win(findings, moments, practice, tactics, view)

    return {
        "schema": NARRATIVE_SCHEMA,
        "sufficiency": sufficiency,
        "verdict": verdict,
        "why_you_lose": {
            "funnel": funnel,
            "shapes": shapes,
            "openings": opening_split,
            "tactics": tactics,
            "habits": habits,
            "phase": phase,
            "moments": moments[:8],
            "twins": twins,
        },
        "how_you_win": how,
        "spine": spine,
        "ordering": ["verdict", "why", "how", "deep-dive"],
    }


def _sufficiency(games: int, losses: int) -> dict[str, Any]:
    if games < MIN_GAMES:
        return {
            "ok": False,
            "games": games,
            "losses": losses,
            "reason": (
                f"Need at least {MIN_GAMES} analyzed games to tell this story "
                f"({games} so far)."
            ),
        }
    if losses < MIN_LOSSES:
        return {
            "ok": False,
            "games": games,
            "losses": losses,
            "reason": (
                f"Only {losses} loss{'es' if losses != 1 else ''} in this window — "
                "not enough to name a pattern yet."
            ),
        }
    return {"ok": True, "games": games, "losses": losses, "reason": None}


def _shape_of(fact: dict[str, Any]) -> str:
    labelled = fact.get("loss_type")
    if labelled in SHAPE_LABELS:
        return str(labelled)
    peak = fact.get("peak_win_prob")
    total = float(fact.get("total_delta_w") or 0.0) or 1.0
    scramble_share = float(fact.get("scramble_delta_w") or 0.0) / total
    if peak is not None and peak > 0.8:
        return "converted_then_lost"
    if scramble_share > 0.5:
        return "scramble"
    if peak is not None and peak < 0.35:
        return "never_in_it"
    if int(fact.get("blunders") or 0) >= 1 and (peak or 0.5) >= 0.35:
        return "cliff"
    return "bleed"


def _loss_shapes(
    losses: list[dict[str, Any]], tax: dict[str, Any]
) -> list[dict[str, Any]]:
    counts: dict[str, int] = defaultdict(int)
    if losses:
        for f in losses:
            counts[_shape_of(f)] += 1
    elif tax:
        for key, n in tax.items():
            if key in SHAPE_LABELS:
                counts[str(key)] += int(n or 0)
    total = sum(counts.values()) or 1
    rows = []
    for key, label in SHAPE_LABELS.items():
        n = int(counts.get(key) or 0)
        if n <= 0:
            continue
        rows.append({
            "id": key,
            "label": label,
            "caption": SHAPE_CAPTIONS[key],
            "n": n,
            "share": round(n / total, 3),
        })
    rows.sort(key=lambda r: -r["n"])
    return rows


def _funnel(
    games: int, losses: list[dict[str, Any]], shapes: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """From all games down to one pattern. Every stage counts games that are
    also in the stage before it, or it would not be a funnel."""

    stages = [{
        "id": "games", "label": "Games", "n": games,
        "caption": f"{games} analyzed in this window.",
    }]
    if not losses:
        return stages
    stages.append({
        "id": "losses", "label": "Losses", "n": len(losses),
        "caption": f"{len(losses)} of {games} games ended as losses.",
    })

    left = losses
    winning = [f for f in losses if (f.get("peak_win_prob") or 0) > WINNING_WIN_PROB]
    if len(winning) >= MIN_STAGE_N and len(winning) >= 0.35 * len(losses):
        left = winning
        stages.append({
            "id": "were_winning", "label": "Were winning", "n": len(winning),
            "caption": (
                f"{len(winning)} of those losses reached a winning position "
                "and still went the other way."
            ),
        })
    counts: dict[str, int] = defaultdict(int)
    for f in left:
        counts[_shape_of(f)] += 1
    # "Winning, then lost" repeats what the stage above already says.
    names = [k for k in counts if left is losses or k != "converted_then_lost"]
    shape = max(names, key=lambda k: counts[k], default=None)
    if shape and MIN_STAGE_N <= counts[shape] < len(left):
        left = [f for f in left if _shape_of(f) == shape]
        stages.append({
            "id": shape, "label": SHAPE_LABELS[shape], "n": len(left),
            "caption": SHAPE_CAPTIONS[shape],
        })

    lines: dict[tuple[Any, Any], int] = defaultdict(int)
    for f in left:
        if not str(f.get("opening_name") or "Unknown").startswith("Unknown"):
            lines[f.get("user_color"), f["opening_name"]] += 1
    if lines:
        (color, name), n = max(lines.items(), key=lambda kv: kv[1])
        if MIN_STAGE_N <= n < len(left):
            stages.append({
                "id": "opening", "label": _short_opening(name, limit=28), "n": n,
                "caption": (
                    f"{n} of them came out of the {_short_opening(name)} "
                    f"as {str(color).capitalize()}."
                ),
            })
    return stages


def _opening_split(
    openings: dict[str, Any], facts: list[dict[str, Any]]
) -> dict[str, Any]:
    def _rows(raw: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out = []
        for r in raw:
            n = int(r.get("n") or 0)
            if n < 2:
                continue
            score = r.get("score_pct")
            losses = _opening_losses(facts, r.get("opening"), r.get("color"))
            out.append({
                "opening": r.get("opening") or "Unknown opening",
                "eco": r.get("eco") or "",
                "color": r.get("color"),
                "n": n,
                "losses": losses,
                "loss_pct": round(losses / n, 3) if n else 0.0,
                "score_pct": score,
                "level": r.get("level"),
                "roi_score": (r.get("roi") or {}).get("roi_score") or 0.0,
            })
        # The practice board's order, so no page names a different worst line.
        out.sort(key=lambda r: (-r["roi_score"], -r["n"]))
        return out[:8]

    white = _rows(list(openings.get("as_white") or []))
    black = _rows(list(openings.get("as_black") or []))
    worst = max(
        (r for r in white + black if r["roi_score"] > 0 and r["n"] >= MIN_STAGE_N),
        key=lambda r: r["roi_score"], default=None,
    )
    return {"white": white, "black": black, "worst": worst}


def _opening_losses(facts: list[dict[str, Any]], name: Any, color: Any) -> int:
    return sum(
        1
        for f in facts
        if f.get("opening_name") == name
        and f.get("user_color") == color
        and f.get("outcome") == "loss"
    )


def _tactics(
    missed: dict[str, Any],
    facts: list[dict[str, Any]],
    practice: dict[str, Any],
    findings: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    rows = []
    for tag_row in list(missed.get("tags") or [])[:5]:
        n = int(tag_row.get("n") or 0)
        if n < 2:
            continue
        tag = str(tag_row.get("tag") or "")
        label = tactic_label(tag)
        found = by_id(findings, f"tactic:{tag}")
        theirs = (found or {}).get("evidence", {}).get("opponents")
        rows.append({
            "id": tag,
            "label": label,
            "n": n,
            "level": found["level"] if found else None,
            "caption": f"You missed {label} {n} times in these games."
            + (f" Your opponents missed them {theirs} times." if theirs is not None else ""),
            "moment": _moment_matching(facts, practice, tag=tag),
        })
    return rows


def _habits(findings: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What sets this player apart, apart from openings, tactics and phases,
    which have their own places on the page."""

    elsewhere = ("opening:", "tactic:", "phase:")
    return [
        {
            "id": f["id"],
            "title": f["title"] if f["level"] == "clear" else f"Maybe: {f['title']}",
            "caption": f["detail"],
            "n": f["n"],
            "level": f["level"],
        }
        for f in leaks(findings) if not f["id"].startswith(elsewhere)
    ][:5]


def _phase(
    move_quality: dict[str, Any], endgame: dict[str, Any], findings: list[dict[str, Any]]
) -> dict[str, Any]:
    rows = [
        {
            "id": p.get("phase"),
            "label": str(p.get("phase") or "").capitalize(),
            "accuracy": p.get("accuracy"),
            "moves": p.get("moves"),
        }
        for p in move_quality.get("by_phase") or []
    ]
    found = next((f for f in leaks(findings) if f["id"].startswith("phase:")), None)
    worst = found and next((r for r in rows if f"phase:{r['id']}" == found["id"]), None)
    if found and found["level"] == "clear":
        caption = f"{found['title']}. {found['detail']}"
    elif found:
        caption = f"Maybe: {found['title'][0].lower()}{found['title'][1:]}. {found['detail']}"
    else:
        # Nearly everybody is least accurate in the middlegame.
        caption = "No phase stands out from how your opponents played the same games."
    return {
        "rows": rows,
        "worst": worst,
        "caption": caption if rows else None,
        "endgame_reached": endgame.get("reached"),
        "endgame_reach_rate": endgame.get("reach_rate"),
    }


def _moment_from_fact(fact: dict[str, Any], *, caption: str | None = None) -> dict[str, Any] | None:
    miss = fact.get("biggest_miss") or {}
    fen = miss.get("fen")
    if not fen:
        return None
    san = miss.get("san") or ""
    best = miss.get("best_san") or ""
    opening = fact.get("opening_name") or ""
    opp = fact.get("opponent") or "Opponent"
    auto = caption or (
        f"You played {san} against {opp}"
        + (f" in the {opening}" if opening else "")
        + (f" — {best} was the move." if best else ".")
    )
    return {
        "fen": fen,
        "san": san,
        "best_san": best,
        "best_uci": miss.get("best_uci"),
        "played_uci": miss.get("move_uci"),
        # Carried so "Open game" can land on the move, not the first ply.
        "ply": miss.get("ply"),
        "game_id": fact.get("game_id"),
        "review_id": fact.get("review_id"),
        "user_color": fact.get("user_color"),
        "opponent": opp,
        "opening": opening,
        "outcome": fact.get("outcome"),
        "sparkline": fact.get("sparkline") or [],
        "caption": auto,
    }


def _moment_from_practice(item: dict[str, Any], fact: dict[str, Any] | None) -> dict[str, Any] | None:
    fen = item.get("fen")
    if not fen:
        return None
    san = item.get("san") or ""
    fact = fact or {}
    return {
        "fen": fen,
        "san": san,
        "best_san": item.get("best_san") or "",
        "best_uci": item.get("best_uci"),
        "played_uci": item.get("move_uci"),
        "ply": item.get("ply"),
        "game_id": item.get("game_id") or fact.get("game_id"),
        "review_id": item.get("review_id") or fact.get("review_id"),
        "user_color": item.get("user_color") or fact.get("user_color"),
        "opponent": item.get("opponent") or fact.get("opponent") or "Opponent",
        "opening": fact.get("opening_name") or "",
        "outcome": fact.get("outcome"),
        "sparkline": fact.get("sparkline") or [],
        "caption": f"You played {san}." if san else "A miss from your own games.",
    }


def _moments(
    facts: list[dict[str, Any]],
    practice: dict[str, Any],
    losses: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    by_review = {f.get("review_id"): f for f in facts}
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    for item in list(practice.get("items") or []):
        fact = by_review.get(item.get("review_id"))
        moment = _moment_from_practice(item, fact)
        if not moment:
            continue
        key = f"{moment['game_id']}:{moment.get('played_uci')}"
        if key in seen:
            continue
        seen.add(key)
        out.append(moment)
        if len(out) >= 6:
            break

    if len(out) < 4:
        ranked = sorted(
            losses,
            key=lambda f: float((f.get("biggest_miss") or {}).get("delta_w") or 0),
            reverse=True,
        )
        for fact in ranked:
            moment = _moment_from_fact(fact)
            if not moment:
                continue
            key = f"{moment['game_id']}:{moment.get('played_uci')}"
            if key in seen:
                continue
            seen.add(key)
            out.append(moment)
            if len(out) >= 8:
                break
    return out


def _moment_matching(
    facts: list[dict[str, Any]],
    practice: dict[str, Any],
    *,
    tag: str,
) -> dict[str, Any] | None:
    """The costliest position where this motif was missed, or no board at all."""

    item = next(
        (i for i in practice.get("items") or [] if tag in (i.get("tags") or [])), None
    )
    if item is None:
        return None
    by_review = {f.get("review_id"): f for f in facts}
    return _moment_from_practice(item, by_review.get(item.get("review_id")))


def _twin_games(facts: list[dict[str, Any]]) -> dict[str, Any] | None:
    wins = [f for f in facts if f.get("outcome") == "win"]
    losses = [f for f in facts if f.get("outcome") == "loss"]
    best: tuple[int, dict[str, Any], dict[str, Any]] | None = None
    for loss in losses:
        for win in wins:
            if win.get("opening_name") != loss.get("opening_name"):
                continue
            if win.get("user_color") != loss.get("user_color"):
                continue
            gap = abs(int(win.get("ply_count") or 0) - int(loss.get("ply_count") or 0))
            if best is None or gap < best[0]:
                best = (gap, win, loss)
    if best is None:
        return None
    _, win, loss = best
    win_m = _moment_from_fact(
        win,
        caption="Same opening as White." if win.get("user_color") == "white"
        else "Same opening as Black.",
    )
    loss_m = _moment_from_fact(loss)
    if not win_m or not loss_m:
        return None
    color = "White" if win.get("user_color") == "white" else "Black"
    return {
        "opening": win.get("opening_name"),
        "color": win.get("user_color"),
        "caption": (
            f"Same line as {color} — one win, one loss. "
            "The difference is the moment, not the opening."
        ),
        "win": win_m,
        "loss": loss_m,
    }


def _user_curve(fact: dict[str, Any]) -> list[float]:
    raw = [float(v) for v in (fact.get("sparkline") or []) if v is not None]
    if fact.get("user_color") == "black":
        return [1.0 - v for v in raw]
    return raw


def _mean_curve(series: list[list[float]]) -> list[float]:
    usable = [s for s in series if len(s) >= 2]
    if not usable:
        return []
    out: list[float] = []
    last = SPINE_POINTS - 1
    for i in range(SPINE_POINTS):
        vals: list[float] = []
        for s in usable:
            t = (i / last) * (len(s) - 1)
            lo = int(t)
            hi = min(lo + 1, len(s) - 1)
            frac = t - lo
            vals.append(s[lo] * (1 - frac) + s[hi] * frac)
        out.append(round(sum(vals) / len(vals), 4))
    return out


def _spine(facts: list[dict[str, Any]]) -> dict[str, Any]:
    all_c = [_user_curve(f) for f in facts]
    loss_c = [_user_curve(f) for f in facts if f.get("outcome") == "loss"]
    win_c = [_user_curve(f) for f in facts if f.get("outcome") == "win"]
    return {
        "all": _mean_curve(all_c),
        "losses": _mean_curve(loss_c),
        "wins": _mean_curve(win_c),
    }


def _not_the_reason(findings: list[dict[str, Any]]) -> list[str]:
    """Areas the games rule out. No data on an area means no line about it."""

    out = []
    for finding_id, line in RULED_OUT.items():
        found = by_id(findings, finding_id)
        if (
            found is not None and found["cost_at_most"] is not None
            and found["cost_at_most"] <= RULED_OUT_COST
        ):
            out.append(line)
    return out[:4]


def _verdict(
    *,
    games: int,
    wins: int,
    draws: int,
    losses_n: int,
    losses: list[dict[str, Any]],
    shapes: list[dict[str, Any]],
    worst_opening: dict[str, Any] | None,
    findings: list[dict[str, Any]],
    headline: dict[str, Any],
    sufficiency: dict[str, Any],
) -> dict[str, Any]:
    clear = leaks(findings, only_clear=True)
    return {
        "headline": (
            f"Of your last {games} games you lost {losses_n}."
            if games
            else "No games in this window yet."
        ),
        "diagnosis": _diagnosis(findings, shapes, losses, games),
        "confidence": "clear" if clear else "maybe" if leaks(findings) else "early",
        "record": {
            "games": games,
            "wins": wins,
            "draws": draws,
            "losses": losses_n,
        },
        "chips": _chips(losses, worst_opening, losses_n),
        "not_the_reason": _not_the_reason(findings),
        "elo_left": (headline.get("elo_left_on_board") or {}).get("points"),
        "sufficiency": sufficiency,
    }


def _chips(
    losses: list[dict[str, Any]], worst_opening: dict[str, Any] | None, losses_n: int
) -> list[dict[str, str]]:
    chips: list[dict[str, str]] = []
    if losses_n:
        black = sum(1 for f in losses if f.get("user_color") == "black")
        white = len(losses) - black
        chips.append(
            {"label": "as Black", "value": f"{black} of {losses_n} losses"}
            if black >= white
            else {"label": "as White", "value": f"{white} of {losses_n} losses"}
        )
    if worst_opening and worst_opening["n"] >= 5:
        chips.append({
            "label": f"Costliest as {str(worst_opening['color']).capitalize()}",
            "value": (
                f"{_short_opening(worst_opening['opening'], limit=28)} · "
                f"lost {worst_opening['losses']} of {worst_opening['n']}"
            ),
        })
    return chips


def _diagnosis(
    findings: list[dict[str, Any]],
    shapes: list[dict[str, Any]],
    losses: list[dict[str, Any]],
    games: int,
) -> str:
    clear = leaks(findings, only_clear=True)
    if clear:
        return f"{clear[0]['title']}. {clear[0]['detail']}"
    if not games:
        return "Generate a run to see why the games are going the other way."
    if len(losses) < MIN_LOSSES:
        return "Not enough losses in this window to name a pattern."
    text = "Nothing in how you play stands out from your opponents yet."
    if shapes and shapes[0]["n"] >= MIN_STAGE_N and shapes[0]["share"] >= 0.4:
        top = shapes[0]
        text = (
            f"{top['n']} of your {len(losses)} losses went the same way. {top['caption']} "
            "Whether that is a habit or just these games needs more of them."
        )
    return text


def _how_you_win(
    findings: list[dict[str, Any]],
    moments: list[dict[str, Any]],
    practice: dict[str, Any],
    tactics: list[dict[str, Any]],
    view: dict[str, Any],
) -> dict[str, Any]:
    fixes: list[dict[str, Any]] = []
    pool = [m for m in moments if m.get("fen")]
    for leak in leaks(findings, only_clear=True)[:3]:
        related = pool[:2]
        if leak["id"].startswith("tactic:"):
            related = [
                t["moment"] for t in tactics if f"tactic:{t['id']}" == leak["id"] and t["moment"]
            ]
        fixes.append({
            "id": leak["id"], "title": leak["title"], "why": leak["detail"],
            "promise": _fix_promise(leak), "practice": leak["practice"],
            "n": leak["n"], "moments": related,
        })
        pool = [m for m in pool if m not in related]

    # Facts about these games are worth acting on whatever the statistics say.
    repeats = view.get("repeats") or []
    if repeats:
        top = repeats[0]
        fixes.append({
            "id": "repeats", "title": "Fix the positions you keep getting wrong",
            "why": (
                f"You reached the same position {top['times']} times and slipped every time."
                if len(repeats) == 1 else
                f"{len(repeats)} positions came up more than once and went wrong each time."
            ),
            "promise": "Learn one move for each and that loss cannot repeat itself.",
            "practice": "mistakes", "n": len(repeats),
            "moments": [_moment_from_spot(r) for r in repeats[:2]],
        })
    n = len(practice.get("items") or [])
    if n and len(fixes) < 3:
        fixes.append({
            "id": "mistakes", "title": "Drill the misses from your own games",
            "why": "These are positions you have had on the board, with a better move available.",
            "promise": f"{n} positions, the costliest first.",
            "practice": "mistakes", "n": n, "moments": pool[:2],
        })
    return {
        "fixes": fixes[:3],
        "strengths": [
            {"title": f["title"], "detail": f["detail"]}
            for f in findings if f["kind"] == "strength" and f["level"] == "clear"
        ][:4],
    }


def _moment_from_spot(spot: dict[str, Any]) -> dict[str, Any]:
    return {
        "fen": spot["fen"], "san": spot["san"], "best_san": spot.get("best_san") or "",
        "best_uci": spot.get("best_uci"), "played_uci": spot.get("move_uci"),
        "ply": spot["ply"], "game_id": spot["game_id"], "review_id": spot.get("review_id"),
        "user_color": spot.get("user_color"), "opponent": spot.get("opponent") or "Opponent",
        "opening": "", "outcome": None, "sparkline": [],
        "caption": f"You played {' and '.join(spot.get('played') or [spot['san']])} here.",
    }


_PROMISES = {
    "forced": "Forced Lines trains exactly this: finish the calculation before you move.",
    "puzzles": "Filtered puzzles on this one motif, until you see it without looking for it.",
    "openings": "Replay your games in it, choose one move for the position where it turns, and drill that.",
    "endgame": "The Endgame Arena deals positions like these against an opponent at your level.",
    "convert": "The Endgame Arena's winning positions ask for one thing: bring the point home.",
    "evalhold": "Eval Hold gives you quiet positions to keep level, move after move.",
    "rest": "No drilling needed. This one is about when you play, not how.",
}


def _fix_promise(leak: dict[str, Any]) -> str:
    return _PROMISES.get(
        leak["practice"], "Work through the positions from your own games, costliest first."
    )


def user_facing_strings(narrative: dict[str, Any]) -> list[str]:
    """Strings a player can read — used by the jargon guard."""

    out: list[str] = []

    def take(value: Any, keys: tuple[str, ...]) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if k in keys and isinstance(v, str):
                    out.append(v)
                else:
                    take(v, keys)
        elif isinstance(value, list):
            for item in value:
                take(item, keys)

    take(
        narrative,
        (
            "headline",
            "diagnosis",
            "caption",
            "title",
            "why",
            "promise",
            "label",
            "reason",
            "detail",
            "value",
        ),
    )
    out.extend(narrative.get("verdict", {}).get("not_the_reason") or [])
    return [s for s in out if s]


def contains_jargon(narrative: dict[str, Any]) -> list[str]:
    hits = []
    for text in user_facing_strings(narrative):
        lower = text.lower()
        for token in BANNED_JARGON:
            if token.lower() in lower or token in text:
                hits.append(f"{token!r} in {text!r}")
    return hits
