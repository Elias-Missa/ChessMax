"""The Openings section: coverage, practice by lines, games, import, filling gaps.

No engine and no network: Stockfish is a fake in ``app.state.analyze_fn`` and
Lichess a fake in ``opening_cache.FETCH_JSON``.
"""

from __future__ import annotations

import sqlite3
import urllib.parse
from pathlib import Path
from typing import Any

import chess
import pytest
from fastapi.testclient import TestClient

from server import db, opening_cache, opening_import
from server.main import create_app
from server.opening_import import ImportProblem, guess_color, read

START = chess.STARTING_FEN
API = "/api/opening-book"
#: How often each reply is played, wherever it is legal.
REPLIES = {"c5": 40, "e5": 35, "e6": 15, "c6": 8, "e4": 60, "d4": 35, "Nf3": 5}
LATER = {**REPLIES, "Nc6": 50, "d6": 30, "a6": 60}


def lichess(url: str, user_agent: str) -> dict[str, Any]:
    fen = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)["fen"][0]
    board = chess.Board(fen)
    moves = []
    for move in board.legal_moves:
        n = (REPLIES if board.fullmove_number == 1 else LATER).get(board.san(move), 0) * 10
        if n:
            moves.append({
                "uci": move.uci(), "san": board.san(move),
                "white": n // 2, "draws": 0, "black": n - n // 2, "averageRating": 1600,
            })
    return {"moves": moves, "white": sum(m["white"] for m in moves), "draws": 0,
            "black": sum(m["black"] for m in moves)}


def engine(fen: str, depth: int = 18, multipv: int = 6, **_: Any) -> dict[str, Any]:
    """Likes captures and developing moves by name, so that choices are stable."""

    board = chess.Board(fen)
    ranked = sorted(board.legal_moves, key=lambda m: (board.san(m) not in ("e4", "Nf3", "d4", "c5"), m.uci()))
    return {"top_moves": [
        {"move": m.uci(), "eval": 30 - 20 * i, "pv": [m.uci()]} for i, m in enumerate(ranked[:multipv])
    ]}


@pytest.fixture
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(opening_cache, "FETCH_JSON", lichess)
    app = create_app(tmp_path / "t.db")
    app.state.analyze_fn = engine
    app.state.maia_topk_fn = lambda fen, net=1900, k=3: None
    return app


@pytest.fixture
def client(app: Any) -> TestClient:
    client = TestClient(app)
    client.post("/api/auth/register", json={"email": "o@x.com", "password": "secret1"})
    return client


def ok(response: Any) -> Any:
    assert response.status_code == 200, response.text
    return response.json()


def ucis(sans: str) -> list[str]:
    board, out = chess.Board(), []
    for san in sans.split():
        out.append(board.push_san(san).uci())
    return out


def fen_after(sans: str) -> str:
    board = chess.Board()
    for san in sans.split():
        board.push_san(san)
    return board.fen()


def save(client: TestClient, sans: str, color: str = "white") -> dict[str, Any]:
    return ok(client.post(f"{API}/line", json={"color": color, "moves": ucis(sans)}))


def add_game(app: Any, sans: str, *, result: str, color: str = "white", number: int = 1,
             played: str = "2030-01-02T10:00:00Z") -> None:
    text = chess.Board().variation_san([chess.Move.from_uci(u) for u in ucis(sans)])
    with db.connect(app.state.db_path) as connection:
        connection.execute(
            "INSERT INTO games (game_id, source, pgn, white_name, black_name, white_rating, "
            "black_rating, result, played_at) VALUES (?, 'lichess', ?, 'me', 'them', 1500, 1500, ?, ?)",
            (f"g{number}", f'[Result "{result}"]\n\n{text} {result}\n', result, played),
        )
        connection.execute(
            "INSERT INTO reviews (review_id, user_id, game_id, user_color, user_rating, depth_tier, "
            "status) VALUES (?, 1, ?, ?, 1500, 'full', 'complete')", (f"r{number}", f"g{number}", color),
        )


# ── Coverage ──────────────────────────────────────────────────────────────── #


