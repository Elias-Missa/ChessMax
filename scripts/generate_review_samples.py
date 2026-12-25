"""Regenerate the two example games of Game Review from real analysis.

``frontend/vol/sample.json`` is the review shown to visitors without an account
(Morphy's Opera Game, from Black's side, because Black makes the mistakes).
``frontend/vol/famous.json`` is the stretch of Kasparov-Topalov on the "Why"
page. Both come from the same code a live review runs; nothing is typed in.

    python -m scripts.generate_review_samples

Needs Stockfish. Human Eval and findability are included only when Maia is
installed; without it those panels stay hidden.
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import chess
import chess.pgn

from chess_vol.analyze import analyze_pgn
from chess_vol.cli_report import ply_to_json
from chess_vol.engine import Engine
from chess_vol.game_review import build_game_review_summary
from chess_vol.human_review import attach_vol_advice

OUT = Path(__file__).resolve().parents[1] / "frontend" / "vol"
DEPTH = 18
MULTIPV = 6

OPERA = """[Event "Paris Opera"]
[Date "1858.11.02"]
[White "Paul Morphy"]
[Black "Duke Karl / Count Isouard"]
[Result "1-0"]

1. e4 e5 2. Nf3 d6 3. d4 Bg4 4. dxe5 Bxf3 5. Qxf3 dxe5 6. Bc4 Nf6 7. Qb3 Qe7
8. Nc3 c6 9. Bg5 b5 10. Nxb5 cxb5 11. Bxb5+ Nbd7 12. O-O-O Rd8 13. Rxd7 Rxd7
14. Rd1 Qe6 15. Bxd7+ Nxd7 16. Qb8+ Nxb8 17. Rd8# 1-0
"""

IMMORTAL = """[White "Kasparov, Garry"]
[Black "Topalov, Veselin"]
[Result "1-0"]

1. e4 d6 2. d4 Nf6 3. Nc3 g6 4. Be3 Bg7 5. Qd2 c6 6. f3 b5 7. Nge2 Nbd7 8. Bh6 Bxh6
9. Qxh6 Bb7 10. a3 e5 11. O-O-O Qe7 12. Kb1 a6 13. Nc1 O-O-O 14. Nb3 exd4 15. Rxd4 c5
16. Rd1 Nb6 17. g3 Kb8 18. Na5 Ba8 19. Bh3 d5 20. Qf4+ Ka7 21. Rhe1 d4 22. Nd5 Nbxd5
23. exd5 Qd6 24. Rxd4 cxd4 25. Re7+ Kb6 26. Qxd4+ Kxa5 27. b4+ Ka4 28. Qc3 1-0
"""
#: The famous stretch: moves 18 to 28.
FROM_PLY = 34


def main() -> None:
    with Engine() as engine:
        plies = analyze_pgn(OPERA, engine, depth=DEPTH, multipv=MULTIPV, recurse_depth=0)
        attach_vol_advice(plies)
        famous = analyze_pgn(IMMORTAL, engine, depth=DEPTH, multipv=MULTIPV, recurse_depth=0)

    headers = chess.pgn.read_headers(io.StringIO(OPERA))
    sample = {
        "color": "black",
        "meta": {
            "white": headers["White"], "black": headers["Black"], "result": "1-0",
            "whiteElo": "", "blackElo": "",
        },
        "report": {
            "plies": [ply_to_json(ply) for ply in plies],
            "game_review": build_game_review_summary(plies, OPERA),
        },
    }
    (OUT / "sample.json").write_text(json.dumps(sample, separators=(",", ":")))

    rows = []
    for ply in famous[FROM_PLY:]:
        board = chess.Board(ply.fen_before)
        white = board.turn == chess.WHITE
        rows.append({
            "label": f"{board.fullmove_number}{'.' if white else '...'}{ply.san}",
            "fen": ply.fen_before,
            "eval": ply.eval_cp if white else -ply.eval_cp,
            "vol": ply.volatility.score,
        })
    (OUT / "famous.json").write_text(json.dumps({"plies": rows}, separators=(",", ":")))


if __name__ == "__main__":
    main()
