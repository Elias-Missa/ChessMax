"""Clock readings from a PGN: seconds left, seconds spent, seconds expected."""

from __future__ import annotations

import re
from dataclasses import dataclass

import chess.pgn

_CLK_RE = re.compile(r"\[%clk\s+(\d+):(\d+):(\d+(?:\.\d+)?)\]")
_TC_RE = re.compile(r"^(\d+)(?:\+(\d+(?:\.\d+)?))?$")

#: Moves a player still expects to make. What is left on the clock, shared over
#: these, is the usual pace. PLACEHOLDER, a common rule of thumb.
EXPECTED_MOVES_LEFT = 30


@dataclass(frozen=True)
class MoveTime:
    left: float | None = None
    """Seconds on the mover's clock after the move."""
    spent: float | None = None
    expected: float | None = None
    """The usual pace with the time that was left before the move."""


def parse_time_control(text: object) -> tuple[float | None, float]:
    """``"180+2"`` -> ``(180, 2)``. Daily and unknown controls have no base."""

    match = _TC_RE.match(str(text or "").strip())
    if match is None:
        return None, 0.0
    return float(match.group(1)), float(match.group(2) or 0.0)


def low_clock_seconds(time_control: object) -> float:
    """What counts as time trouble: under a tenth of the starting time."""

    base, _ = parse_time_control(time_control)
    return base * 0.10 if base else 20.0


def move_times(game: chess.pgn.Game | None) -> list[MoveTime]:
    """One entry per mainline ply. Fields are ``None`` when the PGN has no clock.

    The increment is added back: a player who drops from 60 to 59 seconds with a
    2 second increment spent 3 seconds, not 1.
    """

    if game is None:
        return []
    base, increment = parse_time_control(game.headers.get("TimeControl"))
    before: list[float | None] = [base, base]
    out: list[MoveTime] = []
    node = game
    ply = 0
    while node.variations:
        node = node.variation(0)
        match = _CLK_RE.search(node.comment or "")
        side = ply % 2
        ply += 1
        if match is None:
            before[side] = None
            out.append(MoveTime())
            continue
        left = int(match[1]) * 3600 + int(match[2]) * 60 + float(match[3])
        previous = before[side]
        before[side] = left
        if previous is None:
            out.append(MoveTime(left=left))
            continue
        spent = previous + increment - left
        out.append(MoveTime(
            left=left,
            # A clock that went up (time added by the opponent) says nothing.
            spent=spent if spent >= 0 else None,
            expected=previous / EXPECTED_MOVES_LEFT + increment,
        ))
    return out
