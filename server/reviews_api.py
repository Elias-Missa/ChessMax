"""Async Game Review persistence API (POST/GET /api/review*)."""

from __future__ import annotations

import contextlib
import json
import logging
import secrets
import os
import sqlite3
import threading
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, Field

from chess_vol.engine import Engine
from core.findability import FindabilityConstants, band_for
from server import db
from server import game_identity
from server.deps import current_user, get_connection
from server.findability_features import ensure_fresh_findability, score_from_payload
from server.reviews import (
    add_second_look,
    analyze_and_store,
    annotated_pgn,
    create_pending_review,
    delete_review,
    ensure_graded,
    find_review,
    get_review,
    known_game,
    lacks_second_look,
    list_reviews,
    mark_review_error,
    move_notes,
    rating_from_pgn,
    regrade_review,
    upsert_game,
)

logger = logging.getLogger("server.reviews")

#: Opens one review engine. Tests put a fake here.
ENGINE_FACTORY: Callable[[], Any] = Engine


def review_engine_count() -> int:
    """How many Stockfish processes a single review may walk the game on.

    Defaults to half the cores, capped at 6 so a review never starves the rest
    of the app. Every engine is single-threaded and each position is analysed
    from a clean transposition table, so the pool size changes wall-clock time
    and nothing else. ``CHESS_REVIEW_ENGINES=1`` walks the game serially.
    """
    raw = os.environ.get("CHESS_REVIEW_ENGINES")
    if raw:
        try:
            return max(1, min(16, int(raw)))
        except ValueError:
            pass
    return max(1, min(6, (os.cpu_count() or 2) // 2))


def _findability_detail(
    detail: Any,
    score: int,
    constants: FindabilityConstants,
    user_rating: int | None = None,
) -> dict[str, Any]:
    """Rebuild band / curve / alternate for one stored move.

    The band always comes back (it is a pure function of the score). The curve
    and the alternate move need the stored feature vector, which only full-tier
    reviews carry — shallow rows get the band alone.
    """
    out: dict[str, Any] = {"band": band_for(score, constants)}
    payload = detail.get("findability_features") if isinstance(detail, dict) else None
    if not isinstance(payload, dict) or not payload.get("moves"):
        return out
    try:
        result = score_from_payload(payload, constants, user_rating=user_rating)
    except Exception:  # noqa: BLE001 — display extra, never fail the read
        logger.exception("findability detail rebuild failed")
        return out
    if result is None:
        return out
    out["band"] = result.band
    out["curve"] = [[int(r), float(v)] for r, v in result.curve]
    out["forced"] = bool(result.forced)
    if result.alternate is not None:
        out["alternate"] = {
            "uci": result.alternate.uci,
            "san": result.alternate.san,
            "delta_w": float(result.alternate.delta_w),
            "pi": float(result.alternate.pi),
        }
    return out


class ReviewStartRequest(BaseModel):
    pgn: str = Field(min_length=10)
    source: Literal["chesscom", "lichess", "pgn"] = "pgn"
    user_color: Literal["white", "black"] = "white"
    user_rating: int | None = Field(default=None, ge=100, le=3500)
    depth_tier: Literal["shallow", "full"] = "full"
    game_url: str | None = None
    #: A game already in the caller's library, to analyse again or deeper.
    game_id: str | None = Field(default=None, max_length=200)
    meta: dict[str, Any] | None = None


#: What a shared link shows. Ids and the account behind it stay out.
SHARED_FIELDS = frozenset({
    "user_color", "depth_tier", "detail", "moves", "pgn", "white_name", "black_name",
    "white_rating", "black_rating", "result", "played_at", "time_class",
})


def _review_payload(connection: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
    """One finished review with its moves, as the review page reads it."""

    review_id = row["review_id"]
    game = connection.execute(
        "SELECT pgn, white_name, black_name, white_rating, black_rating, result, "
        "played_at, time_class, source FROM games WHERE game_id = ?",
        (row["game_id"],),
    ).fetchone()
    moves = connection.execute(
        "SELECT ply, san, is_user_move, phase, classification, win_prob, delta_w, "
        "volatility, findability, findability_personal, r_find, time_spent, "
        "clock_remaining, is_book, tactic_tags, detail FROM review_moves WHERE review_id = ? ORDER BY ply",
        (review_id,),
    ).fetchall()
    # The three findability columns are the *score*; the band, the C_A curve
    # and the realistic alternate move live only in the stored feature
    # vector. Rebuilding them here (pure math over cached `pi_r`, no engine)
    # is what lets a re-opened review show the same panel the live SSE run
    # did — otherwise the panel renders a bare meter with no band.
    constants = FindabilityConstants.load()
    try:
        row_rating = int(row["user_rating"]) if row["user_rating"] is not None else None
    except (TypeError, ValueError):
        row_rating = None
    move_list = []
    for m, note in zip(moves, move_notes(moves), strict=True):
        d = {**dict(m), "note": note}
        if d.get("detail"):
            try:
                d["detail"] = json.loads(d["detail"])
            except json.JSONDecodeError:
                pass
        if d.get("findability") is not None:
            d["findability_detail"] = _findability_detail(
                d.get("detail"), int(d["findability"]), constants, row_rating
            )
        move_list.append(d)
    detail = None
    if row["detail_json"]:
        try:
            detail = json.loads(row["detail_json"])
        except json.JSONDecodeError:
            detail = row["detail_json"]
    payload = {
        **dict(row),
        "detail": detail,
        "moves": move_list,
    }
    if game is not None:
        payload.update({
            "pgn": game["pgn"],
            "white_name": game["white_name"],
            "black_name": game["black_name"],
            "white_rating": game["white_rating"],
            "black_rating": game["black_rating"],
            "result": game["result"],
            "played_at": game["played_at"],
            "time_class": game["time_class"],
            "source": game["source"],
        })
    return payload


def build_reviews_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api")
    jobs_lock = threading.Lock()
    active_reviews: set[str] = set()

    def _run_job(review_id: str, pgn: str, user_color: str, depth_tier: str, user_rating: int | None) -> None:
        connection = db.connect(app.state.db_path)
        try:
            analyze_fn = getattr(app.state, "review_analyze_fn", None)
            if analyze_fn is not None:
                analyze_fn(
                    connection,
                    review_id=review_id,
                    pgn=pgn,
                    user_color=user_color,
                    depth_tier=depth_tier,
                    user_rating=user_rating,
                )
                return

            from chess_vol.findability_review import attach_findability
            from core.human import best_available_policy

            # Every ply is an independent search, so the game is walked on a
            # small pool of single-threaded engines rather than one. Fixed-depth
            # MultiPV barely benefits from Stockfish's own SMP (more threads
            # searches more nodes for the same depth), but N processes on N
            # positions scales almost linearly and leaves each position's
            # numbers untouched.
            with contextlib.ExitStack() as stack:
                pool = [stack.enter_context(ENGINE_FACTORY()) for _ in range(review_engine_count())]
                policy = best_available_policy()
                attach_fn = None
                if depth_tier == "full" and policy is not None:
                    def attach_fn(plies: Any, user_rating: int | None = None) -> None:  # noqa: ANN401
                        attach_findability(plies, policy, user_rating=user_rating)

                analyze_and_store(
                    connection,
                    review_id=review_id,
                    pgn=pgn,
                    user_color=user_color,
                    depth_tier=depth_tier,
                    engine=pool[0],
                    engines=pool if len(pool) > 1 else None,
                    attach_findability_fn=attach_fn,
                    policy_fn=policy,
                    user_rating=user_rating,
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("review job failed")
            mark_review_error(connection, review_id, repr(exc))
        finally:
            connection.close()
            with jobs_lock:
                active_reviews.discard(review_id)

    def _run_second_look(review_id: str) -> None:
        """The review is finished already, so without an engine it stays as it is."""

        connection = db.connect(app.state.db_path)
        try:
            with contextlib.ExitStack() as stack:
                pool = [stack.enter_context(ENGINE_FACTORY()) for _ in range(review_engine_count())]
                add_second_look(connection, review_id, pool)
        except Exception:  # noqa: BLE001
            logger.warning("no second look at review %s", review_id, exc_info=True)
        finally:
            connection.close()
            with jobs_lock:
                active_reviews.discard(review_id)

    def _start(review_id: str, job: Any, *args: Any) -> bool:
        """Run a job on this review, unless one is running already."""

        with jobs_lock:
            if review_id in active_reviews:
                return False
            active_reviews.add(review_id)
        threading.Thread(target=job, args=(review_id, *args), daemon=True).start()
        return True

    def _ensure_job(
        review_id: str,
        *,
        pgn: str,
        user_color: str,
        depth_tier: str,
        user_rating: int | None,
    ) -> bool:
        """Start a worker if this review isn't already running in-process.

        Recovers jobs orphaned by a server restart (row still pending/running
        in SQLite but no live thread).
        """

        return _start(review_id, _run_job, pgn, user_color, depth_tier, user_rating)

    @router.post("/review")
    def start_review(
        body: ReviewStartRequest,
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        meta = dict(body.meta or {})
        if body.game_url:
            meta.setdefault("url", body.game_url)
        connection = db.connect(app.state.db_path)
        try:
            known = known_game(connection, int(user["id"]), game_id=body.game_id, pgn=body.pgn)
            if known is not None:
                game_id, body.pgn = known["game_id"], known["pgn"]
            else:
                game_id = game_identity.resolve_game_id(
                    source=body.source, pgn=body.pgn, meta=meta, url=body.game_url,
                    user_id=int(user["id"]),
                )
            # The PGN usually says how strong the player was; a review without a
            # rating cannot say how likely *they* were to find a move.
            if body.user_rating is None:
                body.user_rating = rating_from_pgn(body.pgn, body.user_color)
            if known is None:
                upsert_game(
                    connection, game_id=game_id, source=body.source, pgn=body.pgn, meta=meta
                )
            existing = None
            # A finished full review answers a request for a quick one too.
            for tier in dict.fromkeys(("full", body.depth_tier)):
                found = find_review(
                    connection, user_id=int(user["id"]), game_id=game_id, depth_tier=tier
                )
                if tier == body.depth_tier or (found and found["status"] == "complete"):
                    existing = found
                    break
            if existing is not None and existing["status"] == "complete":
                # The same game seen from the other side: the engine work
                # stands, only whose mistakes they are changes.
                if existing["user_color"] != body.user_color:
                    regrade_review(
                        connection, str(existing["review_id"]), user_color=body.user_color
                    )
                if lacks_second_look(connection, str(existing["review_id"])):
                    _start(str(existing["review_id"]), _run_second_look)
                return {
                    "review_id": existing["review_id"],
                    "cached": True,
                    "status": "complete",
                    "game_id": game_id,
                    "depth_tier": existing["depth_tier"],
                }

            review_id = create_pending_review(
                connection,
                user_id=int(user["id"]),
                game_id=game_id,
                user_color=body.user_color,
                depth_tier=body.depth_tier,
                user_rating=body.user_rating,
                force_new=existing is not None and existing["status"] == "error",
            )
        finally:
            connection.close()

        _ensure_job(
            review_id,
            pgn=body.pgn,
            user_color=body.user_color,
            depth_tier=body.depth_tier,
            user_rating=body.user_rating,
        )

        return {
            "review_id": review_id,
            "cached": False,
            "status": "pending",
            "game_id": game_id,
        }

    @router.get("/review/{review_id}")
    def get_review_route(
        review_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        # Asked before anything is read: once it says no, nothing more is written.
        with jobs_lock:
            busy = review_id in active_reviews
        row = get_review(connection, review_id, user_id=int(user["id"]))
        if row is None:
            raise HTTPException(status_code=404, detail="Review not found")
        # Resume orphaned pending/running rows (e.g. after server restart).
        if row["status"] in ("pending", "running"):
            game_row = connection.execute(
                "SELECT pgn FROM games WHERE game_id = ?", (row["game_id"],)
            ).fetchone()
            if game_row is not None and game_row["pgn"]:
                rating = row["user_rating"]
                try:
                    rating = int(rating) if rating is not None else None
                except (TypeError, ValueError):
                    rating = None
                resumed = _ensure_job(
                    review_id,
                    pgn=game_row["pgn"],
                    user_color=row["user_color"] or "white",
                    depth_tier=row["depth_tier"] or "full",
                    user_rating=rating,
                )
                if resumed:
                    logger.info("resumed orphaned review job %s", review_id)
        # B.3: constants refit → recompute scores from stored features (no engine).
        if row["status"] == "complete":
            try:
                ensure_graded(connection, [review_id])
                ensure_fresh_findability(connection, review_id)
                row = get_review(connection, review_id, user_id=int(user["id"])) or row
            except Exception:  # noqa: BLE001
                logger.exception("findability recompute failed for %s", review_id)
        payload = _review_payload(connection, row)
        shared = connection.execute(
            "SELECT token FROM shared_games WHERE user_id = ? AND game_id = ?",
            (int(user["id"]), row["game_id"]),
        ).fetchone()
        return {
            **payload, "share_token": None if shared is None else shared["token"],
            # A finished review can still be getting its second look.
            "busy": busy, "lacks_second_look": not busy and lacks_second_look(connection, review_id),
        }

    @router.post("/review/{review_id}/share")
    def share_review(
        review_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, str]:
        """A read-only link to the review of this game. Asking again gives the same link."""

        row = get_review(connection, review_id, user_id=int(user["id"]))
        if row is None or row["status"] != "complete":
            raise HTTPException(status_code=404, detail="Review not found")
        with connection:
            connection.execute(
                "INSERT OR IGNORE INTO shared_games (token, user_id, game_id) VALUES (?, ?, ?)",
                (secrets.token_urlsafe(18), int(user["id"]), row["game_id"]),
            )
        token = connection.execute(
            "SELECT token FROM shared_games WHERE user_id = ? AND game_id = ?",
            (int(user["id"]), row["game_id"]),
        ).fetchone()["token"]
        return {"token": token}

    @router.delete("/review/{review_id}/share")
    def unshare_review(
        review_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, bool]:
        with connection:
            gone = connection.execute(
                "DELETE FROM shared_games WHERE user_id = ? AND game_id = "
                "(SELECT game_id FROM reviews WHERE review_id = ? AND user_id = ?)",
                (int(user["id"]), review_id, int(user["id"])),
            ).rowcount
        return {"removed": bool(gone)}

    @router.get("/shared/{token}")
    def get_shared_review(
        token: str, connection: sqlite3.Connection = Depends(get_connection)
    ) -> dict[str, object]:
        """The shared review, for anyone who has the link. No account needed."""

        row = connection.execute(
            "SELECT r.* FROM shared_games s "
            "JOIN reviews r ON r.user_id = s.user_id AND r.game_id = s.game_id "
            "WHERE s.token = ? AND r.status = 'complete' ORDER BY r.depth_tier = 'full' DESC",
            (token,),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="This link no longer works.")
        payload = _review_payload(connection, row)
        return {k: v for k, v in payload.items() if k in SHARED_FIELDS}

    @router.get("/review/{review_id}/pgn")
    def export_review(
        review_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> Response:
        """The game as a PGN with evaluations, marks and the coach's comments."""

        text = annotated_pgn(connection, review_id, user_id=int(user["id"]))
        if text is None:
            raise HTTPException(status_code=404, detail="Review not found")
        return Response(text, media_type="application/x-chess-pgn", headers={
            "Content-Disposition": 'attachment; filename="chessmax-review.pgn"',
        })

    @router.get("/reviews")
    def list_reviews_route(
        limit: int = Query(default=20, ge=1, le=200),
        offset: int = Query(default=0, ge=0),
        q: str = Query(default="", max_length=80),
        order: Literal["played", "reviewed", "sharpest", "costliest"] = "reviewed",
        game_id: str | None = Query(default=None, max_length=200),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        items, total = list_reviews(
            connection, int(user["id"]), limit=limit, offset=offset, search=q, order=order,
            game_id=game_id,
        )
        return {"reviews": items, "total": total}

    @router.delete("/review/{review_id}")
    def delete_review_route(
        review_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        if not delete_review(connection, review_id, user_id=int(user["id"])):
            raise HTTPException(status_code=404, detail="Review not found")
        return {"deleted": True}

    return router