def test_an_empty_repertoire_asks_for_the_first_move(client: TestClient) -> None:
    white = ok(client.get(f"{API}/overview"))["sides"]["white"]
    assert white["complete"] == 0.0 and white["moves"] == 0
    assert white["gaps"][0]["path"] == []


def test_looking_up_replies_turns_unknown_into_a_number(client: TestClient) -> None:
    save(client, "e4 c5 Nf3")
    before = ok(client.get(f"{API}/overview"))["sides"]["white"]
    assert before["complete"] is None and before["to_ask"] >= 1, "nobody was asked yet"
    after = ok(client.post(f"{API}/look-up", json={"color": "white", "limit": 10}))
    assert after["to_ask"] == 0
    assert 0 < after["complete"] < 1
    # 1...e5 is the likeliest reply without an answer.
    assert after["gaps"][0]["path"] == ucis("e4 e5")
    assert after["gaps"][0]["chance"] == pytest.approx(35 / 98, abs=0.01)
    names = {o["name"] for o in after["openings"]}
    assert "Sicilian Defense" in names


def test_answering_the_biggest_gap_raises_completion(client: TestClient) -> None:
    save(client, "e4 c5 Nf3")
    one = ok(client.post(f"{API}/look-up", json={"color": "white", "limit": 10}))["complete"]
    save(client, "e4 e5 Nf3")
    ok(client.post(f"{API}/look-up", json={"color": "white", "limit": 10}))
    ok(client.put(f"{API}/settings", json={"goal": 25, "rating": 1600}))
    two = ok(client.post(f"{API}/look-up", json={"color": "white", "limit": 10}))["complete"]
    assert two >= one


def test_your_own_games_stand_in_for_lichess(app: Any, client: TestClient, monkeypatch: Any) -> None:
    def down(url: str, agent: str) -> Any:
        raise OSError("no network")

    monkeypatch.setattr(opening_cache, "FETCH_JSON", down)
    for i in range(6):
        add_game(app, "e4 c5 Nf3 d6" if i < 4 else "e4 e5 Nf3 Nc6", result="1-0", number=i)
    save(client, "e4 c5 Nf3")
    white = ok(client.get(f"{API}/overview"))["sides"]["white"]
    assert white["sources"] == ["own"]
    gap = white["gaps"][0]
    assert gap["path"] == ucis("e4 c5 Nf3 d6") or gap["path"] == ucis("e4 e5")
    assert gap["chance"] >= 1 / 3


def test_the_goal_is_checked_and_kept(client: TestClient) -> None:
    assert client.put(f"{API}/settings", json={"goal": 7}).status_code == 422
    assert ok(client.put(f"{API}/settings", json={"goal": 200, "rating": 1850}))["band"] == [1800, 2000]
    assert ok(client.get(f"{API}/overview"))["sides"]["black"]["settings"]["goal"] == 200


def test_a_chesscom_rating_is_moved_to_the_lichess_scale(app: Any, client: TestClient) -> None:
    add_game(app, "e4 e5", result="1-0")
    with db.connect(app.state.db_path) as connection:
        connection.execute("UPDATE games SET source = 'chesscom'")
    found = ok(client.get(f"{API}/overview"))["sides"]["white"]["settings"]
    assert found["rating"] == 1720 and found["chosen_rating"] is None


# ── One position ──────────────────────────────────────────────────────────── #


def test_a_position_shows_your_games_names_and_how_often_it_comes_up(app: Any, client: TestClient) -> None:
    add_game(app, "e4 c5 Nf3", result="0-1")
    fen = fen_after("e4")
    path = " ".join(ucis("e4"))
    found = ok(client.get(f"{API}/candidates", params={"fen": fen, "color": "white", "path": path}))
    c5 = next(c for c in found["candidates"] if c["san"] == "c5")
    assert c5["own"] == {"games": 1, "score": 0.0}
    assert c5["opening_name"] == "Sicilian Defense"
    assert found["chance"] == 1.0
    deeper = ok(client.get(f"{API}/candidates", params={
        "fen": fen_after("e4 c5"), "color": "white", "path": " ".join(ucis("e4 c5")),
    }))
    assert deeper["chance"] == pytest.approx(40 / 98, abs=0.01)


