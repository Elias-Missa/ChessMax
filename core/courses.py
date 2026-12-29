"""Every lesson of the site, in one form, whatever it is about.

================  ==============================================  =======================
Key               About                                           Made from
================  ==============================================  =======================
``front``         an ending (``core/lessons.py``)                 the exact tables
``plan-…``        a pawn structure, for one side                  ``plan_positions.json``
``attack-…``      an attack on the king                           ``attack_positions.json``
``theme-…``       a tactical theme                                the same
``opening-…``     what an opening leads to, for one colour        the same, and the first
================  ==============================================  =======================

The texts are written by hand (``lessons.json``, ``structures.json``,
``plan_lessons.json``, ``attack_lessons.json``). The boards are made by the
scripts, which let the tables or Stockfish judge them, so nothing here needs an
engine. A question is one of three: it has a ``result`` that must be kept, a list
of ``wrong`` moves with what they cost, or a ``line`` to find move by move.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path
from typing import Any

import chess

from core import lessons, openings, structures
from core.grading import GOOD_MAX
from core.lessons import board_of

_CONSTANTS = Path(__file__).resolve().parent / "constants"
KINDS = ("structure", "attack", "opening", "theme", "ending")
#: Moves to guess in the master game of a structure.
GUESSES = 5
#: Moves of one's own when a structure is played on.
PLAY_MOVES = 8


def _read(name: str) -> dict[str, Any]:
    return json.loads((_CONSTANTS / name).read_text(encoding="utf-8"))


@cache
def _plans() -> dict[str, Any]:
    return _read("plan_positions.json")


@cache
def _plan_texts() -> dict[str, Any]:
    return _read("plan_lessons.json")["structures"]


@cache
def _attacks() -> dict[str, Any]:
    return _read("attack_positions.json")


@cache
def _attack_texts() -> dict[str, dict[str, Any]]:
    data = _read("attack_lessons.json")
    return {f"{kind}-{one['key']}": {**one, "kind": kind} for kind in ("attack", "theme") for one in data[kind]}


@cache
def _master_games() -> dict[tuple[str, str], list[dict[str, Any]]]:
    out: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for game in _read("structure_games.json")["games"]:
        out.setdefault((game["structure"], game["side"]), []).append(game)
    return out


def _other(color: str) -> str:
    return "black" if color == "white" else "white"


def plan_key(structure: str, side: str) -> str:
    return f"plan-{structure}-{side}"


def opening_key(name: str, color: str) -> str:
    return f"opening-{openings.tag(name)}-{color}"


# --------------------------------------------------------------------------- #
# The lessons                                                                  #
# --------------------------------------------------------------------------- #


@cache
def catalog() -> dict[str, dict[str, Any]]:
    """Every lesson by key: ``kind``, ``name``, ``goal``, ``rule``, ``color``, ``fen`` and
    ``parts``, the steps it has."""

    out: dict[str, dict[str, Any]] = {}
    for structure, one in structures.structures().items():
        for side in structures.SIDES:
            made = _plans()["sides"][f"{structure}:{side}"]
            text, owner = _plan_texts()[structure][side], made["owner"]
            key = plan_key(structure, side)
            out[key] = {
                "kind": "structure", "name": text["name"], "goal": text["goal"], "rule": text["rule"],
                "about": one["name"], "color": owner if side == "with" else _other(owner),
                "fen": made["examples"][0]["fen"], "structure": structure, "side": side, "owner": owner,
                "parts": [
                    "before", "idea", *(["game"] if (structure, side) in _master_games() else []),
                    *(["play"] if made["play"] else []), "after",
                ],
            }
    for key, text in _attack_texts().items():
        made = _attacks()["lessons"][key]
        out[key] = {
            "kind": text["kind"], "name": text["name"], "goal": text["goal"], "rule": text["rule"],
            "color": "white", "fen": made["steps"][0]["fen"], "parts": ["before", "idea", "after"],
        }
    for place, made in _attacks()["openings"].items():
        name, color = place.split("|")
        first = made["structures"][0] if made["structures"] else None
        rule = (
            _plan_texts()[first["structure"]]["with" if first["owner"] == color else "against"]["rule"]
            if first else _attack_texts()[f"attack-{made['attacks'][0]['attack']}"]["rule"]
        )
        out[opening_key(name, color)] = {
            "kind": "opening", "name": name, "color": color, "rule": rule, "opening": name, "place": place,
            "goal": f"The attacks and pawn plans that come up when you play this as {color.capitalize()}.",
            "fen": (first or made["attacks"][0])["fen"], "parts": ["before", "idea", "after"],
        }
    for key, one in lessons.lessons().items():
        out[key] = {
            "kind": "ending", "name": one["name"], "goal": one["goal"], "rule": one["rule"],
            "color": "white" if chess.Board(one["drill"]["fen"]).turn else "black", "fen": one["drill"]["fen"],
            "parts": ["before", "idea", "game", "play", "after"],
        }
    return {key: {"key": key, **one} for key, one in out.items()}


def of_kind(kind: str) -> list[str]:
    return [key for key, one in catalog().items() if one["kind"] == kind]


# --------------------------------------------------------------------------- #
# Questions                                                                    #
# --------------------------------------------------------------------------- #


def _tactic(one: dict[str, Any]) -> dict[str, Any]:
    line = one["line"].split()
    return {"fen": one["fen"], "line": line, "best": line[0], "openings": one["openings"], "id": one["id"]}


@cache
def questions(key: str) -> list[dict[str, Any]]:
    """The boards a lesson can ask about. ``KeyError`` for an unknown lesson."""

    lesson = catalog()[key]
    if lesson["kind"] == "ending":
        return lessons.questions(key)
    if lesson["kind"] == "structure":
        out = []
        for one in _plans()["sides"][f"{lesson['structure']}:{lesson['side']}"]["questions"]:
            wrong = {}
            for part in one["wrong"].split():
                move, loss, reply = part.split(":")
                wrong[move] = {"loss": int(loss), "reply": reply or None}
            plans = structures.describe(lesson["structure"], lesson["side"], one["owner"] == "white")["plans"]
            out.append({
                "fen": one["fen"], "keeps": one["keeps"], "best": one["best"], "wrong": wrong,
                "plan": plans[one["plan"]],
            })
        return out
    if lesson["kind"] == "opening":
        return [_tactic(one) for one in _attacks()["openings"][lesson["place"]]["questions"]]
    return [_tactic(one) for one in _attacks()["lessons"][key]["questions"]]


@cache
def _by_board() -> dict[str, dict[str, Any]]:
    return {board_of(q["fen"]): {**q, "lesson": key} for key in catalog() for q in questions(key)}


def question_at(fen: str) -> dict[str, Any] | None:
    """The question on this board, with its ``lesson``."""

    return _by_board().get(board_of(fen))


def moves_known(fen: str) -> dict[str, Any] | None:
    """The question on this board if every right move of it is stored (``keeps``)."""

    known = question_at(fen)
    return known if known and "keeps" in known else None


# --------------------------------------------------------------------------- #
# Reading                                                                      #
# --------------------------------------------------------------------------- #


def _step(text: str, fen: str, moves: list[str] | None = None, **more: Any) -> dict[str, Any]:
    return {
        "text": text, "fen": fen, "moves": moves or [], "marks": [], "ask": False, "after": None, "keeps": None,
        "best": None, "wrong": None, **more,
    }


def _from_game(one: dict[str, Any]) -> dict[str, Any]:
    return {k: one[k] for k in ("white", "black", "event", "date", "url")}


def _sans(fen: str, *moves: str) -> list[str]:
    board, out = chess.Board(fen), []
    for uci in moves:
        out.append(board.san(chess.Move.from_uci(uci)))
        board.push_uci(uci)
    return out


def steps(key: str) -> list[dict[str, Any]]:
    """What the reading shows: a text, a board, moves that are played on it, or a move
    to find (``ask``)."""

    lesson = catalog()[key]
    return {
        "ending": _ending_steps, "structure": _structure_steps, "opening": _opening_steps,
        "attack": _attack_steps, "theme": _attack_steps,
    }[lesson["kind"]](lesson)


def _ending_steps(lesson: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for step in lessons.lessons()[lesson["key"]]["steps"]:
        board = chess.Board(step["fen"])
        moves, line = [], board.copy()
        for san in step.get("moves", "").split():
            moves.append(line.parse_san(san).uci())
            line.push_uci(moves[-1])
        out.append(_step(
            step.get("text") or step["ask"], step["fen"], moves, marks=step.get("marks", []), ask="ask" in step,
            after=step.get("after"), keeps=lessons.checked()[board_of(step["fen"])].get("keeps"),
            best=board.parse_san(step["best"]).uci() if "best" in step else None,
            wrong=board.parse_san(step["wrong"]).uci() if "wrong" in step else None,
        ))
    return out


def picture(structure: str, owner: str) -> str:
    return structures.worded(_plan_texts()[structure]["picture"], owner == "white")


def _marks(structure: str, owner: str) -> list[str]:
    pawns = structures.pawns(structure, owner == "white")
    return [*pawns["white"], *pawns["black"]]


def _structure_steps(lesson: dict[str, Any]) -> list[dict[str, Any]]:
    structure, side, owner = lesson["structure"], lesson["side"], lesson["owner"]
    made = _plans()["sides"][f"{structure}:{side}"]
    plans = structures.describe(structure, side, owner == "white")["plans"]
    first = made["examples"][0]
    out = [_step(picture(structure, owner), first["fen"], marks=_marks(structure, owner), source=_from_game(first))]
    out += [
        _step(plans[one["plan"]], one["fen"], one["moves"], source=_from_game(one)) for one in made["examples"]
    ]
    if one := made["careful"]:
        wrong, reply = _sans(one["fen"], *one["line"][:2])
        best = _sans(one["fen"], one["best"])[0]
        out.append(_step(
            f"Not every time, though. Here {wrong} is a mistake: {reply} answers it. {best} was right.",
            one["fen"], one["line"], wrong=one["wrong"], best=one["best"], loss=one["loss"],
        ))
    if one := made["ask"]:
        out.append(_step(
            "Now you. Which move fits here?", one["fen"], ask=True, keeps=one["keeps"], best=one["best"],
            after=plans[one["plan"]],
        ))
    return out


def _attack_steps(lesson: dict[str, Any]) -> list[dict[str, Any]]:
    text, made = _attack_texts()[lesson["key"]], _attacks()["lessons"][lesson["key"]]
    out = []
    for words, one in zip(text["steps"], made["steps"]):
        line = one["line"].split()
        if "after" in words:
            if made["careful"]:
                bad = made["careful"]
                out.append(_step(text["careful"], bad["fen"], bad["moves"], source=_from_game(bad)))
            out.append(_step(
                words["text"], one["fen"], line, ask=True, keeps=[line[0]], best=line[0], after=words["after"],
            ))
        else:
            out.append(_step(words["text"], one["fen"], line, puzzle=one["id"]))
    return out


def _part(share: float) -> str:
    """``1 in 4`` of a share, as people say it."""

    return "most" if share > 0.5 else f"about 1 in {round(1 / share)}"


def _opening_steps(lesson: dict[str, Any]) -> list[dict[str, Any]]:
    made, color = _attacks()["openings"][lesson["place"]], lesson["color"]
    out = []
    for one in made["structures"]:
        key = plan_key(one["structure"], "with" if one["owner"] == color else "against")
        out.append(_step(
            f"These pawns stand in {_part(one['share'])} of the tournament games with this opening. "
            f"{picture(one['structure'], one['owner'])}",
            one["fen"], marks=_marks(one["structure"], one["owner"]), source=_from_game(one),
            link={"lesson": key, "name": catalog_name(key)},
        ))
    for one in made["attacks"]:
        key = f"attack-{one['attack']}"
        short = structures.worded(_attack_texts()[key]["short"], color == "white")
        often = f" It comes up {one['times']:g} times as often as in other openings." if one["times"] >= 1.5 else ""
        out.append(_step(
            f"{short}{often}", one["fen"], one["line"].split(), puzzle=one["id"],
            link={"lesson": key, "name": _attack_texts()[key]["name"]},
        ))
    return out


def catalog_name(key: str) -> str:
    _, structure, side = key.split("-")
    return str(_plan_texts()[structure][side]["name"])


def quote(key: str) -> str | None:
    return lessons.lessons()[key].get("quote") if key in lessons.lessons() else None


def often(key: str) -> dict[str, Any] | None:
    """How often it came up: for an ending who had to do what, for the rest from which openings."""

    lesson = catalog()[key]
    if lesson["kind"] == "ending":
        return {**lessons.seen(key), "side": "strong" if lessons.ASKS[key][0] else "weak"}
    if lesson["kind"] == "structure":
        return {
            "games": _plans()["sides"][f"{lesson['structure']}:{lesson['side']}"]["games"],
            "of": _plans()["games_read"], "from": _plans()["from"][lesson["structure"]],
        }
    if lesson["kind"] == "attack":
        return {"openings": _attacks()["lessons"][key]["often"]}
    return None


def leads_to(opening: str) -> list[tuple[str, str, float]]:
    """``(structure, owner, share)`` for an opening, or for its family when it is rare."""

    known = _plans()["openings"]
    one = known.get(openings.variation(opening)) or known.get(openings.family(opening)) or {"to": []}
    return [(key, owner, share) for key, owner, share in one["to"]]


# --------------------------------------------------------------------------- #
# The game and the exercise                                                    #
# --------------------------------------------------------------------------- #


@cache
def game(key: str) -> dict[str, Any]:
    """A game to follow, with the moves to guess: ``asks`` at a move, and what ``keeps``."""

    lesson = catalog()[key]
    if lesson["kind"] == "ending":
        return {**lessons.game(key), "note": lessons.lessons()[key]["game"]["note"], "source": "broadcast"}
    some = _master_games()[lesson["structure"], lesson["side"]]
    one = next((g for g in some if g["color"] == lesson["color"]), some[0])
    asked = one["questions"][:GUESSES]
    # A few moves of run-up, so the position does not come from nowhere.
    start = max(0, asked[0]["ply"] - 4)
    moves, board = one["moves"].split(), chess.Board()
    for uci in moves[:start]:
        board.push_uci(uci)
    asks = []
    for q in asked:
        losses = {m: int(n) for m, n in (pair.split(":") for pair in q["losses"].split())}
        keeps = [m for m, loss in losses.items() if loss <= GOOD_MAX]
        played = moves[q["ply"]]
        asks.append({"at": q["ply"] - start, "keeps": keeps if played in keeps else [played, *keeps]})
    end = asked[-1]["ply"] + 1
    return {
        "fen": board.fen(), "moves": moves[start:end], "asks": asks, "color": one["color"],
        "white": one["white"], "black": one["black"], "event": one["event"], "date": str(one["year"]),
        "result": one["result"], "source": "masters",
        "note": f"{one['white'].split(',')[0]} against {one['black'].split(',')[0]}. Watch for the plans you just saw.",
    }


def drill(key: str) -> dict[str, Any]:
    """The exercise that is played out."""

    lesson = catalog()[key]
    if lesson["kind"] == "ending":
        one = lessons.lessons()[key]["drill"]
        return {k: one.get(k) for k in ("fen", "goal", "moves", "text")}
    made = _plans()["sides"][f"{lesson['structure']}:{lesson['side']}"]["play"]
    return {
        "fen": made["fen"], "goal": "plan", "moves": PLAY_MOVES,
        "text": f"Play {PLAY_MOVES} good moves with these pawns. Stockfish answers.",
    }


__all__ = [
    "KINDS", "PLAY_MOVES", "catalog", "drill", "game", "leads_to", "moves_known", "of_kind", "often", "opening_key",
    "plan_key", "question_at", "questions", "quote", "steps",
]
