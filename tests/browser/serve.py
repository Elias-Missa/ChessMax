"""The app on a fresh database with a few known positions, for the browser tests.

``python tests/browser/serve.py [port]``. Stockfish is the real one; Chess.com
is replaced by the games in ``games.json``, played by ``demo_player``.
"""

from __future__ import annotations

import json
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

import uvicorn  # noqa: E402

from pipeline.seed_demo import DEMO_POSITIONS, DemoPosition, seed_demo_positions  # noqa: E402
from server import db, opening_cache  # noqa: E402
from server.main import create_app  # noqa: E402

POSITIONS = (
    *DEMO_POSITIONS,
    DemoPosition(  # 1.c8=N is mate; a queen is not even check.
        fen="rb6/k1P5/p1K5/8/8/8/8/8 w - - 0 1", classification="tactical",
        best_move="c7c8n", solution_moves="c7c8n", themes="underPromotion",
    ),
    DemoPosition(  # Black to move and mate in one.
        fen="6k1/5ppp/8/8/8/8/r4PPP/1r4K1 b - - 0 1", classification="tactical",
        best_move="b1c1", solution_moves="b1c1", themes="testMiss",
    ),
)


def chesscom(url: str, _agent: str) -> dict:
    now = datetime.now(timezone.utc)
    games: dict[str, list[dict]] = {}
    for stored in json.loads((Path(__file__).parent / "games.json").read_text()):
        played = now - timedelta(days=stored["days_ago"])
        games.setdefault(played.strftime("%Y/%m"), []).append(
            {**stored, "end_time": int(played.timestamp())}
        )
    if url.endswith("/archives"):
        return {"archives": [f"https://api.chess.com/pub/player/demo_player/games/{m}" for m in sorted(games)]}
    return {"games": games.get("/".join(url.split("/")[-2:]), [])}


def explorer(url: str, _agent: str) -> dict:
    """Lichess's opening statistics, the same few moves everywhere."""

    rows = (("e2e4", "e4", 500, 300, 400), ("d2d4", "d4", 400, 300, 300), ("g1f3", "Nf3", 90, 60, 50))
    return {"moves": [dict(zip(("uci", "san", "white", "draws", "black"), r, strict=True)) for r in rows]}


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    with tempfile.TemporaryDirectory() as folder:
        database = Path(folder) / "browser.db"
        app = create_app(str(database))
        connection = db.connect(database)
        seed_demo_positions(connection, POSITIONS)
        connection.close()
        opening_cache.FETCH_JSON = explorer
        app.state.fetch_json = chesscom
        app.state.fetch_text = lambda *_args, **_kwargs: ""  # a Lichess account without games
        uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


if __name__ == "__main__":
    main()
