"""Measure the numbers the review rests on, against games or labels you have.

    python -m chess_vol.calibrate_review --mode tiers --pgn games.pgn

* ``tiers``    - do quick and full reviews call the same moves blunders?
* ``deep``     - ``K_DEEP`` that puts deep volatility on the one-ply scale.
* ``unlisted`` - the estimate of good moves the engine did not list
  (``core.findability.unlisted_acceptable_share``) against every legal move.
* ``reasons``  - how many mistakes the coach explains, how many of its reasons
  survive a deeper search, and how often it would explain a harmless move.
* ``labels``   - centipawn volatility against a win-probability version, scored
  on the verdicts recorded in the Dev tab. Needs no engine.
* ``own``      - are moves scored 80 found about 80% of the time in your own
  reviewed games? Needs no engine.
* ``tags``     - how often each tactic tag agrees with the themes of the
  imported Lichess puzzles. Needs no engine.

The first four need Stockfish and take games from ``--pgn``, or from the
trainer database when it is left out.
"""

from __future__ import annotations

import argparse
import io
import json
import os
import random
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from functools import partial
from math import exp
from statistics import fmean, median
from typing import Any

import chess
import chess.pgn

from chess_vol.config import K_SHALLOW
from core.calibration import pearson_r
from core.evaluation import win_prob_cp

# ── Inputs ───────────────────────────────────────────────────────────────────


def _connect(path: str) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def _games(args: argparse.Namespace) -> list[str]:
    if args.pgn:
        out = []
        with open(args.pgn, encoding="utf-8", errors="replace") as handle:
            while (game := chess.pgn.read_game(handle)) is not None:
                out.append(str(game))
    else:
        out = [r["pgn"] for r in _connect(args.db).execute("SELECT pgn FROM games")]
    random.Random(args.seed).shuffle(out)
    return out[: args.games]


def _positions(games: Iterable[str], limit: int, seed: int) -> list[str]:
    fens = []
    for pgn in games:
        game = chess.pgn.read_game(io.StringIO(pgn))
        board = game.board()
        for ply, move in enumerate(game.mainline_moves()):
            if ply >= 10 and board.legal_moves.count() > 1:
                fens.append(board.fen())
            board.push(move)
    random.Random(seed).shuffle(fens)
    return fens[:limit]


def _spread(work: Callable[[Any], Any], items: list[Any], jobs: int) -> list[Any]:
    with ProcessPoolExecutor(jobs) as pool:
        return list(pool.map(work, items))


# ── Quick against full ───────────────────────────────────────────────────────


def _grade(settings: tuple[tuple[int, int], ...], plies: int, pgn: str) -> list[list[float | None]]:
    from chess_vol.analyze import analyze_pgn
    from chess_vol.engine import Engine
    from server.reviews import grade_plies

    out = []
    with Engine() as engine:
        for depth, multipv in settings:
            walked = analyze_pgn(pgn, engine, depth=depth, multipv=multipv, max_plies=plies)
            out.append([
                None if g.is_book else g.delta_w for g in grade_plies(walked, "white")
            ])
    return out


def agreement(quick: list[float | None], full: list[float | None], limit: float) -> dict[str, Any]:
    """How the quick grading's "costs at least ``limit``" compares with the full one's."""

    pairs = [(q, f) for q, f in zip(quick, full, strict=True) if q is not None and f is not None]
    both = sum(q >= limit and f >= limit for q, f in pairs)
    quick_n, full_n = (sum(p[i] >= limit for p in pairs) for i in (0, 1))
    return {
        "moves": len(pairs), "quick": quick_n, "full": full_n, "both": both,
        "found": both / full_n if full_n else None,
        "right": both / quick_n if quick_n else None,
        "mean_gap": fmean(abs(q - f) for q, f in pairs) if pairs else None,
    }


def run_tiers(args: argparse.Namespace) -> None:
    from core.grading import BLUNDER_MIN, MISTAKE_MIN
    from server.reviews import FULL_DEPTH, FULL_MULTIPV, SHALLOW_MULTIPV

    quick = [(depth, SHALLOW_MULTIPV) for depth in args.depths]
    graded = _spread(
        partial(_grade, ((FULL_DEPTH, FULL_MULTIPV), *quick), args.plies), _games(args), args.jobs
    )
    columns = [[v for game in graded for v in game[i]] for i in range(len(quick) + 1)]
    for (depth, _), column in zip(quick, columns[1:], strict=True):
        for name, limit in (("blunder", BLUNDER_MIN), ("mistake", MISTAKE_MIN)):
            print(f"depth {depth} {name}: {_round(agreement(column, columns[0], limit))}")


# ── Deep scale ───────────────────────────────────────────────────────────────


