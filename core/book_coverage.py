"""How much of what a player will really face a repertoire answers.

Follow a game down the repertoire: at the player's own turn it takes the chosen
move, at the opponent's it splits by how often each reply is played. A game
that arrives somewhere the repertoire has no move for is out of book, and the
chance of that happening there is the size of the gap.

A goal of "once in 100 games" ends the search: a position rarer than that needs
no answer, so a repertoire can be finished. Completion is how far the average
game gets towards that before it leaves the repertoire. A gap that comes up with
chance ``p`` is ``log(1/p) / log(goal)`` of the way there: nothing at the first
move, everything at the goal. It grows with every answer, and reaches 100% only
when no gap commoner than the goal is left.

Positions are keyed, not moves, so two move orders into one position add their
chances up.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field

#: How often each reply is played at a position, or ``None`` when nobody knows.
Shares = Mapping[str, float]


@dataclass(frozen=True)
class Spot:
    """One position of a repertoire and the moves saved in it, in order."""

    key: str
    fen: str
    mine: bool
    moves: tuple[tuple[str, str], ...] = ()  # (uci, key of the position after it)


@dataclass(frozen=True)
class Gap:
    """A position that comes up and has no move saved.

    ``uci`` is the opponent's reply that leads out of the repertoire from
    ``key``; without one the player has no move at ``key`` itself.
    """

    key: str
    uci: str | None
    chance: float


@dataclass
class Coverage:
    complete: float | None
    #: Chance of reaching each position of the repertoire.
    reach: dict[str, float] = field(default_factory=dict)
    gaps: list[Gap] = field(default_factory=list)
    #: Chance of ending where nobody knows what opponents play.
    unknown: float = 0.0
    #: Those positions, likeliest first: ask about these next.
    ask: list[str] = field(default_factory=list)
    #: The player's own moves a game lasts inside the repertoire, on average.
    depth: float = 0.0


def measure(
    spots: Mapping[str, Spot],
    root: str,
    shares_of: Callable[[str], Shares | None],
    *,
    goal: int,
    root_mine: bool = True,
) -> Coverage:
    """Walk the repertoire from ``root``. ``goal`` is "once in this many games"."""

    floor = 1.0 / max(1, goal)
    out = Coverage(complete=None)
    if root not in spots:
        # Nothing saved: every game leaves the repertoire at once.
        shares = None if root_mine else shares_of(root)
        out.gaps = [Gap(root, None, 1.0)] if root_mine else [
            Gap(root, uci, share) for uci, share in (shares or {}).items() if share >= floor
        ]
        out.gaps.sort(key=lambda g: -g.chance)
        out.complete = 0.0
        out.reach = {root: 1.0}
        if shares is None and not root_mine:
            out.ask, out.unknown = [root], 1.0
        return out

    reach = {root: 1.0}
    asked: list[tuple[float, str]] = []
    for key in _parents_first(spots, root):
        chance = reach.get(key, 0.0)
        spot = spots[key]
        if spot.mine:
            if not spot.moves:
                if chance >= floor:
                    out.gaps.append(Gap(key, None, chance))
                continue
            out.depth += chance
            for _, child in spot.moves:
                reach[child] = reach.get(child, 0.0) + chance / len(spot.moves)
            continue
        if chance < floor:
            # Rare enough. Saved replies below it still count as reached.
            for _, child in spot.moves:
                reach.setdefault(child, 0.0)
            continue
        shares = shares_of(key)
        if shares is None:
            out.unknown += chance
            asked.append((chance, key))
            # Splitting evenly keeps what is saved below in the walk.
            for _, child in spot.moves:
                reach[child] = reach.get(child, 0.0) + chance / len(spot.moves)
            continue
        saved = dict(spot.moves)
        for uci, share in shares.items():
            faced = chance * share
            child = saved.get(uci)
            if child is not None:
                reach[child] = reach.get(child, 0.0) + faced
            elif faced >= floor:
                out.gaps.append(Gap(key, uci, faced))
        for uci, child in spot.moves:
            if uci not in shares:
                reach.setdefault(child, 0.0)

    out.gaps.sort(key=lambda g: (-g.chance, g.key, g.uci or ""))
    out.ask = [key for _, key in sorted(asked, key=lambda pair: -pair[0])]
    out.reach = reach
    # More than half of it unknown is not a number worth showing.
    if out.unknown <= 0.5:
        out.complete = completion([g.chance for g in out.gaps], goal=goal)
    return out


def completion(gaps: Sequence[float], *, goal: int, entry: float = 1.0) -> float:
    """How complete a repertoire with these gaps is, from a part met ``entry`` of the time."""

    whole = math.log(max(entry * goal, 1.0))
    if whole <= 0 or entry <= 0:
        return 0.0 if gaps else 1.0
    missing = sum(p * (1 - min(1.0, math.log(max(entry / p, 1.0)) / whole)) for p in gaps if p > 0)
    return min(1.0, max(0.0, 1.0 - missing / entry))


def _parents_first(spots: Mapping[str, Spot], root: str) -> list[str]:
    """Every position under ``root``, each after all the ways into it."""

    done: list[str] = []
    state = {root: 1}  # 1 = being walked, 2 = finished
    stack = [(root, iter(spots[root].moves))]
    while stack:
        key, moves = stack[-1]
        for _, child in moves:
            # A position already being walked is a repetition; going round it
            # again would never end.
            if child in spots and child not in state:
                state[child] = 1
                stack.append((child, iter(spots[child].moves)))
                break
        else:
            state[key] = 2
            done.append(key)
            stack.pop()
    return done[::-1]


def best_line(
    spots: Mapping[str, Spot], root: str, worth: Mapping[str, float]
) -> list[tuple[str, str]]:
    """The line from ``root`` that passes the most ``worth``: ``(key, uci)`` pairs.

    It stops at the last position worth anything, so practice does not run on
    through moves nobody needs to be asked.
    """

    if root not in spots:
        return []
    best: dict[str, float] = {}
    step: dict[str, tuple[str, str]] = {}
    for key in reversed(_parents_first(spots, root)):
        options = [(best.get(child, 0.0), -i, uci, child)
                   for i, (uci, child) in enumerate(spots[key].moves)]
        top = max(options, default=None)
        best[key] = worth.get(key, 0.0) + (top[0] if top else 0.0)
        if top and top[0] > 0:
            step[key] = (top[2], top[3])
    line: list[tuple[str, str]] = []
    key, seen = root, set()
    while key in step and key not in seen:
        seen.add(key)
        uci, child = step[key]
        line.append((key, uci))
        key = child
    if worth.get(key, 0.0) > 0 and spots.get(key) and spots[key].moves:
        line.append((key, spots[key].moves[0][0]))
    return line


def under(spots: Mapping[str, Spot], key: str) -> set[str]:
    """``key`` and every position the repertoire reaches from it."""

    seen: set[str] = set()
    todo: list[str] = [key]
    while todo:
        here = todo.pop()
        if here in seen or here not in spots:
            continue
        seen.add(here)
        todo.extend(child for _, child in spots[here].moves)
    return seen


def path_to(spots: Mapping[str, Spot], roots: Sequence[str], key: str) -> list[str] | None:
    """The shortest saved way to ``key``, as moves from whichever root reaches it."""

    came: dict[str, tuple[str, str] | None] = {root: None for root in roots}
    todo = list(roots)
    for here in todo:
        if here == key:
            break
        for uci, child in spots[here].moves if here in spots else ():
            if child not in came:
                came[child] = (here, uci)
                todo.append(child)
    if key not in came:
        return None
    path: list[str] = []
    at = came[key]
    while at is not None:
        path.append(at[1])
        at = came[at[0]]
    return path[::-1]


__all__ = ["Coverage", "Gap", "Shares", "Spot", "best_line", "completion", "measure", "path_to", "under"]
