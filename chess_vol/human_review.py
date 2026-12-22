"""Attach the Human Eval bar and the steering advice to an analysed game.

Mirrors :mod:`chess_vol.findability_review`: both reuse the MultiPV the
volatility pass already produced, so neither costs an extra engine search, and
both mutate the ply list in place and never raise — an absent human model
leaves the fields ``None`` rather than sinking a review.

The two live together because they answer the same question from opposite
sides. Human Eval asks *whose position is this really, for a player of this
strength*; the steering advice asks *given that, is it as sharp as you want it
to be*.
"""

from __future__ import annotations

import io
from collections.abc import Mapping

import chess
import chess.pgn

from chess_vol.analyze import PlyResult
from chess_vol.findability_review import move_evals_from_ply
from core.evaluation import win_prob_cp
from core.findability import PolicyFn
from core.human_eval import HumanEvalConstants, human_eval
from core.vol_advice import VolAdviceConstants, vol_advice


Ratings = Mapping[chess.Color, int | None]


def game_ratings(
    pgn: str, *, user_color: str | None = None, user_rating: int | None = None
) -> dict[chess.Color, int | None]:
    """Each player's rating, from the PGN headers.

    A rating the user typed in wins for their own colour. When only one side is
    known, the other is assumed to be about as strong.
    """

    headers = chess.pgn.read_headers(io.StringIO(pgn))

    def header(tag: str) -> int | None:
        try:
            value = int(str(headers.get(tag, ""))) if headers is not None else 0
        except ValueError:
            return None
        return value if value > 0 else None

    ratings = {chess.WHITE: header("WhiteElo"), chess.BLACK: header("BlackElo")}
    if user_rating is not None:
        if user_color in ("white", "black"):
            ratings[user_color == "white"] = int(user_rating)
        else:
            for color, known in ratings.items():
                if known is None:
                    ratings[color] = int(user_rating)
    known_rating = ratings[chess.WHITE] or ratings[chess.BLACK]
    return {color: value or known_rating for color, value in ratings.items()}


def attach_human_eval(
    results: list[PlyResult],
    policy_fn: PolicyFn,
    constants: HumanEvalConstants | None = None,
    *,
    ratings: Ratings | None = None,
) -> None:
    """Set ``ply.human_eval`` on every scorable ply, in place.

    ``ratings`` holds one rating per colour. Each position is judged by what a
    player of the *mover's* strength would do, not by one rating for both sides.
    """

    consts = constants if constants is not None else HumanEvalConstants.load()
    for ply in results:
        if ply.volatility is None or ply.volatility.reason is not None:
            continue
        move_evals = [
            (me.move, int(me.cp))
            for me in move_evals_from_ply(ply)
            if me.cp is not None
        ]
        if not move_evals:
            continue
        try:
            ply.human_eval = human_eval(
                ply.fen_before,
                move_evals,
                policy_fn,
                mover_rating=(ratings or {}).get(chess.Board(ply.fen_before).turn),
                constants=consts,
            )
        except Exception:  # noqa: BLE001 — an enrichment must never sink a review
            ply.human_eval = None


def attach_vol_advice(
    results: list[PlyResult],
    constants: VolAdviceConstants | None = None,
) -> None:
    """Set ``ply.vol_advice`` on every ply whose consequences we can see.

    The advice is about the position the move *steered into*, so it reads the
    **next** ply — which is why the last ply of a game never gets one. The next
    ply's evaluation is from the opponent's point of view (they are to move
    there), so it is flipped back to the mover's before being judged.
    """

    consts = constants if constants is not None else VolAdviceConstants.load()
    for index, ply in enumerate(results):
        nxt = results[index + 1] if index + 1 < len(results) else None
        if nxt is None or nxt.volatility is None or ply.volatility is None:
            continue
        # `nxt.eval_cp` is side-to-move POV at the next ply, i.e. the opponent's.
        mover_win_prob = 1.0 - win_prob_cp(nxt.eval_cp)
        try:
            ply.vol_advice = vol_advice(
                win_prob=mover_win_prob,
                volatility=nxt.volatility.score,
                volatility_before=ply.volatility.score,
                constants=consts,
            )
        except Exception:  # noqa: BLE001
            ply.vol_advice = None


def attach_all(
    results: list[PlyResult],
    policy_fn: PolicyFn | None,
    *,
    ratings: Ratings | None = None,
) -> None:
    """Both enrichments. ``policy_fn=None`` still gets the steering advice,
    which needs no human model at all."""

    if policy_fn is not None:
        attach_human_eval(results, policy_fn, ratings=ratings)
    attach_vol_advice(results)


__all__ = ["attach_all", "attach_human_eval", "attach_vol_advice", "game_ratings"]