def _raw_pair(recurse: int, depth: int, fen: str) -> tuple[float, float] | None:
    from chess_vol.engine import Engine
    from core.volatility import compute_volatility

    with Engine() as engine:
        result = compute_volatility(chess.Board(fen), engine, depth=depth, recurse_depth=recurse)
    return None if result.raw_cp is None else (float(result.local_raw_cp), float(result.raw_cp))


def deep_scale(pairs: list[tuple[float, float]]) -> float:
    """The K at which the median deep score equals the median one-ply score.

    ``score = 100 (1 - exp(-raw / K))`` rises with ``raw``, so equal medians of
    the score need ``K_deep / K_shallow`` equal to the ratio of the raw medians.
    """

    return K_SHALLOW * median(d for _, d in pairs) / median(s for s, _ in pairs)


def run_deep(args: argparse.Namespace) -> None:
    fens = _positions(_games(args), args.positions, args.seed)
    for recurse in args.recurse:
        rows = _spread(partial(_raw_pair, recurse, args.depth), fens, args.jobs)
        pairs = [r for r in rows if r is not None and r[0] > 0]
        scale = deep_scale(pairs)
        shown = [100 * (1 - exp(-d / K_SHALLOW)) for _, d in pairs]
        print(f"recurse {recurse}: {len(pairs)} positions, K_DEEP = {scale:.0f}; at "
              f"{K_SHALLOW:.0f} the median deep score is {median(shown):.0f}, one-ply "
              f"{median(100 * (1 - exp(-s / K_SHALLOW)) for s, _ in pairs):.0f}")


# ── Good moves the engine did not list ───────────────────────────────────────


def _unlisted(depth: int, multipv: int, tau: float, fen: str) -> tuple[float, float] | None:
    from chess_vol.engine import Engine
    from core.findability import unlisted_acceptable_share
    from core.volatility import info_to_cp

    board = chess.Board(fen)
    legal = board.legal_moves.count()
    if legal <= multipv:
        return None
    with Engine() as engine:
        lines = engine.analyse(board, depth=depth, multipv=multipv)
        everything = engine.analyse(board, depth=depth, multipv=legal)
    listed = [win_prob_cp(info_to_cp(i, board.turn)) for i in lines]
    full = sorted((win_prob_cp(info_to_cp(i, board.turn)) for i in everything), reverse=True)
    real = sum((full[0] - p) * 100 <= tau for p in full[multipv:]) / (legal - multipv)
    return unlisted_acceptable_share(listed, tau, legal - multipv), real


def run_unlisted(args: argparse.Namespace) -> None:
    from core.findability import FindabilityConstants

    tau = FindabilityConstants.load().tau
    fens = _positions(_games(args), args.positions, args.seed)
    rows = _spread(partial(_unlisted, args.depth, 6, tau), fens, args.jobs)
    pairs = [r for r in rows if r is not None]
    open_rows = [r for r in pairs if r[1] > 0]
    print(f"{len(pairs)} positions, {len(open_rows)} with good moves beyond the listed six")
    print(f"mean share: estimated {fmean(e for e, _ in pairs):.3f}, real "
          f"{fmean(r for _, r in pairs):.3f}")
    print(f"mean error: estimate {fmean(abs(e - r) for e, r in pairs):.3f}, assuming none "
          f"{fmean(r for _, r in pairs):.3f}; r {pearson_r(*map(list, zip(*pairs, strict=True))):.2f}")


# ── Reasons for mistakes ─────────────────────────────────────────────────────

#: Depth at which a reason is searched again, from its first move on. The second
#: look of a quick review goes to 12.
PROOF_DEPTH = 17
#: A move that costs no more than this many points needs no reason.
HARMLESS = 2.0


def holds(engine: Any, ply: Any, last: tuple[str, str] | None, reason: Any) -> bool:
    """Whether a deeper search still shows the reason, give or take a pawn."""

    from chess_vol.second_look import answer_to, play_out
    from core.coach import ALLOWED, balances

    board = chess.Board(ply.fen_after if reason.kind == ALLOWED else ply.fen_before)
    first = board.parse_san(reason.line[0])
    if reason.mate_in is not None:
        board.push(first)
        answer = answer_to(engine, board.fen(), PROOF_DEPTH)[1]
        return board.is_checkmate() or (answer is not None and (answer.mate or 0) < 0)
    line = play_out(engine, board.fen(), first.uci(), PROOF_DEPTH)
    left = balances(ply.fen_before, ply.move_uci, last, line, line)[reason.kind]
    return bool(left) and left[-1].points >= max(1, reason.gain.points - 1)