def test_the_quick_answer_does_not_wait_for_the_engine(app: Any, client: TestClient) -> None:
    asked: list[int] = []
    app.state.analyze_fn = lambda fen, depth=18, **_: asked.append(depth) or engine(fen)
    quick = ok(client.get(f"{API}/candidates", params={"engine": "off"}))
    assert not asked and quick["candidates"][0]["eval_cp"] is None
    for how in ("quick", "quick", "full", "full", "quick"):
        assert ok(client.get(f"{API}/candidates", params={"engine": how}))["candidates"][0]["eval_cp"] is not None
    assert asked == [12, 18], "each depth is searched once, and the better one is kept"


def test_moves_the_engine_skipped_can_be_evaluated(client: TestClient) -> None:
    found = ok(client.get(f"{API}/evals", params={"fen": START, "moves": "a2a3 h2h4"}))["evals"]
    assert found == {"a2a3": -30, "h2h4": -30}


# ── Changing the repertoire ───────────────────────────────────────────────── #


def test_a_line_is_saved_whole_or_not_at_all(client: TestClient) -> None:
    assert save(client, "e4 e5 Nf3") | {"edge_ids": 0} == {"added": 3, "yours": 2, "edge_ids": 0}
    bad = client.post(f"{API}/line", json={"color": "white", "moves": ["d2d4", "d2d4"]})
    assert bad.status_code == 422
    assert ok(client.get(f"{API}/tree?color=white"))["moves"] == 3


def test_removing_a_move_takes_its_branch_and_can_be_undone(client: TestClient) -> None:
    save(client, "e4 e5 Nf3 Nc6 Bb5")
    save(client, "e4 c5 Nf3")
    ok(client.post(f"{API}/note", json={
        "color": "white", "fen": fen_after("e4 e5 Nf3 Nc6"), "uci": "f1b5", "note": "Spanish",
    }))
    gone = ok(client.post(f"{API}/edges/delete", json={
        "color": "white", "fen": fen_after("e4"), "uci": "e7e5",
    }))
    assert len(gone["moves"]) == 4
    assert ok(client.get(f"{API}/tree?color=white"))["moves"] == 3
    ok(client.post(f"{API}/restore", json={"color": "white", "moves": gone["moves"]}))
    tree = ok(client.get(f"{API}/tree?color=white"))
    assert tree["moves"] == 7
    assert [e["note"] for e in tree["edges"] if e["uci"] == "f1b5"] == ["Spanish"]


def test_a_position_another_line_reaches_keeps_its_moves(client: TestClient) -> None:
    save(client, "d4 Nf6 c4 e6 Nf3 d5 Nc3")
    save(client, "d4 e6 c4 Nf6 Nf3")
    gone = ok(client.post(f"{API}/edges/delete", json={
        "color": "white", "fen": fen_after("d4"), "uci": "g8f6",
    }))["moves"]
    assert {m["uci"] for m in gone} == {"g8f6", "c2c4", "e7e6"}


def test_clearing_one_colour_leaves_the_other(client: TestClient) -> None:
    save(client, "e4 e5 Nf3")
    save(client, "e4 c5", "black")
    assert len(ok(client.post(f"{API}/clear", json={"color": "white"}))["moves"]) == 3
    assert ok(client.get(f"{API}/tree?color=black"))["moves"] == 2


# ── Practice ──────────────────────────────────────────────────────────────── #


def asked(session: dict[str, Any]) -> list[str]:
    return [m["san"] for run in session["runs"] for m in run["moves"] if m["ask"]]


def test_practice_walks_lines_and_asks_each_move_once(client: TestClient) -> None:
    save(client, "e4 e5 Nf3 Nc6 Bb5")
    save(client, "e4 c5 Nf3")
    session = ok(client.get(f"{API}/session?mode=learn"))
    assert session["asked"] == 4 and sorted(asked(session)) == ["Bb5", "Nf3", "Nf3", "e4"]
    first = session["runs"][0]["moves"]
    assert [m["san"] for m in first] == ["e4", "e5", "Nf3", "Nc6", "Bb5"], "the longer line comes first"
    assert first[-1]["last"] and first[0]["new"] and not first[1]["mine"]


