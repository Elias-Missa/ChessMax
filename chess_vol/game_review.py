"""Chess.com-style expected-points move review and game summaries."""

from __future__ import annotations

import io
import math
import statistics
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Literal, NamedTuple

import chess
import chess.pgn

from chess_vol.config import MATE_BASE
from core.coach import Reason, Seen, explain, proof, reasons
from core.evaluation import to_white
from core.grading import label_for_loss
from core.openings import is_book as in_book
from core.openings import opening_at

if TYPE_CHECKING:
    from chess_vol.analyze import PlyResult


ReviewLabel = Literal[
    "brilliant",
    "great",
    "best",
    "excellent",
    "good",
    "book",
    "inaccuracy",
    "mistake",
    "miss",
    "blunder",
]

#: Labels of moves that lost something worth explaining.
POOR = frozenset({"inaccuracy", "mistake", "miss", "blunder"})

REVIEW_SYMBOLS: dict[ReviewLabel, str] = {
    "brilliant": "!!",
    "great": "!",
    "best": "★",
    "excellent": "👍",
    "good": "✓",
    "book": "📖",
    "inaccuracy": "?!",
    "mistake": "?",
    "miss": "❌",
    "blunder": "??",
}

REVIEW_COLORS: dict[ReviewLabel, str] = {
    "brilliant": "#1BACA6",
    "great": "#5C8BB0",
    "best": "#7DB249",
    "excellent": "#96BC4B",
    "good": "#A4BA65",
    "book": "#A88865",
    "inaccuracy": "#E3AF35",
    "mistake": "#CA6830",
    "miss": "#FF7769",
    "blunder": "#B33430",
}

def detect_opening(
    results: list[PlyResult], headers: object | None = None
) -> dict[str, object] | None:
    """Identify the game's opening (spec §0: chess.com-parity).

    Prefers the PGN ``[Opening]``/``[ECO]`` headers when the game carries them
    (lichess/chess.com exports do); otherwise names the last position reached
    that is on the Lichess openings list. Returns ``None`` when nothing matches,
    for example a game that started from a set-up position.
    """

    if headers is not None:
        get = getattr(headers, "get", None)
        if callable(get):
            name = str(get("Opening", "") or "").strip()
            eco = str(get("ECO", "") or "").strip()
            variation = str(get("Variation", "") or "").strip()
            if name and name != "?":
                if variation and variation != "?" and variation.lower() not in name.lower():
                    name = f"{name}: {variation}"
                return {"name": name, "eco": eco or None, "source": "headers"}

    found = None
    if results:
        board = chess.Board(results[0].fen_before)
        for result in results:
            try:
                board.push_uci(result.move_uci)
            except ValueError:
                break
            found = opening_at(board) or found
    if found is None:
        return None
    return {"name": found.name, "eco": found.eco, "source": "book"}


def compute_key_moments(
    results: list[PlyResult], *, limit: int = 4, min_swing: float = 0.10
) -> list[dict[str, object]]:
    """Pick the game's turning points (spec §0: chess.com-parity "key moments").

    A moment scores on how much expected value the move shed, with a bonus when
    it flipped who was winning (crossed the 0.5 line). Returns up to ``limit``
    moments sorted by impact, each carrying the 0-based ply ``index`` the review
    UI uses to navigate. Empty when the game had no move above ``min_swing``.
    """

    scored: list[tuple[float, dict[str, object]]] = []
    for idx, result in enumerate(results):
        review = result.review
        if review is None:
            continue
        swing = review.expected_points_loss
        before = review.expected_points_before
        after = review.expected_points_after
        # A genuine lead change straddles 0.5 on both sides by a margin — a
        # 0.50→0.49 nudge from an equal position is not a turning point.
        lead_change = (before - 0.5) * (after - 0.5) < 0 and (
            min(abs(before - 0.5), abs(after - 0.5)) >= 0.05
        )
        score = swing + (0.15 if lead_change else 0.0)
        if score < min_swing:
            continue
        side = "white" if chess.Board(result.fen_before).turn == chess.WHITE else "black"
        scored.append(
            (
                score,
                {
                    "ply": result.ply,
                    "index": idx,
                    "san": result.san,
                    "side": side,
                    "classification": review.classification,
                    "swing_pct": round(swing * 100, 1),
                    "lead_change": lead_change,
                    "reason": review.coach,
                },
            )
        )
    scored.sort(key=lambda item: (-item[0], item[1]["ply"]))
    return [moment for _, moment in scored[:limit]]


