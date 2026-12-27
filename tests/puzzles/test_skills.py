"""Before and after practice, in the player's own games."""

from __future__ import annotations

import json
import random
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from core.grading import MISTAKE_MIN
from server import db, skills
from server.evidence import CLEAR, compare_rates
from tests.puzzles.test_mistakes_api import make_client

BEGAN = datetime(2026, 11, 1, 12)
#: Black to move: Nd2+ forks king and bishop.
FORK = "8/5Pkp/8/1p3P1P/4n3/1B6/8/5K2 b - - 0 47"
FORK_LINE = ["Nd2+", "Ke1", "Nxb3", "Kd1", "b4", "Kc2"]
QUIET = "r1bqkbnr/pppp1ppp/2n5/4p3/4P3/5N2/PPPP1PPP/RNBQKB1R w KQkq - 2 3"


def _move(ply: int, *, mine: bool = True, loss: float | None = 0.0, **row: Any) -> dict[str, Any]:
    return {
        "ply": ply, "is_user_move": int(mine), "delta_w": loss, "is_book": 0, "phase": "middlegame",
        "volatility": None, "clock_remaining": None, "win_prob": 0.5, "detail": None, **row,
    }


def _detail(fen: str, played: str, line: list[str], cp: int, **best: Any) -> str:
    return json.dumps({
        "fen_before": fen, "move_uci": played,
        "top_lines": [{"uci": "", "san": line[0], "eval_cp": cp, "mate": None, "pv_san": line, **best}],
    })


def _fork(ply: int, *, found: bool, mine: bool = True, cp: int = 100) -> dict[str, Any]:
    return _move(ply, mine=mine, loss=0.0 if found else 30.0, detail=_detail(
        FORK, "e4d2" if found else "e4f6", FORK_LINE, cp,
    ))


def _read(*rows: dict[str, Any], color: str = "white", result: str = "1-0", control: str = "600"):
    return skills.read(rows, user_color=color, result=result, time_control=control)


# ── Reading a game ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("found", [True, False])
def test_a_chance_is_counted_whether_or_not_it_was_taken(found: bool) -> None:
    facts = _read(_fork(1, found=found))
    assert facts["skills"]["found"] == [float(found), 1, 0.0, 0]
    assert facts["ideas"] == {"fork": [float(found), 1, 0.0, 0]}
    assert facts["missed"] == ([] if found else [[1, "fork"]])


@pytest.mark.parametrize("cp", [2500, -1500])
def test_a_tactic_in_a_decided_game_asks_nothing(cp: int) -> None:
    assert "found" not in _read(_fork(1, found=True, cp=cp))["skills"]


def test_an_even_trade_is_not_a_chance() -> None:
    # White has just taken a knight on c6; taking back wins nothing.
    before = "r1bqkbnr/pppp1ppp/2n5/1B2p3/4P3/5N2/PPPP1PPP/RNBQK2R w KQkq - 0 4"
    after = "r1bqkbnr/pppp1ppp/2B5/4p3/4P3/5N2/PPPP1PPP/RNBQK2R b KQkq - 0 4"
    facts = _read(
        _move(1, mine=False, detail=_detail(before, "b5c6", ["Bxc6", "dxc6"], 30)),
        _move(2, detail=_detail(after, "d7c6", ["dxc6", "O-O"], -20)),
    )
    assert "found" not in facts["skills"]


def test_a_move_without_a_loss_is_not_a_perfect_move() -> None:
    facts = _read(_move(1, loss=None, phase="endgame"), _move(3, loss=4.0, phase="endgame"))
    assert facts["skills"]["endgame"] == [4.0, 1, 0.0, 0]


def test_a_tactic_is_let_through_only_by_the_mistake_that_allowed_it() -> None:
    mistake = _move(1, loss=30.0, detail=_detail(QUIET, "a2a3", ["Bb5"], 30))
    assert _read(mistake, _fork(2, found=True, mine=False))["skills"]["allowed"] == [1.0, 1, 0.0, 1]
    fine = {**mistake, "delta_w": MISTAKE_MIN - 1}
    assert _read(fine, _fork(2, found=True, mine=False))["skills"]["allowed"] == [0.0, 1, 0.0, 1]
    # The answer to a last mistake is not known, so neither is what it allowed.
    assert "allowed" not in _read(mistake)["skills"]


def test_results_and_clock_are_the_players_own() -> None:
    facts = _read(
        _move(1, win_prob=0.9, clock_remaining=59), _move(2, mine=False, win_prob=0.9, clock_remaining=300),
        color="black", result="1-0",
    )
    assert facts["skills"]["conversion"] == [0.0, 1, 1.0, 1]
    assert facts["skills"]["clock"] == [1.0, 1, 0.0, 1]
    assert "conversion" not in _read(_move(1, win_prob=0.9), result="*")["skills"]