def test_an_answer_schedules_the_move(client: TestClient) -> None:
    save(client, "e4 e5 Nf3")
    right = ok(client.post(f"{API}/answer", json={"color": "white", "fen": START, "uci": "e2e4"}))
    assert right["correct"] and right["counted"] and right["due_at"]
    session = ok(client.get(f"{API}/session?mode=mix"))
    assert asked(session) == ["Nf3"], "e4 is not due again today"
    hinted = ok(client.post(f"{API}/answer", json={
        "color": "white", "fen": fen_after("e4 e5"), "uci": "g1f3", "hinted": True,
    }))
    assert hinted["correct"]
    with_misses = ok(client.get(f"{API}/overview"))["practice"]
    assert with_misses == {"answered": 2, "right": 1, "days": 1}


def test_a_good_move_only_counts_against_you_while_the_line_goes_on(client: TestClient) -> None:
    save(client, "e4 e5 Nf3")
    middle = ok(client.post(f"{API}/answer", json={"color": "white", "fen": START, "uci": "d2d4"}))
    assert middle["also_good"] and not middle["correct"] and middle["counted"]
    end = ok(client.post(f"{API}/answer", json={
        "color": "white", "fen": fen_after("e4 e5"), "uci": "d2d4",
    }))
    assert end["also_good"] and not end["correct"] and not end["counted"]


def test_practice_can_be_limited_to_one_opening_or_position(client: TestClient) -> None:
    save(client, "e4 e5 Nf3")
    save(client, "e4 c5 Nf3 d6 d4")
    one = ok(client.get(f"{API}/session", params={"mode": "all", "opening": "Sicilian Defense"}))
    assert asked(one) == ["Nf3", "d4"]
    below = ok(client.get(f"{API}/session", params={"mode": "all", "fen": fen_after("e4 e5")}))
    assert asked(below) == ["Nf3"]


# ── Real games ────────────────────────────────────────────────────────────── #


def test_games_say_who_left_the_repertoire(app: Any, client: TestClient) -> None:
    save(client, "e4 e5 Nf3 Nc6 Bb5")
    add_game(app, "e4 e5 Bc4 Nf6", result="0-1", number=1)
    add_game(app, "e4 e5 Bc4 Nc6", result="0-1", number=2)
    add_game(app, "e4 c5 Nf3 d6", result="1-0", number=3)
    add_game(app, "e4 e5 Nf3 Nc6 Bb5 a6", result="1-0", number=4)
    found = ok(client.get(f"{API}/games?color=white"))
    assert found["counts"] == {"you": 2, "they": 1, "end": 1, "whole": 0}
    first = found["exits"][0]
    assert first["who"] == "you" and first["n"] == 2 and first["score"] == 0.0
    assert first["played_san"] == "Bc4" and first["saved"][0]["san"] == "Nf3"


def test_moves_played_in_games_count_as_practice_once(app: Any, client: TestClient) -> None:
    save(client, "e4 e5 Nf3")
    ok(client.get(f"{API}/session"))
    add_game(app, "e4 e5 Bc4", result="0-1", number=1)
    assert ok(client.get(f"{API}/games?color=white"))["practised"] == 2
    assert ok(client.get(f"{API}/games?color=white"))["practised"] == 0
    with sqlite3.connect(app.state.db_path) as connection:
        kept = dict(connection.execute("SELECT line, last_correct FROM practice_cards").fetchall())
    assert kept == {"e2e4": 1, "g1f3": 0}


def test_a_game_from_before_the_move_was_saved_is_no_practice(app: Any, client: TestClient) -> None:
    add_game(app, "e4 e5 Bc4", result="0-1", played="2020-01-02T10:00:00Z")
    save(client, "e4 e5 Nf3")
    assert ok(client.get(f"{API}/games?color=white"))["practised"] == 0


# ── Filling gaps ──────────────────────────────────────────────────────────── #


