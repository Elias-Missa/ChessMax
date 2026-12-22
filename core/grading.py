"""How much a move cost, and what that is called. One table for the whole app.

Losses are in win-probability **points** (0-100). The review, Insights, the
narrative and the mistakes trainer all read their cut-offs from here, so a
"blunder" on one page is a "blunder" on every other.
"""

from __future__ import annotations

from typing import Literal

EXCELLENT_MAX = 2.0
GOOD_MAX = 5.0
INACCURACY_MAX = 10.0
MISTAKE_MAX = 20.0

#: Lower edges, for code that asks "was this at least a ...".
INACCURACY_MIN = GOOD_MAX
MISTAKE_MIN = INACCURACY_MAX
BLUNDER_MIN = MISTAKE_MAX

LossLabel = Literal["best", "excellent", "good", "inaccuracy", "mistake", "blunder"]


def label_for_loss(loss: float, *, played_best: bool = False) -> LossLabel:
    """Name a loss. The engine's own first choice is always ``best``."""

    if played_best:
        return "best"
    if loss <= EXCELLENT_MAX:
        return "excellent"
    if loss <= GOOD_MAX:
        return "good"
    if loss <= INACCURACY_MAX:
        return "inaccuracy"
    if loss <= MISTAKE_MAX:
        return "mistake"
    return "blunder"


def is_blunder(loss: float | None) -> bool:
    return loss is not None and loss > BLUNDER_MIN
