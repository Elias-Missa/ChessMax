"""Holds every fake to the contract of the function it stands in for.

Routes reach the engines through ``app.state``, and tests put fakes there. A
fake that returned a plain move where the real function returns ``(move,
engine)`` once let the arena ship broken with green tests. So a fake assigned to
one of these names is wrapped: the call must fit the real signature, and the
answer must have the real shape.
"""

from __future__ import annotations

import inspect
from typing import Any

import pytest
from starlette.datastructures import State

from core.human import best_available_policy
from server.engine import analyze
from server.maia import best_move, maia_top_moves
from server.modes import default_guess_actuals
from server.replies import engine_reply
from server.tablebase import lookup


def _is_analysis(value: Any) -> bool:
    lines = value.get("top_moves") if isinstance(value, dict) else None
    return isinstance(lines, list) and all(
        isinstance(line.get("move"), str) and isinstance(line.get("eval"), (int, float))
        for line in lines
    )


def _is_reply(value: Any) -> bool:
    return (
        isinstance(value, tuple) and len(value) == 2
        and isinstance(value[0], (str, type(None))) and isinstance(value[1], str)
    )


def _is_top_moves(value: Any) -> bool:
    return value is None or (isinstance(value, list) and all(isinstance(m, str) for m in value))


def _is_actuals(value: Any) -> bool:
    return isinstance(value, dict) and {"actual_eval_cp", "actual_sharpness"} <= value.keys()


def _is_policy(value: Any) -> bool:
    return value is None or (callable(value) and hasattr(value, "__enter__"))


def _is_judgement(value: Any) -> bool:
    return value is None or (
        isinstance(value, dict) and value["result"] in (-1, 0, 1)
        and all({"uci", "result", "distance"} <= move.keys() for move in value["moves"])
    )


CONTRACTS = {
    "analyze_fn": (analyze, _is_analysis),
    "playout_move_fn": (best_move, _is_reply),
    "reply_fn": (engine_reply, _is_reply),
    "maia_topk_fn": (maia_top_moves, _is_top_moves),
    "guess_actuals_fn": (default_guess_actuals, _is_actuals),
    "human_policy_fn": (best_available_policy, _is_policy),
    "tablebase_fn": (lookup, _is_judgement),
}


class CheckedFake:
    def __init__(self, name: str, fake: Any) -> None:
        self._name, self._fake = name, fake
        self._real, self._fits = CONTRACTS[name]

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        inspect.signature(self._real).bind(*args, **kwargs)
        value = self._fake(*args, **kwargs)
        assert self._fits(value), f"{self._name} fake returned {value!r}, unlike {self._real.__name__}"
        return value

    def __getattr__(self, name: str) -> Any:
        return getattr(self._fake, name)


@pytest.fixture(autouse=True)
def checked_fakes(monkeypatch: pytest.MonkeyPatch) -> None:
    plain = State.__setattr__

    def checked(state: State, name: str, value: Any) -> None:
        if name in CONTRACTS and value is not None and value is not CONTRACTS[name][0]:
            value = CheckedFake(name, value)
        plain(state, name, value)

    monkeypatch.setattr(State, "__setattr__", checked)
