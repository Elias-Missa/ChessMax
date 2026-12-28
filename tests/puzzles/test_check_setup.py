"""``python -m scripts.check_setup`` tells the player what is missing."""

from __future__ import annotations

from pathlib import Path

import pytest

from pipeline.seed_demo import add_bundled_puzzles, add_bundled_quiet
from scripts import check_setup
from server import db, maia


def said(findings) -> dict[str, str]:
    return {text: state for state, text in findings}


def test_a_filled_database_is_fine_and_a_bare_one_says_what_to_run(tmp_path: Path) -> None:
    path = tmp_path / "t.db"
    assert "seed_demo" in next(iter(said(check_setup.database(path))))
    assert not path.exists()  # Looking must not create one.

    connection = db.connect(path)
    bare = said(check_setup.database(path))
    assert bare["Only 0 quiet positions. Run: python -m pipeline.seed_demo"] == check_setup.MISSING

    puzzles, quiet = add_bundled_puzzles(connection), add_bundled_quiet(connection)
    full = said(check_setup.database(path))
    assert full[f"{puzzles} tactical puzzles."] == full[f"{quiet} quiet positions."] == check_setup.OK
    assert check_setup.MISSING not in full.values()


def test_a_level_without_maia_is_named(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check_setup, "analyze", lambda *a, **k: {"top_moves": []})
    monkeypatch.setattr(check_setup, "best_available_policy", lambda: None)
    monkeypatch.setattr(maia, "_maia3_installed", lambda: False)
    monkeypatch.setattr(maia, "has_maia_assets", lambda rating: rating != 1700)
    monkeypatch.setattr(maia, "maia_move", lambda fen, rating: "e2e4" if rating != 1900 else None)

    found = said(check_setup.engines())
    assert found["Stockfish works."] == found["Maia plays at 1100, 1300, 1500."] == check_setup.OK
    assert any(text.startswith("Maia does not play at 1700, 1900") and state == check_setup.MISSING
               for text, state in found.items())
    assert check_setup.report((check_setup.engines,)) == 1


def test_a_refused_question_to_lichess_is_explained(monkeypatch: pytest.MonkeyPatch) -> None:
    def ask(fen: str, *, database: str, **_options: object) -> dict[str, object]:
        if database == "lichess":
            raise check_setup.lichess_explorer.ExplorerError("Lichess wants a token", kind="needs_token")
        return {}

    monkeypatch.setattr(check_setup.lichess_explorer, "fetch_position", ask)
    assert said(check_setup.lichess()) == {
        "Opening statistics of master games arrive.": check_setup.OK,
        "No opening statistics for your rating: Lichess wants a token": check_setup.NOTE,
    }