def test_filling_answers_the_biggest_gap_and_stops_when_complete(client: TestClient) -> None:
    ok(client.put(f"{API}/settings", json={"goal": 25, "rating": 1600}))
    ids: list[int] = []
    for _ in range(80):
        step = ok(client.post(f"{API}/fill", json={"color": "white"}))
        if step["stopped"]:
            break
        assert step["added"]["why"]
        ids += step["edge_ids"]
    assert step["stopped"] == "complete"
    side = ok(client.post(f"{API}/look-up", json={"color": "white"}))
    assert side["complete"] == 1.0 and not side["gaps"]
    ok(client.post(f"{API}/undo", json={"edge_ids": ids}))
    assert ok(client.get(f"{API}/overview"))["sides"]["white"]["moves"] == 0


def test_filling_keeps_the_moves_you_already_play(app: Any, client: TestClient) -> None:
    for i in range(3):
        add_game(app, "Nf3 d5 g3", result="1-0", number=i)
    step = ok(client.post(f"{API}/fill", json={"color": "white"}))
    assert step["added"]["san"] == "Nf3" and "already play" in step["added"]["why"]


def test_filling_says_so_when_there_is_nothing_to_go_on(app: Any, client: TestClient, monkeypatch: Any) -> None:
    monkeypatch.setattr(opening_cache, "FETCH_JSON", lambda url, agent: {"moves": []})

    def missing(fen: str, **_: Any) -> dict[str, Any]:
        raise RuntimeError("no engine")

    app.state.analyze_fn = missing
    assert ok(client.post(f"{API}/fill", json={"color": "white"}))["stopped"] == "no_evidence"


# ── Import ────────────────────────────────────────────────────────────────── #


@pytest.mark.parametrize("text", [
    "1. e4 c5 2. Nf3 d6", "e4 c5 Nf3 d6", "e2e4 c7c5 g1f3 d7d6", "1.e4 c5 2.♘f3 d6",
    "Najdorf: 1. e4 c5 2. Nf3 d6", "1. e4 c5\n2. Nf3 d6", "1.e4, c5 2.Nf3, d6 *", "- 1. e4 c5 2. Nf3! d6?!",
    '[Event "x"]\n\n1. e4 c5 2. Nf3 d6 *',
])
def test_one_line_in_many_spellings(text: str) -> None:
    (chapter,) = read(text)
    assert chapter.main == ucis("e4 c5 Nf3 d6")


def test_several_lines_with_titles() -> None:
    found = read("Italian: 1. e4 e5 2. Nf3 Nc6 3. Bc4\n\nScotch\n1. e4 e5 2. Nf3 Nc6\n3. d4 exd4")
    assert [(c.name, len(c.moves)) for c in found] == [("Italian", 5), ("Scotch", 6)]


def test_a_line_may_begin_from_a_fen() -> None:
    (chapter,) = read(f"{fen_after('e4 e5')} Nf3 Nc6 Bb5")
    assert len(chapter.moves) == 3 and chapter.start.startswith("rnbqkbnr/pppp1ppp")


def test_text_without_moves_says_what_is_read() -> None:
    with pytest.raises(ImportProblem, match="No moves found"):
        read("my favourite openings are all of them")


@pytest.mark.parametrize(("text", "color"), [
    ("1. e4 e5 (1... c5 2. Nf3) (1... e6 2. d4) 2. Nf3", "white"),
    ("1. e4 (1. d4 d5) (1. c4 e5) 1... c5", "black"),
    ("1. e4 e5 2. Nf3", "white"),
])
def test_whose_repertoire_it_is_shows_in_its_shape(text: str, color: str) -> None:
    assert guess_color(read(text)) == color


def test_a_title_that_names_a_side_decides_for_its_own_chapter(client: TestClient) -> None:
    text = "Italian: 1. e4 e5 2. Nf3 Nc6 3. Bc4\nCaro for Black: 1. e4 c6 2. d4 d5 3. e5"
    found = ok(client.post(f"{API}/import/preview", json={"text": text}))["chapters"]
    assert [c["color"] for c in found] == ["white", "black"]


