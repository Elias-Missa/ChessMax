"""Glicko-2 for one player answering one rated item at a time.

Fixed-K Elo moved a brand-new account at the same speed as one with a thousand
puzzles behind it, and never knew how sure it was. Glicko-2 carries a rating
deviation, so a new player lands near their level in about ten puzzles and a
settled one barely moves.

Reference: Glickman, "Example of the Glicko-2 system" (glicko.net). Its worked
example is pinned in ``tests/core/test_rating.py``.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

SCALE = 173.7178
TAU = 0.5
DEFAULT_RATING = 1500.0
DEFAULT_RD = 350.0
DEFAULT_VOLATILITY = 0.06
MIN_RD = 45.0
MAX_RD = 350.0


@dataclass(frozen=True)
class Glicko:
    rating: float = DEFAULT_RATING
    rd: float = DEFAULT_RD
    volatility: float = DEFAULT_VOLATILITY

    @property
    def interval(self) -> tuple[int, int]:
        """The 95% range the true rating is likely to be in."""

        return round(self.rating - 2 * self.rd), round(self.rating + 2 * self.rd)


def _g(phi: float) -> float:
    return 1.0 / math.sqrt(1.0 + 3.0 * phi * phi / (math.pi * math.pi))


def expected(player: Glicko, rating: float, rd: float) -> float:
    """Chance the player beats an item with this rating and deviation."""

    return 1.0 / (1.0 + math.exp(-_g(rd / SCALE) * (player.rating - rating) / SCALE))


def after_idle(player: Glicko, days: float) -> Glicko:
    """Time away makes the rating less certain, not lower."""

    phi = player.rd / SCALE
    grown = math.sqrt(phi * phi + max(0.0, days) * player.volatility**2) * SCALE
    return Glicko(player.rating, min(MAX_RD, grown), player.volatility)


def update(player: Glicko, results: Sequence[tuple[float, float, float]]) -> Glicko:
    """New rating after ``(item rating, item deviation, score 0..1)`` results."""

    if not results:
        return player
    phi = player.rd / SCALE
    inverse_v = 0.0
    gain = 0.0
    for rating, rd, score in results:
        g = _g(rd / SCALE)
        e = expected(player, rating, rd)
        inverse_v += g * g * e * (1.0 - e)
        gain += g * (score - e)
    v = 1.0 / max(inverse_v, 1e-9)
    delta = v * gain
    sigma = _new_volatility(delta, phi, v, player.volatility)
    phi_star = math.sqrt(phi * phi + sigma * sigma)
    phi_new = 1.0 / math.sqrt(1.0 / (phi_star * phi_star) + 1.0 / v)
    return Glicko(
        rating=player.rating + SCALE * phi_new * phi_new * gain,
        rd=min(MAX_RD, max(MIN_RD, phi_new * SCALE)),
        volatility=sigma,
    )


def _new_volatility(delta: float, phi: float, v: float, sigma: float) -> float:
    """Step 5 of the paper: the Illinois root-finder for the new volatility."""

    a = math.log(sigma * sigma)

    def f(x: float) -> float:
        ex = math.exp(x)
        spread = phi * phi + v + ex
        return ex * (delta * delta - spread) / (2.0 * spread * spread) - (x - a) / (TAU * TAU)

    low = a
    if delta * delta > phi * phi + v:
        high = math.log(delta * delta - phi * phi - v)
    else:
        k = 1
        while f(a - k * TAU) < 0:
            k += 1
        high = a - k * TAU
    f_low, f_high = f(low), f(high)
    while abs(high - low) > 1e-6:
        mid = low + (low - high) * f_low / (f_high - f_low)
        f_mid = f(mid)
        if f_mid * f_high <= 0:
            low, f_low = high, f_high
        else:
            f_low /= 2.0
        high, f_high = mid, f_mid
    return math.exp(low / 2.0)


__all__ = [
    "DEFAULT_RATING", "DEFAULT_RD", "DEFAULT_VOLATILITY", "Glicko",
    "after_idle", "expected", "update",
]
