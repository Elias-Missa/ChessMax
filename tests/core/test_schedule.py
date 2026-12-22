"""The practice schedule (core/schedule.py)."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from core.schedule import RELEARN_AFTER, Memory, next_due, review

NOW = datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_stability_is_the_ninety_percent_point() -> None:
    assert Memory(12.0, 5.0).recall(12.0) == pytest.approx(0.9)
    assert Memory(12.0, 5.0).recall(0.0) == 1.0


def test_a_miss_returns_in_minutes_and_a_hit_in_days() -> None:
    missed = review(None, remembered=False, elapsed_days=0)
    known = review(None, remembered=True, elapsed_days=0)
    assert next_due(missed, remembered=False, now=NOW) == NOW + RELEARN_AFTER
    assert next_due(known, remembered=True, now=NOW) == NOW + timedelta(days=3)


def test_answers_on_time_space_out_and_a_lapse_pulls_back() -> None:
    memory = review(None, remembered=True, elapsed_days=0)
    gaps = []
    for _ in range(4):
        gap = (next_due(memory, remembered=True, now=NOW) - NOW).days
        gaps.append(gap)
        memory = review(memory, remembered=True, elapsed_days=gap)
    assert gaps == sorted(gaps) and gaps[-1] > 5 * gaps[0]

    lapsed = review(memory, remembered=False, elapsed_days=gaps[-1])
    assert lapsed.stability < memory.stability / 2
    assert lapsed.difficulty > memory.difficulty


def test_repeats_within_a_day_barely_count() -> None:
    memory = Memory(3.0, 5.0)
    same_day = review(memory, remembered=True, elapsed_days=0.01)
    on_time = review(memory, remembered=True, elapsed_days=3)
    assert memory.stability < same_day.stability < on_time.stability