@dataclass(frozen=True)
class MoveReview:
    classification: ReviewLabel
    symbol: str
    color: str
    expected_points_before: float
    expected_points_after: float
    expected_points_loss: float
    accuracy: float
    best_move_uci: str | None
    best_move_san: str | None
    best_line_san: tuple[str, ...]
    eval_after_cp_white: int
    coach: str
    #: The reasons behind ``coach`` (``core.coach.reasons``).
    why: tuple[Reason, ...] = ()
    #: What the page can put on a board for it: the moves that prove the first
    #: (``core.coach.proof``), or two positions to compare (``second_look.compare``).
    shows: dict[str, object] | None = None


def win_probability(cp: int | float) -> float:
    """Convert a White- or player-POV centipawn score to Win%."""

    bounded = max(-10_000.0, min(10_000.0, float(cp)))
    return 50.0 + 50.0 * (
        2.0 / (1.0 + math.exp(-0.00368208 * bounded)) - 1.0
    )


def expected_points(cp: int | float) -> float:
    """Expected score in ``[0, 1]`` (the spec's Win% divided by 100)."""

    return win_probability(cp) / 100.0


def move_accuracy(expected_points_loss: float) -> float:
    """CAPS2-style move accuracy from an expected-points loss."""

    loss_points = max(0.0, expected_points_loss) * 100.0
    value = 103.1668 * math.exp(-0.04354 * loss_points) - 3.1669
    return max(0.0, min(100.0, value))


def played_eval(
    prev: PlyResult,
    next_ply: PlyResult | None,
    *,
    final_eval_cp: int | None = None,
) -> int | None:
    """What the move played was worth, in centipawns from the mover's side.

    Two searches of the same position disagree a little, and comparing one with
    the other turned that noise into a player error: the engine's own first
    choice could come out as a mistake. So a move among the listed lines is
    valued by the *same* search that valued the best move. Any other move is
    valued by the search of the position it led to, and never above the worst
    listed line, because the first search already ranked it below that.

    ``final_eval_cp`` is the position after the last move, from the side to move
    there. ``None`` means the value is not known.
    """

    lines = prev.volatility.top_lines
    for line in lines:
        if line.uci == prev.move_uci:
            return int(line.eval_cp)

    board = chess.Board(prev.fen_before)
    try:
        board.push_uci(prev.move_uci)
    except ValueError:
        return None
    if board.is_checkmate():
        return MATE_BASE
    if board.is_stalemate() or board.is_insufficient_material():
        return 0

    if next_ply is not None:
        value = -int(next_ply.eval_cp)
    elif final_eval_cp is not None:
        value = -int(final_eval_cp)
    else:
        return None
    return min([value, *(int(line.eval_cp) for line in lines)])


def points_lost(
    ply: PlyResult, next_ply: PlyResult | None, *, final_eval_cp: int | None = None
) -> float | None:
    """The winning chances a move gave away, in points. ``None`` when not known."""

    lines = ply.volatility.top_lines
    if lines and lines[0].uci == ply.move_uci:
        return 0.0
    value = played_eval(ply, next_ply, final_eval_cp=final_eval_cp)
    if value is None:
        return None
    return 100.0 * max(0.0, expected_points(ply.eval_cp) - expected_points(value))


def _is_great(prev: PlyResult, before: float, after: float) -> bool:
    lines = prev.volatility.top_lines
    if not lines or prev.move_uci != lines[0].uci or len(lines) < 2:
        return False
    second_ep = expected_points(lines[1].eval_cp)
    only_non_losing = after - second_ep >= 0.12 and second_ep < 0.45
    swing = (before < 0.40 <= after) or (0.40 <= before <= 0.60 and after > 0.65)
    return only_non_losing and swing


def _material(board: chess.Board, color: chess.Color) -> int:
    values = {
        chess.PAWN: 1,
        chess.KNIGHT: 3,
        chess.BISHOP: 3,
        chess.ROOK: 5,
        chess.QUEEN: 9,
    }
    return sum(len(board.pieces(kind, color)) * value for kind, value in values.items())