def _explain(pgn: str) -> Counter[str]:
    from chess_vol.analyze import analyze_pgn
    from chess_vol.engine import Engine
    from chess_vol.game_review import seen
    from chess_vol.second_look import QUICK, look_again
    from core.coach import CASTLING, reasons
    from core.grading import BLUNDER_MIN, MISTAKE_MIN
    from server.reviews import SHALLOW_DEPTH, SHALLOW_MULTIPV, grade_plies

    out: Counter[str] = Counter()
    with Engine() as engine:
        plies = analyze_pgn(pgn, engine, depth=SHALLOW_DEPTH, multipv=SHALLOW_MULTIPV)
        costs = [None if g.is_book else g.delta_w for g in grade_plies(plies, "white")]

        def why(index: int, cost: float) -> list[Any]:
            return reasons(plies[index].fen_before, plies[index].move_uci, seen(plies, index), cost)

        for index, cost in enumerate(costs):
            if cost is not None and cost >= MISTAKE_MIN:
                found = why(index, cost)
                out.update(mistakes=1, explained=bool(found))
                for reason in found:
                    if reason.kind != CASTLING:
                        out.update(reasons=1, hold=holds(engine, plies[index], seen(plies, index).last, reason))
        # The same rule on moves that cost nothing, as if each had been a mistake.
        harmless = [
            i for i, (ply, cost) in enumerate(zip(plies, costs, strict=True))
            if cost is not None and cost <= HARMLESS and ply.move_uci != ply.volatility.top_lines[0].uci
        ]
        picked = random.Random(pgn).sample(harmless, min(4, len(harmless)))
        cost = (MISTAKE_MIN + BLUNDER_MIN) / 2
        look_again(plies, [cost if i in picked else None for i in range(len(plies))], [engine], QUICK)
        for index in picked:
            out.update(harmless=1, harmless_explained=bool(why(index, cost)))
    return out


def run_reasons(args: argparse.Namespace) -> None:
    games = _games(args)
    n = sum(_spread(_explain, games, args.jobs), Counter())
    if not n["reasons"] or not n["harmless"]:
        print(f"{len(games)} games hold {n['mistakes']} mistakes; take more of them.")
        return
    print(f"{n['mistakes']} mistakes in {len(games)} games: {n['explained'] / n['mistakes']:.0%} have a reason")
    print(f"{n['hold'] / n['reasons']:.0%} of {n['reasons']} reasons hold at depth {PROOF_DEPTH}")
    print(f"{n['harmless_explained'] / n['harmless']:.1%} of {n['harmless']} harmless moves would get one")


# ── Without an engine ────────────────────────────────────────────────────────


def win_volatility(evals_cp: list[int], k: float = 12.0) -> float | None:
    """Volatility from drops in win probability instead of centipawns.

    A gap at +8 means little here without any damping rule. ``k`` only sets the
    scale; ranking, which the comparison uses, does not depend on it.
    """

    if len(evals_cp) < 2:
        return None
    probs = sorted((win_prob_cp(e) * 100 for e in evals_cp), reverse=True)
    weights = [1 / i for i in range(1, len(probs))]
    raw = sum(w * (probs[0] - p) for w, p in zip(weights, probs[1:], strict=True)) / sum(weights)
    return 100 * (1 - exp(-raw / k))


def run_labels(args: argparse.Namespace) -> None:
    """The label says which way the shown number should move, so what is wanted
    is roughly ``shown + step * delta``; the version nearer to it in rank wins."""

    from server.devlabels import VOLATILITY_LABELS

    rows = _connect(args.db).execute(
        "SELECT dl.volatility, dl.volatility_label, rm.detail FROM dev_labels dl "
        "JOIN review_moves rm ON rm.review_id = dl.review_id AND rm.ply = dl.ply "
        "WHERE dl.volatility_label IS NOT NULL AND dl.volatility IS NOT NULL"
    ).fetchall()
    wanted, cp_version, win_version = [], [], []
    for row in rows:
        lines = (json.loads(row["detail"] or "{}").get("top_lines")) or []
        score = win_volatility([l["eval_cp"] for l in lines if l.get("eval_cp") is not None])
        if score is None:
            continue
        wanted.append(row["volatility"] + 15 * VOLATILITY_LABELS[row["volatility_label"]])
        cp_version.append(float(row["volatility"]))
        win_version.append(score)
    if len(wanted) < 50:
        print(f"{len(wanted)} labels; at least 50 are needed for an answer. Label more in /dev.")
        return
    print(f"{len(wanted)} labels, agreement with what was asked for: centipawns "
          f"{pearson_r(cp_version, wanted):.3f}, win probability "
          f"{pearson_r(win_version, wanted):.3f}. The label was given while looking at the "
          "centipawn number, which favours it.")


