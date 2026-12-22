"""When to show a practice item again: the FSRS-5 memory model.

Every item has a *stability* (days until recall drops to 90%) and a
*difficulty* (1-10). A correct answer stretches the stability, more so when the
item was nearly forgotten; a miss cuts it and brings the item back in minutes.

The weights are the published FSRS-5 defaults, fitted by its authors on a large
set of flashcard reviews. They are **not** fitted to chess positions; the
``practice_reviews`` table keeps the history a refit would need.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import datetime, timedelta

W = (
    0.40255, 1.18385, 3.173, 15.69105, 7.1949, 0.5345, 1.4604, 0.0046, 1.54575,
    0.1192, 1.01925, 1.9395, 0.11, 0.29605, 2.2698, 0.2315, 2.9898, 0.51655, 0.6621,
)
_DECAY = -0.5
_FACTOR = 0.9 ** (1 / _DECAY) - 1

#: A missed item comes back in the same sitting.
RELEARN_AFTER = timedelta(minutes=10)
MAX_INTERVAL_DAYS = 365
_AGAIN, _GOOD = 1, 3


@dataclass(frozen=True)
class Memory:
    stability: float
    difficulty: float

    def recall(self, elapsed_days: float) -> float:
        """Chance of still knowing it after ``elapsed_days``."""

        return (1 + _FACTOR * max(0.0, elapsed_days) / self.stability) ** _DECAY


def _first_difficulty(grade: int) -> float:
    return _clamp(W[4] - math.exp(W[5] * (grade - 1)) + 1)


def _clamp(value: float) -> float:
    return min(max(value, 1.0), 10.0)


def review(memory: Memory | None, *, remembered: bool, elapsed_days: float) -> Memory:
    """The memory after one answer."""

    grade = _GOOD if remembered else _AGAIN
    if memory is None:
        return Memory(max(W[grade - 1], 0.1), _first_difficulty(grade))

    s, d = memory.stability, memory.difficulty
    step = -W[6] * (grade - 3)
    moved = d + (10.0 - d) * step / 9.0
    difficulty = _clamp(W[7] * _first_difficulty(4) + (1 - W[7]) * moved)

    if elapsed_days < 1.0:
        # Same day: practice within one sitting proves little about next week.
        stability = s * math.exp(W[17] * (grade - 3 + W[18]))
    elif remembered:
        r = memory.recall(elapsed_days)
        stability = s * (
            1 + math.exp(W[8]) * (11 - d) * s ** -W[9] * (math.exp((1 - r) * W[10]) - 1)
        )
    else:
        r = memory.recall(elapsed_days)
        stability = min(
            W[11] * d ** -W[12] * ((s + 1) ** W[13] - 1) * math.exp((1 - r) * W[14]),
            s / math.exp(W[17] * W[18]),
        )
    return Memory(max(stability, 0.1), difficulty)


def next_due(memory: Memory, *, remembered: bool, now: datetime) -> datetime:
    if not remembered:
        return now + RELEARN_AFTER
    days = min(max(round(memory.stability), 1), MAX_INTERVAL_DAYS)
    return now + timedelta(days=days)


__all__ = ["MAX_INTERVAL_DAYS", "Memory", "RELEARN_AFTER", "W", "next_due", "review"]
