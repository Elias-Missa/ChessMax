"""Persist game reviews (shallow/full) for Insights and Game Review."""

from __future__ import annotations

import io
import json
import logging
import re
import sqlite3
import threading
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any

import chess
import chess.engine
import chess.pgn

from chess_vol.analyze import PlyResult, analyze_pgn
from chess_vol.game_review import (
    attach_move_reviews,
    build_game_review_summary,
    coach_note,
    move_accuracy,
)
from chess_vol.second_look import look_again, wanted
from core.clocks import MoveTime, low_clock_seconds, move_times
from core.coach import MISSED
from core.evaluation import to_mover, win_prob_cp
from core.findability import FindabilityConstants
from core.grading import MISTAKE_MIN, is_blunder
from core.phases import PhaseTracker
from core.volatility import TopLine, VolatilityResult
from server import game_identity, when
from server.findability_features import constants_version, payload_from_ply
from server.position_cache import CachingEngine, put_features, get_features, params_nodes
from server.tactic_tags import tag_tactics

# Insights / placeholder reviews — keep MultiPV=3 (spec) but a modest depth so
# 30-day windows finish in a reasonable time on one Stockfish process.
SHALLOW_DEPTH = 10
SHALLOW_MULTIPV = 3
FULL_DEPTH = 18
FULL_MULTIPV = 6

#: Bump when grades, phases, book moves, tags or the coach's sentences change.
#: Stored reviews are then graded again from their own data when next read.
GRADING_VERSION = 4
#: Tactic tags on small slips are noise.
TAG_MIN_LOSS = MISTAKE_MIN
FIXABLE_MIN_FINDABILITY = 60

logger = logging.getLogger("server.reviews")


EventFn = Callable[[str, dict[str, Any]], None]


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


_ECO_CODE_RE = re.compile(r"^[A-E]\d{2}$")


def eco_code(headers: Any, meta: dict[str, Any] | None = None) -> str | None:
    """The ECO code (``A00``–``E99``), never a URL.

    Chess.com's API puts its *opening URL* in the game object's ``eco`` field,
    while the PGN carries the real code in ``[ECO]``. Taking the metadata first
    without checking the shape wrote URLs into ``games.eco``.
    """

    meta = meta or {}
    for candidate in (meta.get("eco"), headers.get("ECO") if headers else None):
        if isinstance(candidate, str) and _ECO_CODE_RE.match(candidate.strip().upper()):
            return candidate.strip().upper()
    return None


def opening_name(headers: Any, meta: dict[str, Any] | None = None) -> str | None:
    """Human opening name for a game, whatever the source calls it.

    Lichess ships an ``[Opening]`` header. Chess.com ships neither that nor a
    name in the API payload — only ``[ECOUrl]``, e.g.
    ``.../openings/Sicilian-Defense-Najdorf-Variation-6.Bg5``. Without this the
    Insights opening tree groups every chess.com game under "Unknown opening".
    """

    meta = meta or {}
    for key in ("opening_name", "opening"):
        value = meta.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
        if isinstance(value, dict):  # lichess nests {"eco": ..., "name": ...}
            name = value.get("name")
            if isinstance(name, str) and name.strip():
                return name.strip()

    direct = headers.get("Opening") if headers else None
    if direct and direct.strip() and direct.strip() != "?":
        return direct.strip()

    url = (headers.get("ECOUrl") if headers else None) or meta.get("eco_url")
    if not url:
        # Chess.com's API ``eco`` field is the opening URL, not the code.
        candidate = meta.get("eco")
        if isinstance(candidate, str) and "/openings/" in candidate:
            url = candidate
    if not url:
        return None
    slug = str(url).rstrip("/").rsplit("/", 1)[-1]
    words: list[str] = []
    for token in slug.split("-"):
        # The slug tails off into the move continuation ("6.Bg5", "2.dxe5").
        if not token or token[0].isdigit():
            break
        words.append(token)
    name = " ".join(words).strip()
    return name or None


def known_game(
    connection: Any, user_id: int, *, game_id: str | None, pgn: str
) -> Any | None:
    """The caller's own copy of this game, so that a review never doubles it.

    A synced game is stored under the site's id. Pasting the same game, or
    asking for a deeper look at it, has only the text; the site's link in the
    headers says that they are one game.
    """

    url = game_identity.game_url(pgn)
    # A PGN Site can be a tournament page shared by many games. Only use
    # links to individual games for matching, or match an exact legacy PGN.
    if url and not game_identity.is_game_link(url):
        url = None
    return connection.execute(
        "SELECT g.game_id, g.pgn FROM reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.user_id = ? AND (g.game_id = ? OR instr(g.pgn, ?) > 0 OR g.pgn = ?) "
        "ORDER BY g.game_id = ? DESC LIMIT 1",
        (user_id, game_id, f'"{url}"' if url else "\0", pgn, game_id),
    ).fetchone()