# ── How sure ─────────────────────────────────────────────────────────────────


def test_ten_out_of_ten_is_not_certainty() -> None:
    before = [(1.0, 1)] * 7 + [(0.0, 1)] * 3
    estimate = compare_rates([(1.0, 1)] * 10, before)
    assert estimate is not None and estimate.value == pytest.approx(0.3)
    assert estimate.se > 0.1 and estimate.p > 0.05
    assert compare_rates([(1.0, 1), (0.0, 0)], before) is None


def _games(rng: random.Random, n: int, factor: float = 1.0) -> dict[str, list[list[float]]]:
    out: dict[str, list[list[float]]] = {key: [] for key in skills.SKILLS}
    for _ in range(n):
        day = rng.gammavariate(4, 0.25)  # Good and bad days: moves of one game go together.
        for key, skill in skills.SKILLS.items():
            times = {"share": rng.randint(0, 4), "per100": 35}.get(skill.unit, rng.randint(5, 20))
            if skill.unit == "points":
                total = sum(min(90, rng.paretovariate(1.6)) for _ in range(times)) * day * factor
            else:
                total = sum(rng.random() < min(1, 0.2 * day * factor) for _ in range(times))
            out[key].append([total, times, 0, 0])
    return out


def _levels(before: dict[str, Any], after: dict[str, Any]) -> list[tuple[str | None, bool | None]]:
    judged = skills._judge([(s, before[k], after[k]) for k, s in skills.SKILLS.items()])
    return [(e.get("level"), e.get("better")) for e in judged]


def test_a_player_who_did_not_change_is_not_told_so() -> None:
    reports = 200
    clear = 0
    for seed in range(reports):
        rng = random.Random(seed)
        found = _levels(_games(rng, 60), _games(rng, rng.choice([12, 40, 100])))
        clear += any(level == CLEAR for level, _ in found)
    assert clear <= reports * 0.08


def test_a_player_who_halved_every_loss_is_told_so() -> None:
    rng = random.Random(3)
    found = _levels(_games(rng, 100), _games(rng, 100, 0.5))
    lower = [f for f, s in zip(found, skills.SKILLS.values(), strict=True) if not s.higher]
    assert lower.count((CLEAR, True)) >= 5


# ── The report ───────────────────────────────────────────────────────────────


@pytest.fixture
def client(tmp_path: Path):
    return make_client(tmp_path)


def _store(
    path: Path, name: str, played: datetime, rows: list[dict[str, Any]], *,
    speed: str = "rapid", user: int = 1, stamp: str = "a",
) -> None:
    with db.connect(path) as connection:
        connection.execute(
            "INSERT INTO games (game_id, source, pgn, result, time_class, time_control, played_at) "
            "VALUES (?, 'chesscom', '', '1-0', ?, '600', ?)", (name, speed, played.isoformat() + "Z"),
        )
        connection.execute(
            "INSERT INTO reviews (review_id, user_id, game_id, user_color, depth_tier, status, updated_at) "
            "VALUES (?, ?, ?, 'white', 'shallow', 'complete', ?)", (name, user, name, stamp),
        )
        connection.executemany(
            "INSERT INTO review_moves (review_id, san, ply, is_user_move, delta_w, is_book, phase, volatility, "
            "clock_remaining, win_prob, detail) VALUES (:id, 'x', :ply, :is_user_move, :delta_w, :is_book, "
            ":phase, :volatility, :clock_remaining, :win_prob, :detail)", [{**r, "id": name} for r in rows],
        )


def _begin(path: Path) -> None:
    with db.connect(path) as connection:
        connection.execute(
            "INSERT INTO forced_attempts (user_id, position_id, user_line, expected_line, matched_plies, "
            "total_plies, passed, timestamp) VALUES (1, ?, '', '', 0, 1, 0, ?)",
            (connection.execute(
                "INSERT INTO positions (fen, side_to_move, source, classification, best_move, best_eval, rating) "
                "VALUES (?, 'b', 'x', 'tactical', 'e4d2', 0, 1500)", (FORK,)).lastrowid,
             BEGAN.isoformat(" ")),
        )
        connection.execute(
            "INSERT INTO safe_moves (id, user_id, ref, fen, move, safe) VALUES (1, 1, 'x', '', '', 1)")
        connection.execute(
            "INSERT INTO safe_answers (user_id, safe_move_id, said_safe, correct, answered_at) "
            "VALUES (1, 1, 1, 1, ?)", (BEGAN.isoformat(" "),))


def _by_id(report: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in report["skills"]}