def run_own(args: argparse.Namespace) -> None:
    """Personal findability against what the player did."""

    from core.findability import FindabilityConstants

    tau = FindabilityConstants.load().tau
    bins: dict[int, list[tuple[float, bool]]] = defaultdict(list)
    for row in _connect(args.db).execute(
        "SELECT findability_personal AS p, delta_w FROM review_moves "
        "WHERE is_user_move = 1 AND is_book = 0 AND findability_personal IS NOT NULL "
        "AND delta_w IS NOT NULL"
    ):
        chance = float(row["p"])
        bins[min(9, int(chance * 10))].append((chance, float(row["delta_w"]) <= tau))
    total = sum(map(len, bins.values()))
    if total < 200:
        print(f"{total} scored moves; at least 200 are needed. Run full reviews of more games.")
        return
    for key in sorted(bins):
        rows = bins[key]
        print(f"scored {fmean(c for c, _ in rows):.0%}: found "
              f"{fmean(hit for _, hit in rows):.0%} of {len(rows)}")
    error = sum(
        abs(fmean(c for c, _ in rows) - fmean(h for _, h in rows)) * len(rows)
        for rows in bins.values()
    ) / total
    print(f"{total} moves, average gap {error:.1%}")


#: Lichess themes that count as agreeing with one of our tags.
TAG_THEMES = {
    "fork": {"fork"}, "pin": {"pin"}, "skewer": {"skewer"},
    "discovered_attack": {"discoveredAttack", "discoveredCheck", "doubleCheck"},
    "back_rank": {"backRankMate"},
    "overloaded_defender": {"deflection", "overloading", "capturingDefender", "attraction"},
    "zwischenzug": {"intermezzo"},
    "deflection": {"deflection", "attraction", "capturingDefender"},
}


def tag_precision(rows: Iterable[tuple[str, list[str], set[str]]]) -> dict[str, tuple[int, int]]:
    """``tag -> (times given, times a theme agrees)``."""

    from server.tactic_tags import tag_tactics

    given: Counter[str] = Counter()
    right: Counter[str] = Counter()
    for fen, line, themes in rows:
        for tag in tag_tactics(chess.Board(fen), line[0], pv_uci=line):
            given[tag] += 1
            right[tag] += bool(TAG_THEMES[tag] & themes)
    return {tag: (n, right[tag]) for tag, n in given.items()}


def run_tags(args: argparse.Namespace) -> None:
    rows = _connect(args.db).execute(
        "SELECT fen, solution_moves, themes FROM positions WHERE classification = 'tactical' "
        "AND source LIKE 'lichess%' AND id % 97 = ? LIMIT ?",
        (args.seed % 97, args.positions),
    ).fetchall()
    if len(rows) < 500:
        print(f"{len(rows)} puzzles; import the Lichess set first (pipeline.import_puzzles).")
        return
    found = tag_precision(
        (
            r["fen"], str(r["solution_moves"]).replace(",", " ").split(),
            {t.strip() for t in str(r["themes"] or "").split(",")},
        )
        for r in rows
    )
    for tag, (n, right) in sorted(found.items(), key=lambda kv: -kv[1][0]):
        flag = "" if right >= 0.8 * n else "   below 80%: do not show"
        print(f"{tag}: {right}/{n} = {right / n:.0%}{flag}")


def _round(row: dict[str, Any]) -> dict[str, Any]:
    return {k: round(v, 3) if isinstance(v, float) else v for k, v in row.items()}


MODES = {
    "tiers": run_tiers, "deep": run_deep, "unlisted": run_unlisted, "reasons": run_reasons,
    "labels": run_labels, "own": run_own, "tags": run_tags,
}


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("--mode", choices=MODES, required=True)
    parser.add_argument("--db", default=os.environ.get("CHESS_TRAINER_DB", "data/trainer.db"))
    parser.add_argument("--pgn", help="games to use instead of the ones in the database")
    parser.add_argument("--games", type=int, default=50)
    parser.add_argument("--plies", type=int, default=None, help="only the first N plies of a game")
    parser.add_argument("--positions", type=int, default=200)
    parser.add_argument("--depth", type=int, default=14, help="for deep and unlisted")
    parser.add_argument("--depths", type=int, nargs="+", default=[10, 12, 14], help="for tiers")
    parser.add_argument("--recurse", type=int, nargs="+", default=[2], help="for deep")
    parser.add_argument("--jobs", type=int, default=max(1, (os.cpu_count() or 2) - 1))
    parser.add_argument("--seed", type=int, default=0)
    args = parser.parse_args(argv)
    MODES[args.mode](args)


if __name__ == "__main__":
    main()