def _is_brilliant(
    prev: PlyResult,
    before: float,
    after: float,
    *,
    player_elo: int,
) -> bool:
    if prev.move_uci != (prev.volatility.top_lines[0].uci if prev.volatility.top_lines else None):
        return False
    if after <= 0.50 or before >= 0.90:
        return False
    try:
        board = chess.Board(prev.fen_before)
        mover = board.turn
        balance_before = _material(board, mover) - _material(board, not mover)
        move = chess.Move.from_uci(prev.move_uci)
        board.push(move)
        line = prev.volatility.top_lines[0]
        if len(line.pv_san) < 2:
            return False
        reply = board.parse_san(line.pv_san[1])
        board.push(reply)
        balance_after = _material(board, mover) - _material(board, not mover)
    except (ValueError, IndexError):
        return False
    generosity = 1 if player_elo < 1400 else 2 if player_elo < 2000 else 3
    return balance_before - balance_after >= generosity


def seen(plies: Sequence[PlyResult | None], index: int) -> Seen:
    """What both looks showed around the move at ``index``, as the coach reads it."""

    ply, last = plies[index], plies[index - 1] if index else None
    after = plies[index + 1] if index + 1 < len(plies) else None
    best = next(iter(ply.volatility.top_lines), None)
    reply = next(iter(after.volatility.top_lines), None) if after is not None else ply.answer
    return Seen(
        best=tuple(best.pv_san) if best else (), reply=tuple(reply.pv_san) if reply else (),
        best_cp=ply.eval_cp, best_mate=best.mate if best else None,
        reply_mate=reply.mate if reply else None, again=ply.again,
        last=None if last is None else (last.fen_before, last.move_uci),
    )


class Note(NamedTuple):
    """The sentence under a move, the reasons in it, and what a board can show."""

    text: str
    why: tuple[Reason, ...]
    shows: dict[str, object] | None


def coach_note(
    plies: Sequence[PlyResult | None],
    index: int,
    label: str,
    before: float,
    after: float,
    tags: Sequence[str] = (),
) -> Note:
    ply, lines = plies[index], seen(plies, index)
    poor = label in POOR
    why = reasons(ply.fen_before, ply.move_uci, lines, 100.0 * (before - after)) if poor else []
    text = explain(
        ply.fen_before, ply.move_uci, label, lines, why, before=before, after=after, tags=tags
    )
    shows = proof(ply.fen_before, ply.move_uci, why[0]) if why else ply.positions if poor else None
    return Note(text, tuple(why), shows)


def _parse_elo(value: object, default: int = 1500) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return default


def attach_move_reviews(
    results: list[PlyResult], pgn: str, *, final_eval_cp: int | None = None
) -> None:
    """Attach expected-points reviews to analyzed plies in place.

    A move whose value is not known (the last move, when nothing searched the
    position after it) keeps ``review = None`` rather than a made-up zero loss.
    """

    game = chess.pgn.read_game(io.StringIO(pgn))
    headers = game.headers if game is not None else {}
    ratings = {
        chess.WHITE: _parse_elo(headers.get("WhiteElo")),
        chess.BLACK: _parse_elo(headers.get("BlackElo")),
    }
    in_theory = True

    for idx, prev in enumerate(results):
        next_ply = results[idx + 1] if idx + 1 < len(results) else None
        board = chess.Board(prev.fen_before)
        mover = board.turn
        lines = prev.volatility.top_lines
        best = lines[0] if lines else None
        played_best = bool(best and prev.move_uci == best.uci)
        value = played_eval(prev, next_ply, final_eval_cp=final_eval_cp)
        try:
            board.push_uci(prev.move_uci)
            in_theory = in_theory and in_book(board)
        except ValueError:
            in_theory = False
        if value is None:
            continue
        before = expected_points(prev.eval_cp)
        after = expected_points(value)
        loss = 0.0 if played_best else max(0.0, before - after)
        label: ReviewLabel = label_for_loss(loss * 100.0, played_best=played_best)
        # The openings list also names a few bad moves. Having a name does not
        # excuse one.
        is_book = in_theory and label not in {"mistake", "blunder"}
        if is_book:
            label = "book"
        if not is_book and label in {"best", "excellent"}:
            if _is_brilliant(prev, before, after, player_elo=ratings[mover]):
                label = "brilliant"
            elif _is_great(prev, before, after):
                label = "great"
        note = coach_note(results, idx, label, before, after)
        prev.review = MoveReview(
            classification=label,
            symbol=REVIEW_SYMBOLS[label],
            color=REVIEW_COLORS[label],
            expected_points_before=before,
            expected_points_after=after,
            expected_points_loss=loss,
            accuracy=100.0 if is_book else move_accuracy(loss),
            best_move_uci=best.uci if best else None,
            best_move_san=best.san if best else None,
            best_line_san=tuple(best.pv_san) if best else (),
            eval_after_cp_white=to_white(value, mover),
            coach=note.text,
            why=note.why,
            shows=note.shows,
        )

    for idx in range(1, len(results)):
        previous = results[idx - 1].review
        current = results[idx].review
        if previous is None or current is None:
            continue
        previous_error = previous.classification in {"mistake", "blunder"}
        failed_to_convert = current.expected_points_before >= 0.60 and current.expected_points_after <= 0.55
        if previous_error and failed_to_convert and current.classification not in {"book", "blunder"}:
            results[idx].review = replace(
                current,
                classification="miss",
                symbol=REVIEW_SYMBOLS["miss"],
                color=REVIEW_COLORS["miss"],
            )