def test_the_report_compares_the_games_around_the_first_drill(client, tmp_path: Path) -> None:
    path = tmp_path / "trainer.db"
    _begin(path)
    for i in range(14):
        for after in (False, True):
            _store(path, f"{'a' if after else 'b'}{i}", BEGAN + timedelta(days=i + 1 if after else -i - 1), [
                _fork(1, found=after), _move(2, mine=False),
                _move(3, volatility=80, loss=(2.0 if after else 9.0) + i % 3),
                _move(4, mine=False), _move(5, phase="endgame", loss=2.0),
            ])
    _store(path, "blitz", BEGAN, [_fork(1, found=False)], speed="blitz")
    with db.connect(path) as connection:
        connection.execute("INSERT INTO users (id, username) VALUES (2, 'other')")
    _store(path, "theirs", BEGAN + timedelta(days=1), [_fork(1, found=False)], user=2)

    report = client.get("/api/skills").json()
    assert (report["left"], report["speed"], report["games"]) == (0, "rapid", 28)
    assert report["speeds"] == [{"id": "rapid", "games": 28}, {"id": "blitz", "games": 1}]
    found = _by_id(report)
    sharp = found["sharp"]
    assert (sharp["verdict"], sharp["level"], sharp["better"]) == ("Improved", CLEAR, True)
    assert (sharp["before"]["games"], sharp["after"]["games"], sharp["drills"]) == (14, 14, 1)
    assert sharp["since"] == "2026-11-01T12:00:00Z"
    assert sharp["detail"].startswith("Likely between ") and "worse" not in sharp["detail"]

    tactics = found["found"]
    assert (tactics["before"]["text"], tactics["after"]["text"]) == ("0%", "100%")
    assert tactics["ideas"][0]["id"] == "fork" and tactics["examples"] == []
    assert found["endgame"]["state"] == "not_practised" and found["endgame"]["now"]["text"] == "2.0"
    assert [s["state"] for s in report["skills"]] == sorted(
        (s["state"] for s in report["skills"]), key=("compared", "waiting", "not_practised").index)

    blitz = client.get("/api/skills?speed=blitz").json()
    assert blitz["speed"] == "blitz" and _by_id(blitz)["found"]["state"] == "waiting"


def test_few_games_are_counted_and_not_judged(client, tmp_path: Path) -> None:
    path = tmp_path / "trainer.db"
    _begin(path)
    for i in range(12):
        _store(path, f"b{i}", BEGAN - timedelta(days=i + 1), [_fork(1, found=False)])
    for i in range(skills.MIN_GAMES - 1):
        _store(path, f"a{i}", BEGAN + timedelta(days=i + 1), [_fork(1, found=True)])
    tactics = _by_id(client.get("/api/skills").json())["found"]
    assert (tactics["state"], tactics["verdict"]) == ("waiting", "Too few games")
    assert tactics["detail"] == "9 of the 10 games needed since you began."
    assert "level" not in tactics


def test_games_are_read_in_parts_and_again_after_a_new_review(client, tmp_path: Path, monkeypatch) -> None:
    path = tmp_path / "trainer.db"
    monkeypatch.setattr(skills, "READ_AT_ONCE", 2)
    monkeypatch.setattr(skills.read_games, "__defaults__", (2,))
    for i in range(5):
        _store(path, f"g{i}", BEGAN + timedelta(days=i), [_fork(1, found=False)])
    assert [client.get("/api/skills").json()["left"] for _ in range(3)] == [3, 1, 0]

    with db.connect(path) as connection:
        connection.execute("UPDATE review_moves SET delta_w = 0 WHERE review_id = 'g0'")
        assert skills.read_games(connection, 1) == 0
        before = connection.execute("SELECT facts FROM skill_facts WHERE review_id = 'g0'").fetchone()[0]
        connection.execute("UPDATE reviews SET updated_at = 'b' WHERE review_id = 'g0'")
        skills.read_games(connection, 1)
        after = connection.execute("SELECT facts FROM skill_facts WHERE review_id = 'g0'").fetchone()[0]
        assert json.loads(before)["skills"]["found"][0] == 0 and json.loads(after)["skills"]["found"][0] == 1
        connection.execute("DELETE FROM reviews WHERE review_id = 'g0'")
        assert connection.execute("SELECT COUNT(*) FROM skill_facts").fetchone()[0] == 4


def test_a_broken_review_is_logged_and_left_out(client, tmp_path: Path, caplog) -> None:
    path = tmp_path / "trainer.db"
    broken = _move(1, detail=json.dumps({"fen_before": "no board", "move_uci": "e2e4", "top_lines": []}))
    _store(path, "broken", BEGAN, [broken, _fork(2, found=True)])
    report = client.get("/api/skills").json()
    assert report["left"] == 0 and _by_id(report)["found"]["now"] is None
    assert "no skills read" in caplog.text


def test_without_games_there_is_nothing_to_say(client) -> None:
    assert client.get("/api/skills").json() == {"left": 0, "speeds": [], "skills": []}