def upsert_game(
    connection: Any,
    *,
    game_id: str,
    source: str,
    pgn: str,
    meta: dict[str, Any] | None = None,
) -> None:
    meta = meta or {}
    game = chess.pgn.read_game(io.StringIO(pgn))
    headers = game.headers if game is not None else {}
    result = (
        game_identity.result_from_chesscom(meta)
        or headers.get("Result")
        or meta.get("result")
    )
    connection.execute(
        """
        INSERT INTO games (
            game_id, source, pgn, white_name, black_name, white_rating, black_rating,
            result, time_class, time_control, eco, opening_name, played_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(game_id) DO UPDATE SET
            pgn=excluded.pgn,
            white_name=COALESCE(excluded.white_name, games.white_name),
            black_name=COALESCE(excluded.black_name, games.black_name),
            white_rating=COALESCE(excluded.white_rating, games.white_rating),
            black_rating=COALESCE(excluded.black_rating, games.black_rating),
            result=COALESCE(excluded.result, games.result),
            time_class=COALESCE(excluded.time_class, games.time_class),
            time_control=COALESCE(excluded.time_control, games.time_control),
            eco=COALESCE(excluded.eco, games.eco),
            opening_name=COALESCE(excluded.opening_name, games.opening_name),
            played_at=COALESCE(excluded.played_at, games.played_at)
        """,
        (
            game_id,
            source,
            pgn,
            meta.get("white_username") or headers.get("White"),
            meta.get("black_username") or headers.get("Black"),
            _int_or_none(meta.get("white_rating") or headers.get("WhiteElo")),
            _int_or_none(meta.get("black_rating") or headers.get("BlackElo")),
            result,
            meta.get("time_class") or None,
            meta.get("time_control") or headers.get("TimeControl"),
            eco_code(headers, meta),
            opening_name(headers, meta),
            when.played_at(meta, pgn),
        ),
    )
    connection.commit()


def _int_or_none(value: Any) -> int | None:
    try:
        return int(value) if value is not None and str(value).strip() != "" else None
    except (TypeError, ValueError):
        return None


def rating_from_pgn(pgn: str, color: str) -> int | None:
    """The player's rating as the PGN states it, when it is a believable one."""

    headers = chess.pgn.read_headers(io.StringIO(pgn))
    rating = _int_or_none(headers.get(f"{color.capitalize()}Elo")) if headers else None
    return rating if rating is not None and 100 <= rating <= 3500 else None


def find_review(
    connection: Any,
    *,
    user_id: int,
    game_id: str,
    depth_tier: str,
) -> Any | None:
    return connection.execute(
        "SELECT * FROM reviews WHERE user_id = ? AND game_id = ? AND depth_tier = ?",
        (user_id, game_id, depth_tier),
    ).fetchone()


def get_review(connection: Any, review_id: str, user_id: int | None = None) -> Any | None:
    if user_id is None:
        return connection.execute(
            "SELECT * FROM reviews WHERE review_id = ?", (review_id,)
        ).fetchone()
    return connection.execute(
        "SELECT * FROM reviews WHERE review_id = ? AND user_id = ?",
        (review_id, user_id),
    ).fetchone()


def create_pending_review(
    connection: Any,
    *,
    user_id: int,
    game_id: str,
    user_color: str,
    depth_tier: str,
    user_rating: int | None = None,
    nodes: int | None = None,
    force_new: bool = False,
) -> str:
    existing = find_review(
        connection, user_id=user_id, game_id=game_id, depth_tier=depth_tier
    )
    if existing is not None:
        if not force_new and existing["status"] == "complete":
            return str(existing["review_id"])
        if not force_new and existing["status"] in ("pending", "running"):
            return str(existing["review_id"])
        # Replace errored / forced rows.
        connection.execute(
            "DELETE FROM review_moves WHERE review_id = ?", (existing["review_id"],)
        )
        connection.execute(
            "DELETE FROM reviews WHERE review_id = ?", (existing["review_id"],)
        )
        connection.commit()
    review_id = str(uuid.uuid4())
    connection.execute(
        """
        INSERT INTO reviews (
            review_id, user_id, game_id, user_color, user_rating, depth_tier,
            status, progress, constants_version, nodes, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'pending', 0, ?, ?, ?)
        """,
        (
            review_id,
            user_id,
            game_id,
            user_color,
            user_rating,
            depth_tier,
            constants_version() if depth_tier == "full" else None,
            nodes,
            _now_iso(),
        ),
    )
    connection.commit()
    return review_id


