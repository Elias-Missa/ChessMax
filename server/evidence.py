"""How sure a finding is. Pure arithmetic, no chess.

A report looks at dozens of openings, phases, pieces and hours at once, so a few
will look bad by luck alone. Three things keep luck out of the wording:

* The unit is the **game**. Forty moves of one bad game are one bad game, so
  errors are measured by leaving out one game at a time (a jackknife).
* The number of checks is corrected for (Benjamini-Hochberg).
* Each finding ends in one of three levels, and only ``clear`` may be stated as
  a fact about the player.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from statistics import fmean, pvariance

CLEAR = "clear"
MAYBE = "maybe"
EARLY = "early"

#: Share of the findings called clear that may be chance. Not fitted: 5% is the
#: usual bar. A player with no habits then gets a clear finding in at most about
#: one report in twenty (see tests/puzzles/test_findings_noise.py).
CLEAR_FALSE_SHARE = 0.05
#: Worth keeping an eye on, never worth stating.
MAYBE_FALSE_SHARE = 0.30


@dataclass(frozen=True)
class Estimate:
    """A difference, its standard error, and how likely chance is to make it."""

    value: float
    se: float
    p: float
    n: int
    level: str = EARLY

    @property
    def low(self) -> float:
        return self.value - 1.96 * self.se

    @property
    def high(self) -> float:
        return self.value + 1.96 * self.se

    def games_needed(self) -> int | None:
        """Games in total that would settle it, if the difference is real."""

        if not self.value or not self.se:
            return None
        ratio = 3.4 / (abs(self.value) / self.se)
        return None if ratio <= 1 else int(math.ceil(self.n * ratio * ratio))


def two_sided_p(t: float, dof: float) -> float:
    """Chance of a Student-t value at least this far from zero."""

    t = min(abs(t), 60.0)
    if dof <= 0:
        return 1.0
    log_c = (
        math.lgamma((dof + 1) / 2) - math.lgamma(dof / 2) - 0.5 * math.log(dof * math.pi)
    )

    def density(x: float) -> float:
        return math.exp(log_c - (dof + 1) / 2 * math.log1p(x * x / dof))

    steps = 400
    width = t / steps
    area = density(0.0) + density(t) + sum(
        (4 if i % 2 else 2) * density(i * width) for i in range(1, steps)
    )
    return min(1.0, max(0.0, 1.0 - 2.0 * area * width / 3.0))


def _estimate(value: float, se: float, dof: float, n: int) -> Estimate:
    if se <= 1e-12:
        p = 1.0 if abs(value) <= 1e-12 else 0.0
    else:
        p = two_sided_p(value / se, dof)
    return Estimate(value, se, p, n)


def jackknife(
    rows: Sequence[Sequence[float]],
    statistic: Callable[[Sequence[float]], float | None],
) -> Estimate | None:
    """Estimate a statistic of column totals, one row per game.

    ``statistic`` gets the totals and returns ``None`` when they do not support
    an answer, for example when a rate would divide by zero.
    """

    n = len(rows)
    if n < 3:
        return None
    totals = [sum(column) for column in zip(*rows, strict=True)]
    value = statistic(totals)
    if value is None:
        return None
    without = []
    for row in rows:
        one = statistic([t - x for t, x in zip(totals, row, strict=True)])
        if one is None:
            return None
        without.append(one)
    centre = fmean(without)
    se = math.sqrt((n - 1) / n * sum((v - centre) ** 2 for v in without))
    return _estimate(value, se, n - 1, n)


def compare_groups(inside: Sequence[float], outside: Sequence[float]) -> Estimate | None:
    """Mean inside minus mean outside, with one shared spread.

    Sharing the spread is what keeps five straight losses from looking like
    certainty: within that group there is no variation at all.
    """

    a, b = len(inside), len(outside)
    if a < 2 or b < 2:
        return None
    everything = [*inside, *outside]
    spread = math.sqrt(pvariance(everything) * (a + b) / (a + b - 1))
    value = fmean(inside) - fmean(outside)
    return _estimate(value, spread * math.sqrt(1 / a + 1 / b), a + b - 2, a)


def compare_rates(
    inside: Sequence[Sequence[float]], outside: Sequence[Sequence[float]]
) -> Estimate | None:
    """Rate inside minus rate outside, for one ``(total, times)`` row per game.

    As in ``compare_groups`` the spread is shared, so ten chances taken out of ten
    do not look like certainty. Games without a chance say nothing and are left out.
    """

    a, b = [r for r in inside if r[1] > 0], [r for r in outside if r[1] > 0]
    if len(a) < 2 or len(b) < 2:
        return None
    times_a, times_b = sum(r[1] for r in a), sum(r[1] for r in b)
    total_a, total_b = sum(r[0] for r in a), sum(r[0] for r in b)
    games = len(a) + len(b)
    rate = (total_a + total_b) / (times_a + times_b)
    # Off the common rate a game at a time: a bad game is one bad game.
    spread = sum((total - rate * times) ** 2 for total, times in (*a, *b))
    spread *= games / (games - 1) / (times_a + times_b)
    return _estimate(
        total_a / times_a - total_b / times_b,
        math.sqrt(spread * (1 / times_a + 1 / times_b)), games - 2, len(a),
    )


def compare_with_zero(values: Sequence[float], spread_from: Sequence[float]) -> Estimate | None:
    """Mean of ``values`` against zero, with the spread of a wider sample."""

    n = len(values)
    if n < 2 or len(spread_from) < 3:
        return None
    spread = math.sqrt(fmean(v * v for v in spread_from))
    return _estimate(fmean(values), spread / math.sqrt(n), len(spread_from) - 1, n)


def with_levels(estimates: Sequence[Estimate]) -> list[Estimate]:
    """Give every estimate its level, corrected for how many there are."""

    def passing(share: float) -> float:
        cut = 0.0
        for rank, p in enumerate(sorted(e.p for e in estimates), start=1):
            if p <= share * rank / len(estimates):
                cut = p
        return cut if estimates and min(e.p for e in estimates) <= cut else -1.0

    clear, maybe = passing(CLEAR_FALSE_SHARE), passing(MAYBE_FALSE_SHARE)
    return [
        replace(e, level=CLEAR if e.p <= clear else MAYBE if e.p <= maybe else EARLY)
        for e in estimates
    ]


__all__ = [
    "CLEAR", "EARLY", "MAYBE", "Estimate", "compare_groups", "compare_rates", "compare_with_zero",
    "jackknife", "two_sided_p", "with_levels",
]