def _side_accuracy(reviews: list[MoveReview]) -> float | None:
    if not reviews:
        return None
    accuracies = [review.accuracy for review in reviews]
    weights: list[float] = []
    for idx in range(len(reviews)):
        window = reviews[max(0, idx - 3) : min(len(reviews), idx + 5)]
        volatility = statistics.pstdev(r.expected_points_before for r in window)
        weights.append(max(0.01, volatility))
    weighted = sum(a * w for a, w in zip(accuracies, weights, strict=True)) / sum(weights)
    harmonic = len(accuracies) / sum(1.0 / max(0.01, value) for value in accuracies)
    return (weighted + harmonic) / 2.0


def build_game_review_summary(results: list[PlyResult], pgn: str) -> dict[str, object]:
    game = chess.pgn.read_game(io.StringIO(pgn))
    headers = game.headers if game is not None else {}
    names = {
        "white": headers.get("White", "White"),
        "black": headers.get("Black", "Black"),
    }
    ratings = {
        "white": _parse_elo(headers.get("WhiteElo")),
        "black": _parse_elo(headers.get("BlackElo")),
    }
    sides: dict[str, list[MoveReview]] = {"white": [], "black": []}
    counts: dict[str, dict[str, int]] = {"white": {}, "black": {}}
    for result in results:
        if result.review is None:
            continue
        side = "white" if chess.Board(result.fen_before).turn == chess.WHITE else "black"
        sides[side].append(result.review)
        label = result.review.classification
        counts[side][label] = counts[side].get(label, 0) + 1

    white_accuracy = _side_accuracy(sides["white"])
    black_accuracy = _side_accuracy(sides["black"])
    worst = max(
        (r for r in results if r.review is not None),
        key=lambda r: r.review.expected_points_loss, default=None,
    )
    if worst is None:
        coach = "Analyze a game to receive coach feedback."
    elif worst.review.classification in {"blunder", "mistake", "miss"}:
        board = chess.Board(worst.fen_before)
        dots = "." if board.turn == chess.WHITE else "..."
        coach = f"The game turned on {board.fullmove_number}{dots}{worst.san}. {worst.review.coach}"
    else:
        coach = "A well-played game with no large mistakes."
    return {
        "players": names,
        "ratings": ratings,
        "accuracy": {"white": white_accuracy, "black": black_accuracy},
        "classification_counts": counts,
        "opening": detect_opening(results, headers),
        "key_moments": compute_key_moments(results),
        "coach": coach,
    }


__all__ = [
    "MoveReview",
    "ReviewLabel",
    "attach_move_reviews",
    "build_game_review_summary",
    "compute_key_moments",
    "detect_opening",
    "expected_points",
    "move_accuracy",
    "played_eval",
    "win_probability",
]