def analyze_and_store(
    connection: Any,
    *,
    review_id: str,
    pgn: str,
    user_color: str,
    depth_tier: str,
    engine: Any,
    on_progress: Callable[[float], None] | None = None,
    attach_findability_fn: Callable[..., Any] | None = None,
    policy_fn: Callable[..., Any] | None = None,
    user_rating: int | None = None,
    engines: Sequence[Any] | None = None,
) -> dict[str, Any]:
    """Run analysis and write ``review_moves`` + summary fields on ``reviews``."""

    connection.execute(
        "UPDATE reviews SET status = 'running', progress = 0, updated_at = ? WHERE review_id = ?",
        (_now_iso(), review_id),
    )
    connection.commit()

    depth = _depth(depth_tier)
    multipv = SHALLOW_MULTIPV if depth_tier == "shallow" else FULL_MULTIPV
    const_ver = constants_version()
    findability_constants = (
        FindabilityConstants.load() if depth_tier == "full" else None
    )
    # Shared Zobrist MultiPV cache — two users reviewing the same opening
    # share engine work across review_ids. With a pool, every proxy shares the
    # one connection and therefore the one lock.
    cache_lock = threading.Lock()
    pool_inner = list(engines) if engines else [engine]
    cached_pool = [
        CachingEngine(inner, connection, lock=cache_lock) for inner in pool_inner
    ]
    cached_engine = cached_pool[0]

    def progress_cb(done: int, total: int, _ply: Any) -> None:
        if total <= 0:
            return
        frac = min(1.0, done / total)
        # A busy database may cost one step of the progress bar, never the review.
        with cache_lock:
            try:
                connection.execute(
                    "UPDATE reviews SET progress = ?, updated_at = ? WHERE review_id = ?",
                    (frac * 0.9, _now_iso(), review_id),
                )
                connection.commit()
            except sqlite3.OperationalError:
                connection.rollback()
                logger.warning("progress of review %s not written", review_id, exc_info=True)
        if on_progress:
            on_progress(frac * 0.9)

    plies = analyze_pgn(
        pgn,
        cached_engine,
        engines=cached_pool if len(cached_pool) > 1 else None,
        depth=depth,
        multipv=multipv,
        recurse_depth=0,
        progress=progress_cb,
    )
    if depth_tier == "full" and attach_findability_fn is not None:
        try:
            attach_findability_fn(plies, user_rating=user_rating)
        except Exception:  # noqa: BLE001 — findability is best-effort
            logger.exception("findability failed for review %s", review_id)

    # Human Eval + steering advice. The advice needs no human model, so it runs
    # at every tier; the Human Eval only when a policy was supplied. Both are
    # best-effort, like every other enrichment on this path.
    try:
        from chess_vol.human_review import attach_human_eval, attach_vol_advice, game_ratings

        if policy_fn is not None:
            attach_human_eval(
                plies, policy_fn,
                ratings=game_ratings(pgn, user_color=user_color, user_rating=user_rating),
            )
        attach_vol_advice(plies)
    except Exception:  # noqa: BLE001
        logger.exception("human-facing notes failed for review %s", review_id)

    connection.execute("DELETE FROM review_moves WHERE review_id = ?", (review_id,))
    book = grade_plies(plies, user_color)
    # Match the engine cache's draw history when attaching findability.
    feature_board = (
        chess.Board(plies[0].fen_before)
        if plies and policy_fn is not None and findability_constants is not None else None
    )
    for ply, graded in zip(plies, book, strict=True):
        top_lines = [_line_json(line) for line in ply.volatility.top_lines or []]
        detail: dict[str, Any] = {
            "fen_before": ply.fen_before,
            "fen_after": ply.fen_after,
            "move_uci": ply.move_uci,
            "eval_cp": ply.eval_cp,
            "eval_after_cp": ply.review.eval_after_cp_white if ply.review else None,
            "top_lines": top_lines,
            **_second_look(ply),
        }
        if ply.vol_advice is not None:
            detail["vol_advice"] = ply.vol_advice.as_dict()
        if ply.human_eval is not None:
            detail["human_eval"] = ply.human_eval.as_dict()
        if (
            policy_fn is not None
            and findability_constants is not None
            and ply.volatility.reason is None
        ):
            try:
                feat = payload_from_ply(ply, policy_fn, findability_constants)
            except Exception:  # noqa: BLE001 — features are best-effort
                logger.exception("findability features failed at ply %s", ply.ply)
                feat = None
            if feat and feature_board is not None:
                detail["findability_features"] = feat
                _share_features(connection, feature_board, feat, depth, multipv,
                                cached_engine.engine_version)

        if feature_board is not None:
            feature_board.push_uci(ply.move_uci)
        found = ply.findability
        connection.execute(
            """
            INSERT INTO review_moves (
                review_id, ply, san, is_user_move, phase, is_book, classification,
                win_prob, delta_w, volatility, findability, findability_personal,
                r_find, time_spent, clock_remaining, tactic_tags, detail
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                review_id, ply.ply, ply.san, *graded.columns(),
                None if ply.volatility.score is None else float(ply.volatility.score),
                None if found is None else int(found.score),
                None if found is None or found.personal is None else float(found.personal),
                None if found is None or found.r_find is None else int(found.r_find),
                ply.time.spent, ply.time.left, graded.tags,
                json.dumps(detail),
            ),
        )

    summary = build_game_review_summary(plies, pgn) if plies else None
    connection.execute(
        """
        UPDATE reviews SET
            status = 'complete', progress = 1, nodes = ?, detail_json = ?,
            engine_version = ?, constants_version = ?, grading_version = ?, updated_at = ?
        WHERE review_id = ?
        """,
        (
            params_nodes(depth, multipv),
            json.dumps({"summary": summary}, default=str) if summary else None,
            cached_engine.engine_version,
            const_ver if depth_tier == "full" else None,
            GRADING_VERSION,
            _now_iso(),
            review_id,
        ),
    )
    out = summarize_review(connection, review_id)
    connection.commit()
    if on_progress:
        on_progress(1.0)
    return out


def _line_json(line: TopLine) -> dict[str, Any]:
    return {
        "uci": line.uci, "san": line.san, "eval_cp": line.eval_cp, "mate": line.mate,
        "pv_san": list(line.pv_san),
    }


def _second_look(ply: PlyResult) -> dict[str, Any]:
    """What the second look adds to a stored move, only where there is something."""

    out: dict[str, Any] = {}
    if ply.answer is not None:
        out["answer"] = _line_json(ply.answer)
    if ply.again is not None:
        out["again"] = {"best": ply.again[0], "reply": ply.again[1]}
        # Read once, for the report and the practice cards. A chance missed comes
        # first: it is the move the player is asked to find.
        out["tactics"] = [
            {"kind": reason.kind, "line": list(reason.line)}
            for reason in sorted(ply.review.why if ply.review else (), key=lambda r: r.kind != MISSED)
            if reason.is_tactic
        ]
    if ply.positions is not None:
        out["positions"] = ply.positions
    return out


def _share_features(
    connection: Any, board: chess.Board, feat: dict[str, Any], depth: int, multipv: int,
    engine_version: str,
) -> None:
    """Share a feature vector across users through ``position_cache``."""

    existing = get_features(
        connection, board, depth=depth, multipv=multipv, engine_version=engine_version
    )
    if existing is not None:
        put_features(
            connection, board, depth=depth, multipv=multipv, engine_version=engine_version,
            features={**existing, "findability": feat},
        )


@dataclass(frozen=True)
class GradedMove:
    """The columns of ``review_moves`` that follow from the move and its grade."""

    is_user: bool
    phase: str
    is_book: bool
    classification: str | None
    win_prob: float
    delta_w: float | None
    tags: str | None

    def columns(self) -> tuple[Any, ...]:
        return (
            int(self.is_user), self.phase, int(self.is_book), self.classification,
            self.win_prob, self.delta_w,
        )


def grade_plies(plies: Sequence[Any], user_color: str) -> list[GradedMove]:
    """Grade analysed plies for one player. No engine, no database.

    Whose move it is comes from the position, not from the ply number: a game
    that starts from a set-up position can begin with Black.
    """

    user_is_white = user_color == "white"
    phases = PhaseTracker()
    out: list[GradedMove] = []
    last_uci: str | None = None
    for ply in plies:
        board = chess.Board(ply.fen_before)
        is_user = board.turn == (chess.WHITE if user_is_white else chess.BLACK)
        review = ply.review
        loss = None if review is None else float(review.expected_points_loss) * 100.0
        label = None if review is None else review.classification
        tags = None
        # Both sides are tagged: "you miss forks" only means something next to how
        # often the opponents in the same games missed them.
        if loss is not None and loss >= TAG_MIN_LOSS and ply.volatility.top_lines:
            best = ply.volatility.top_lines[0]
            found = tag_tactics(
                board, best.uci, last_uci=last_uci, pv_uci=_line_uci(board, best)
            )
            tags = json.dumps(found) if found else None
        out.append(GradedMove(
            is_user=is_user,
            phase=phases.at(board, ply.ply),
            is_book=label == "book",
            classification=label,
            win_prob=win_prob_cp(ply.eval_cp),
            delta_w=loss,
            tags=tags,
        ))
        last_uci = ply.move_uci
    return out


def _line_uci(board: chess.Board, line: Any) -> list[str]:
    scratch = board.copy(stack=False)
    out: list[str] = []
    for san in line.pv_san or []:
        try:
            out.append(scratch.push_san(san).uci())
        except ValueError:
            break
    return out or [line.uci]


def regrade_review(
    connection: Any, review_id: str, *, user_color: str | None = None
) -> bool:
    """Grade a stored review again from what it already holds. No engine.

    Used when the grading rules change, and when the same game is reviewed from
    the other side. Evaluations, volatility and findability are untouched. A
    move whose value cannot be recovered keeps its stored grade.
    """

    review = connection.execute(
        "SELECT r.*, g.pgn FROM reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.review_id = ?",
        (review_id,),
    ).fetchone()
    if review is None or review["status"] != "complete":
        return False
    color = user_color or review["user_color"] or "white"
    rows = connection.execute(
        "SELECT * FROM review_moves WHERE review_id = ? ORDER BY ply", (review_id,)
    ).fetchall()
    plies = [_stored_ply(row) for row in rows]
    if not plies or any(ply is None for ply in plies):
        # Rows without a stored position cannot be graded again; leave them.
        connection.execute(
            "UPDATE reviews SET grading_version = ? WHERE review_id = ?",
            (GRADING_VERSION, review_id),
        )
        connection.commit()
        return False

    attach_move_reviews(plies, review["pgn"], final_eval_cp=_stored_final_eval(rows[-1]))
    times = move_times(chess.pgn.read_game(io.StringIO(review["pgn"])))
    for index, (row, ply, graded) in enumerate(
        zip(rows, plies, grade_plies(plies, color), strict=True)
    ):
        # Older rows did not keep the engine's lines, which "brilliant" needs.
        had_line = any(line.pv_san for line in ply.volatility.top_lines)
        if ply.review is None or (
            not had_line and row["classification"] == "brilliant" and not graded.delta_w
        ):
            graded = replace(
                graded, classification=row["classification"], delta_w=row["delta_w"]
            )
        time = times[index] if index < len(times) else MoveTime()
        if ply.review is not None:
            detail = json.loads(row["detail"])
            detail["eval_after_cp"] = ply.review.eval_after_cp_white
            detail.update(_second_look(ply))
            connection.execute(
                "UPDATE review_moves SET detail = ? WHERE review_id = ? AND ply = ?",
                (json.dumps(detail), review_id, row["ply"]),
            )
        connection.execute(
            "UPDATE review_moves SET is_user_move = ?, phase = ?, is_book = ?, "
            "classification = ?, win_prob = ?, delta_w = ?, tactic_tags = ?, "
            "time_spent = ?, clock_remaining = ? WHERE review_id = ? AND ply = ?",
            (*graded.columns(), graded.tags, time.spent, time.left, review_id, row["ply"]),
        )
    connection.execute(
        "UPDATE reviews SET user_color = ?, grading_version = ?, updated_at = ? "
        "WHERE review_id = ?",
        (color, GRADING_VERSION, _now_iso(), review_id),
    )
    _refresh_summary(connection, review, plies)
    summarize_review(connection, review_id)
    connection.commit()
    return True


def _stored_ply(row: Any) -> Any | None:
    try:
        detail = json.loads(row["detail"] or "")
        if chess.Move.from_uci(detail["move_uci"]) not in chess.Board(
            detail["fen_before"]
        ).legal_moves:
            return None
        lines = [_stored_line(line) for line in detail.get("top_lines") or []]
        again = detail.get("again")
        return PlyResult(
            ply=int(row["ply"]), san=str(row["san"]),
            fen_before=str(detail["fen_before"]),
            fen_after=str(detail.get("fen_after") or detail["fen_before"]),
            eval_cp=int(detail["eval_cp"]), move_uci=str(detail["move_uci"]),
            volatility=VolatilityResult(
                score=row["volatility"], raw_cp=None, local_raw_cp=None,
                best_eval_cp=int(detail["eval_cp"]), top_lines=lines,
            ),
            answer=_stored_line(detail["answer"]) if detail.get("answer") else None,
            again=(again["best"], again["reply"]) if again else None,
            positions=detail.get("positions"),
        )
    except (KeyError, TypeError, ValueError):
        return None


def _stored_line(line: dict[str, Any]) -> TopLine:
    return TopLine(
        uci=str(line["uci"]), san=str(line.get("san") or line["uci"]),
        pv_san=list(line.get("pv_san") or []), eval_cp=int(line["eval_cp"]),
        mate=line.get("mate"),
    )


def move_notes(rows: Sequence[Any]) -> list[dict[str, Any] | None]:
    """What a live review says about each move, rebuilt for a stored one.

    Accuracy, the chances before and after and the coach line all follow from
    stored columns, so they are worked out on reading instead of being saved.
    ``None`` for a move that was never graded.
    """

    plies = [_stored_ply(row) for row in rows]
    out: list[dict[str, Any] | None] = []
    for index, (row, ply) in enumerate(zip(rows, plies, strict=True)):
        if ply is None or row["delta_w"] is None or not row["classification"]:
            out.append(None)
            continue
        loss = float(row["delta_w"]) / 100.0
        before = float(row["win_prob"])
        after = max(0.0, before - loss)
        note = coach_note(
            plies, index, str(row["classification"]), before, after,
            json.loads(row["tactic_tags"] or "[]"),
        )
        out.append({
            "accuracy": 100.0 if row["is_book"] else move_accuracy(loss),
            "expected_points_before": before,
            "expected_points_after": after,
            "coach": note.text,
            "shows": note.shows,
        })
    return out


_MARKS = {
    "brilliant": chess.pgn.NAG_BRILLIANT_MOVE, "great": chess.pgn.NAG_GOOD_MOVE,
    "inaccuracy": chess.pgn.NAG_DUBIOUS_MOVE, "mistake": chess.pgn.NAG_MISTAKE,
    "miss": chess.pgn.NAG_MISTAKE, "blunder": chess.pgn.NAG_BLUNDER,
}


def annotated_pgn(connection: Any, review_id: str, *, user_id: int) -> str | None:
    """A review as PGN that other programs can open. ``None`` when there is none."""

    review = connection.execute(
        "SELECT g.pgn FROM reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.review_id = ? AND r.user_id = ? AND r.status = 'complete'",
        (review_id, user_id),
    ).fetchone()
    game = chess.pgn.read_game(io.StringIO(review["pgn"])) if review else None
    if game is None:
        return None
    rows = connection.execute(
        "SELECT * FROM review_moves WHERE review_id = ? ORDER BY ply", (review_id,)
    ).fetchall()
    for node, row, note in zip(list(game.mainline()), rows, move_notes(rows), strict=False):
        if note is None:
            continue
        detail = json.loads(row["detail"])
        if row["classification"] in _MARKS:
            node.nags = {_MARKS[row["classification"]]}
            node.comment = note["coach"]
            best = (detail.get("top_lines") or [{}])[0]
            _add_variation(node.parent, best.get("pv_san") or [])
        if detail.get("eval_after_cp") is not None:
            score = chess.engine.Cp(int(detail["eval_after_cp"]))
            node.set_eval(chess.engine.PovScore(score, chess.WHITE))
    return str(game) + "\n"


def _add_variation(node: Any, sans: Sequence[str]) -> None:
    board = node.board()
    for san in sans:
        try:
            move = board.parse_san(san)
        except ValueError:
            return
        node = node.add_variation(move)
        board.push(move)


def _stored_final_eval(row: Any) -> int | None:
    """The last position's evaluation, from the side to move after the last move."""

    detail = json.loads(row["detail"])
    after = detail.get("eval_after_cp")
    if after is None:
        return None
    return to_mover(after, not chess.Board(detail["fen_before"]).turn)


def _refresh_summary(connection: Any, review: Any, plies: list[Any]) -> None:
    summary = build_game_review_summary(plies, review["pgn"])
    connection.execute(
        "UPDATE reviews SET detail_json = ? WHERE review_id = ?",
        (json.dumps({"summary": summary}, default=str), review["review_id"]),
    )


def ensure_graded(connection: Any, review_ids: Sequence[str]) -> int:
    """Bring reviews graded under older rules up to date. Returns how many."""

    done = 0
    for review_id in review_ids:
        row = connection.execute(
            "SELECT grading_version FROM reviews WHERE review_id = ? AND status = 'complete'",
            (review_id,),
        ).fetchone()
        if row is not None and int(row["grading_version"] or 0) < GRADING_VERSION:
            done += int(regrade_review(connection, review_id))
    return done


def _unexplained(connection: Any, review_id: str) -> list[int]:
    """Moves of a finished review that lost enough for a second look and had none."""

    review = connection.execute(
        "SELECT depth_tier FROM reviews WHERE review_id = ? AND status = 'complete'", (review_id,)
    ).fetchone()
    return [] if review is None else [int(row["ply"]) for row in connection.execute(
        "SELECT ply FROM review_moves WHERE review_id = ? AND delta_w >= ? AND NOT is_book "
        "AND detail NOT LIKE '%\"again\"%' ORDER BY ply",
        (review_id, wanted(_depth(review["depth_tier"])).least),
    )]


def _depth(tier: str) -> int:
    return SHALLOW_DEPTH if tier == "shallow" else FULL_DEPTH


def lacks_second_look(connection: Any, review_id: str) -> bool:
    """Whether a review was made before there was a second look at its mistakes."""

    return bool(_unexplained(connection, review_id))


def add_second_look(connection: Any, review_id: str, engines: Sequence[Any]) -> bool:
    """Give an older review the second look it lacks. Returns whether it changed.

    Best effort: the review stands without it, the coach only has less to say.
    """

    waiting = set(_unexplained(connection, review_id))
    if not waiting:
        return False
    rows = connection.execute(
        "SELECT r.*, v.depth_tier FROM review_moves r JOIN reviews v ON v.review_id = r.review_id "
        "WHERE r.review_id = ? ORDER BY r.ply", (review_id,)
    ).fetchall()
    plies = [_stored_ply(row) for row in rows]
    if any(ply is None for ply in plies):
        return False
    losses = [float(row["delta_w"]) if row["ply"] in waiting else None for row in rows]
    try:
        look_again(plies, losses, engines, wanted(_depth(rows[0]["depth_tier"])))
    except (RuntimeError, OSError, ValueError, chess.engine.EngineError):
        logger.warning("no second look at review %s", review_id, exc_info=True)
        return False
    for row, ply in zip(rows, plies, strict=True):
        if row["ply"] in waiting:
            connection.execute(
                "UPDATE review_moves SET detail = ? WHERE review_id = ? AND ply = ?",
                (json.dumps({**json.loads(row["detail"]), **_second_look(ply)}), review_id, row["ply"]),
            )
    # The key moments and the summary quote the coach.
    regrade_review(connection, review_id)
    connection.commit()
    return True


def summarize_review(connection: Any, review_id: str) -> dict[str, Any]:
    """Write the per-player totals on ``reviews`` from its moves."""

    review = connection.execute(
        "SELECT r.user_color, r.depth_tier, r.detail_json, g.result, g.time_control "
        "FROM reviews r JOIN games g ON g.game_id = r.game_id WHERE r.review_id = ?",
        (review_id,),
    ).fetchone()
    color = review["user_color"] or "white"
    totals = connection.execute(
        "SELECT COALESCE(SUM(delta_w), 0) AS total, "
        "CASE WHEN COUNT(findability) > 0 THEN "
        "SUM(CASE WHEN findability > ? THEN delta_w ELSE 0 END) END AS fixable "
        "FROM review_moves WHERE review_id = ? AND is_user_move = 1",
        (FIXABLE_MIN_FINDABILITY, review_id),
    ).fetchone()
    try:
        summary = (json.loads(review["detail_json"] or "{}") or {}).get("summary") or {}
    except json.JSONDecodeError:
        summary = {}
    out = {
        "review_id": review_id,
        "accuracy": (summary.get("accuracy") or {}).get(color),
        "total_loss": float(totals["total"]),
        "fixable_loss": float(totals["fixable"])
        if review["depth_tier"] == "full" and totals["fixable"] is not None else None,
        "loss_type": classify_loss_type(connection, review_id, color),
    }
    connection.execute(
        "UPDATE reviews SET accuracy = ?, total_loss = ?, fixable_loss = ?, loss_type = ? "
        "WHERE review_id = ?",
        (out["accuracy"], out["total_loss"], out["fixable_loss"], out["loss_type"], review_id),
    )
    return out


def classify_loss_type(connection: Any, review_id: str, user_color: str) -> str | None:
    """How the game was lost, or ``None`` when it was not lost.

    Checked in this order, so each lost game gets its most specific name:

    * ``converted_then_lost`` - stood above 80% to win at some point.
    * ``scramble`` - over half of what was given away went while under a tenth
      of the starting time was left.
    * ``never_in_it`` - under 35% on every move from move 5 to move 15.
    * ``cliff`` - one blunder from a playable position.
    * ``bleed`` - none of these: the game slipped away in small steps.
    """

    game = connection.execute(
        "SELECT g.result, g.time_control FROM reviews r "
        "JOIN games g ON g.game_id = r.game_id WHERE r.review_id = ?",
        (review_id,),
    ).fetchone()
    lost = game is not None and game["result"] == ("0-1" if user_color == "white" else "1-0")
    if not lost:
        return None
    rows = connection.execute(
        "SELECT ply, win_prob, delta_w, clock_remaining FROM review_moves "
        "WHERE review_id = ? AND is_user_move = 1 ORDER BY ply",
        (review_id,),
    ).fetchall()
    if not rows:
        return None

    def chance(row: Any) -> float:
        return 0.5 if row["win_prob"] is None else float(row["win_prob"])

    def cost(row: Any) -> float:
        return float(row["delta_w"] or 0.0)

    if any(chance(r) > 0.8 for r in rows):
        return "converted_then_lost"
    total = sum(cost(r) for r in rows)
    low = low_clock_seconds(game["time_control"])
    rushed = sum(
        cost(r) for r in rows
        if r["clock_remaining"] is not None and float(r["clock_remaining"]) < low
    )
    if total > 0 and rushed / total > 0.5:
        return "scramble"
    early = [r for r in rows if 9 <= int(r["ply"]) <= 30]
    if early and all(chance(r) < 0.35 for r in early):
        return "never_in_it"
    if any(is_blunder(cost(r)) and chance(r) >= 0.35 for r in rows):
        return "cliff"
    return "bleed"


def mark_review_error(connection: Any, review_id: str, message: str) -> None:
    connection.execute(
        "UPDATE reviews SET status = 'error', detail_json = ?, updated_at = ? WHERE review_id = ?",
        (json.dumps({"error": message}), _now_iso(), review_id),
    )
    connection.commit()


#: What the library shows of a game; the PGN and the per-move detail are left out.
_LIST_FIELDS = """r.review_id, r.game_id, r.user_color, r.user_rating, r.depth_tier, r.accuracy,
    r.fixable_loss, r.total_loss, r.loss_type, r.created_at, g.white_name, g.black_name,
    g.white_rating, g.black_rating, g.result, g.played_at, g.time_class, g.source, g.opening_name"""

LIST_ORDER = {
    "played": "COALESCE(g.played_at, r.created_at)",
    "reviewed": "r.created_at",
    "sharpest": "(SELECT AVG(volatility) FROM review_moves m WHERE m.review_id = r.review_id)",
    "costliest": "r.total_loss",
}


def list_reviews(
    connection: Any,
    user_id: int,
    *,
    limit: int = 20,
    offset: int = 0,
    search: str = "",
    order: str = "reviewed",
    game_id: str | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """One page of finished reviews, and how many there are in all."""

    words = f"%{search.strip()}%"
    source = """
        FROM reviews r JOIN games g ON g.game_id = r.game_id
        WHERE r.user_id = ? AND r.status = 'complete'
          AND (g.white_name LIKE ? OR g.black_name LIKE ? OR g.opening_name LIKE ?
               OR (? = '%%' AND g.opening_name IS NULL))
          AND (? IS NULL OR r.game_id = ?)
          -- The quick pass is only a stand-in until the full one is there.
          AND (r.depth_tier = 'full' OR NOT EXISTS (
              SELECT 1 FROM reviews f WHERE f.user_id = r.user_id AND f.game_id = r.game_id
                AND f.depth_tier = 'full' AND f.status = 'complete'))
    """
    params = (user_id, words, words, words, words, game_id, game_id)
    total = connection.execute(f"SELECT COUNT(*) {source}", params).fetchone()[0]
    rows = connection.execute(
        f"SELECT {_LIST_FIELDS} {source} "
        f"ORDER BY {LIST_ORDER[order]} DESC, r.review_id LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    ids = [row["review_id"] for row in rows]
    marks = ",".join("?" * len(ids))
    moves: dict[str, dict[str, Any]] = {
        row["review_id"]: dict(row)
        for row in connection.execute(
            f"""
            SELECT review_id, COUNT(*) AS ply_count, AVG(volatility) AS avg_v,
                   SUM(is_user_move = 1 AND classification = 'blunder') AS blunders
            FROM review_moves WHERE review_id IN ({marks}) GROUP BY review_id
            """,
            ids,
        )
    }
    curves: dict[str, list[float]] = {}
    for row in connection.execute(
        f"SELECT review_id, win_prob FROM review_moves WHERE review_id IN ({marks}) "
        "AND is_user_move = 1 AND win_prob IS NOT NULL ORDER BY review_id, ply",
        ids,
    ):
        curves.setdefault(row["review_id"], []).append(row["win_prob"])
    items = []
    for row in rows:
        counts = moves.get(row["review_id"], {})
        items.append({
            **dict(row),
            "opponent": row["black_name"] if row["user_color"] == "white" else row["white_name"],
            "sparkline": curves.get(row["review_id"], [])[:40],
            "ply_count": counts.get("ply_count", 0),
            "avg_v": counts.get("avg_v"),
            "blunders": counts.get("blunders") or 0,
        })
    return items, int(total)


def delete_review(connection: Any, review_id: str, *, user_id: int) -> bool:
    """Remove the player's reviews of that game, quick and full. The game row stays."""

    ids = [
        row[0] for row in connection.execute(
            "SELECT review_id FROM reviews WHERE user_id = ? AND game_id = "
            "(SELECT game_id FROM reviews WHERE review_id = ? AND user_id = ?)",
            (user_id, review_id, user_id),
        )
    ]
    with connection:
        connection.execute(
            "DELETE FROM shared_games WHERE user_id = ? AND game_id = "
            "(SELECT game_id FROM reviews WHERE review_id = ? AND user_id = ?)",
            (user_id, review_id, user_id),
        )
        for one in ids:
            connection.execute("DELETE FROM review_moves WHERE review_id = ?", (one,))
            connection.execute("DELETE FROM reviews WHERE review_id = ?", (one,))
    return bool(ids)