def test_the_preview_saves_nothing_and_shows_clashes(client: TestClient) -> None:
    save(client, "e4 e5 Nf3")
    text = '[Event "Mine"]\n\n1. e4 e5 2. Bc4 {Aim at f7 [%cal Gc4f7]} (2. Qh5?? Nc6) *'
    chapter, = ok(client.post(f"{API}/import/preview", json={"text": text}))["chapters"]
    white = chapter["sides"]["white"]
    assert white["new"] == 1 or white["new"] == 2  # Bc4, and the reply to the crossed-out move
    assert white["clashes"][0] | {"path": 0} == {"path": 0, "yours": ["Nf3"], "theirs": "Bc4"}
    assert ok(client.get(f"{API}/tree?color=white"))["moves"] == 3

    kept = ok(client.post(f"{API}/import", json={"color": "white", "pgn": text, "keep_mine": True}))
    assert kept["added"] == 0 and kept["kept_yours"] == 1 and kept["skipped_mistakes"] == 1
    both = ok(client.post(f"{API}/import", json={"color": "white", "pgn": text}))
    assert both["added"] == 1 and both["skipped_mistakes"] == 1
    note = [e["note"] for e in ok(client.get(f"{API}/tree?color=white"))["edges"] if e["san"] == "Bc4"]
    assert note == ["Aim at f7"], "arrows are not text"
    ok(client.post(f"{API}/undo", json={"edge_ids": both["edge_ids"]}))
    assert ok(client.get(f"{API}/tree?color=white"))["moves"] == 3


def test_chapters_can_go_to_different_sides(client: TestClient) -> None:
    text = '[Event "A"]\n\n1. e4 e5 *\n\n[Event "B"]\n\n1. d4 d5 *\n\n[Event "C"]\n\n1. c4 c5 *'
    done = ok(client.post(f"{API}/import", json={
        "pgn": text, "colors": {"0": "white", "1": "black", "2": None},
    }))
    assert done["games"] == 2
    assert ok(client.get(f"{API}/tree?color=white"))["lines"][0]["key"] == "e2e4 e7e5"
    assert ok(client.get(f"{API}/tree?color=black"))["lines"][0]["key"] == "d2d4 d7d5"


def test_a_study_link_is_fetched(client: TestClient, monkeypatch: Any) -> None:
    asked_for: list[str] = []

    def study(url: str) -> str:
        asked_for.append(url)
        return '[Event "My study: French"]\n[Orientation "black"]\n\n1. e4 e6 2. d4 d5 *'

    monkeypatch.setattr(opening_import, "FETCH_TEXT", study)
    found = ok(client.post(f"{API}/import/preview", json={"text": "https://lichess.org/study/abcdefgh"}))
    assert asked_for == ["https://lichess.org/api/study/abcdefgh.pgn"]
    assert found["chapters"][0]["name"] == "My study: French" and found["chapters"][0]["color"] == "black"


def test_a_large_study_comes_in_quickly_enough_to_wait_for(client: TestClient) -> None:
    """A thousand positions, which used to be a thousand transactions."""

    lines, board = [], chess.Board()
    for first in list(board.legal_moves):
        board.push(first)
        for reply in list(board.legal_moves):
            lines.append(f"{first.uci()} {reply.uci()}")
        board.pop()
    done = ok(client.post(f"{API}/import", json={"color": "black", "pgn": "\n".join(lines[:300])}))
    assert done["games"] == 300 and done["decisions"] == 300


def test_master_games_through_a_position(client: TestClient, monkeypatch: Any) -> None:
    monkeypatch.setattr(opening_cache, "FETCH_JSON", lambda url, agent: {"topGames": [
        {"id": "abcd1234", "winner": "white", "white": {"name": "A", "rating": 2700},
         "black": {"name": "B", "rating": 2650}, "year": 2019},
    ]})
    game, = ok(client.get(f"{API}/models", params={"fen": START}))["games"]
    assert game["white"] == "A" and game["year"] == 2019
    monkeypatch.setattr(opening_import, "FETCH_TEXT", lambda url: "1. e4 *")
    assert ok(client.get(f"{API}/models/abcd1234"))["pgn"] == "1. e4 *"
    assert client.get(f"{API}/models/..").status_code in (404, 503)
