"""FastAPI app for ChessMax: puzzle trainer (/api/*) + volatility bar (/analyze/*)."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import chess
from fastapi import Depends, FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from server import db, reminders
from server.db import VALID_OPENINGS
from server.engine import analyze
from server.maia import (
    MAIA_RATINGS,
    best_move,
    maia_capabilities,
    maia_top_moves,
    normalize_maia_rating,
)
from server.opponent import OpponentUnavailable, opponent_move
from server.playout import (
    end_playout,
    list_recent_playouts,
    play_user_move,
    start_playout,
    takeback_playout,
)
from server import puzzle_rating
from server.modes import default_guess_actuals
from server.modes_api import build_modes_router
from server.mistakes_api import build_mistakes_router
from server.auth_api import build_auth_router
from server.vol_games_api import build_vol_games_router
from server.duels_api import include_duel_routers
from server.insights_api import build_insights_router
from server.reviews_api import build_reviews_router
from server.devlabels_api import build_dev_labels_router
from server.practice_api import build_practice_router
from server.piecevalues_api import build_piece_values_router
from server.endgame_api import build_endgame_router
from server.health_api import build_health_router
from server.puzzle_api import build_puzzle_router
from server.training_api import build_training_router
from server.profile_api import build_profile_router
from server.skills_api import build_skills_router
from server.study_api import build_study_router
from server.debrief_api import build_debrief_router
from server.plans_api import build_plans_router
from server.reminders_api import build_reminders_router
from server.safe_api import build_safe_router
from server.sync_api import build_sync_router
from server.daily_api import build_daily_router
from server.openings_build_api import build_openings_router
from server.repertoire_api import build_repertoire_router
from server.deps import current_user, get_connection
from server.recovery import recover_database
from server.replies import engine_reply
from server.stats import load_stats

from chess_vol.server import add_cors_middleware as add_vol_cors_middleware
from chess_vol.server import api_router as vol_api_router


FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"
VENDOR_DIR = Path(__file__).resolve().parent.parent / "node_modules"


class NoCacheStaticFiles(StaticFiles):
    """StaticFiles that asks the browser to revalidate every request.

    The app's own JS/CSS change during development; ``Cache-Control: no-cache``
    forces a conditional request (304 when unchanged, 200 when edited) so a
    plain reload always reflects the latest files instead of a stale disk copy.
    """

    async def get_response(self, path: str, scope):  # type: ignore[override]
        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = "no-cache"
        return response


class OpeningsRequest(BaseModel):
    openings: list[str] = Field(default_factory=list)


class PlayoutStartRequest(BaseModel):
    position_id: int | None = Field(default=None, ge=1)
    maia_rating: int = Field(ge=1)
    fen: str = Field(min_length=8)
    user_color: str = Field(pattern="^[wb]$")


class PlayoutMoveRequest(BaseModel):
    move: str = Field(min_length=4, max_length=5)


class VolMaiaMoveRequest(BaseModel):
    fen: str = Field(min_length=8)
    rating: int = Field(default=1500, ge=1, le=3500)


@asynccontextmanager
async def _lifespan(app: FastAPI) -> AsyncIterator[None]:
    recover_database(app.state.db_path)
    stop = threading.Event()
    clock = threading.Thread(
        target=reminders.run, args=(app.state.db_path, stop, app.state.sync_user), daemon=True
    )
    clock.start()
    yield
    stop.set()
    clock.join(timeout=5)


def create_app(db_path: str | Path | None = None) -> FastAPI:
    app = FastAPI(title="ChessMax", lifespan=_lifespan)
    app.state.db_path = db_path
    app.state.analyze_fn = analyze
    app.state.playout_move_fn = best_move
    app.state.reply_fn = engine_reply
    app.state.guess_actuals_fn = default_guess_actuals
    app.state.maia_topk_fn = maia_top_moves

    # Accounts: register / login / logout / me (sets the session cookie).
    app.include_router(build_auth_router(app))

    # The puzzle feed.
    app.include_router(build_puzzle_router(app))
    app.include_router(build_training_router())
    app.include_router(build_health_router())

    # Training modes (eval-hold, defense gym, guess, forced lines).
    app.include_router(build_modes_router(app))

    # "Is this safe?": moves from the player's games, judged at a glance.
    app.include_router(build_safe_router(app))

    # Two minutes on a game just played.
    app.include_router(build_debrief_router(app))

    # Pawn structures, their plans, and master games to guess along with.
    app.include_router(build_plans_router())

    # Shared spaced-repetition queue, and puzzles filtered by theme or rating.
    app.include_router(build_practice_router(app))

    # Linked Chess.com / Lichess accounts, synced in the background.
    app.include_router(build_sync_router(app))
    app.include_router(build_reminders_router())
    app.include_router(build_profile_router())
    app.include_router(build_study_router())
    app.include_router(build_skills_router())

    # "Your Mistakes": personalized puzzles mined from the user's Chess.com games.
    app.include_router(build_mistakes_router(app))

    # Insights runs (chess.com window → shallow reviews → Tier 1 metrics).
    app.include_router(build_insights_router(app))

    # Async persisted Game Reviews.
    app.include_router(build_reviews_router(app))

    # Per-user saved analyzed games (vol Library).
    app.include_router(build_vol_games_router(app))

    # Dev tab: manual volatility / findability labelling over stored reviews.
    app.include_router(build_dev_labels_router(app))

    # Dev tab: contextual piece values (the one engine-backed /api/dev route).
    app.include_router(build_piece_values_router(app))

    # Endgame Arena: mined endgames played out against a laddered Maia.
    app.include_router(build_endgame_router(app))

    # Opening repertoire mined from the user's own games (engine-free).
    app.include_router(build_repertoire_router(app))
    # The authored (Chessbook-style) opening builder, alongside the mined one.
    app.include_router(build_openings_router(app))

    # Daily check-in: the five-phase conductor over the modes above.
    app.include_router(build_daily_router(app))

    include_duel_routers(app)

    # Volatility Bar API (/analyze/fen, /analyze/pgn SSE, /healthz) + its CORS policy.
    add_vol_cors_middleware(app)
    # Streams (text/event-stream) are left alone by default, so progress still
    # arrives as it happens.
    app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)
    app.include_router(vol_api_router)

    if FRONTEND_DIR.exists():
        app.mount("/static", NoCacheStaticFiles(directory=FRONTEND_DIR), name="static")
    if VENDOR_DIR.exists():
        app.mount("/vendor", StaticFiles(directory=VENDOR_DIR), name="vendor")

    def _spa_index() -> FileResponse:
        index_path = FRONTEND_DIR / "index.html"
        if not index_path.exists():
            raise HTTPException(status_code=404, detail="Frontend not found")
        return FileResponse(index_path, headers={"Cache-Control": "no-cache"})

    @app.get("/sw.js")
    def service_worker() -> FileResponse:
        """Served from the root, because it may only answer for paths below its own."""

        return FileResponse(
            FRONTEND_DIR / "app" / "sw.js", media_type="text/javascript",
            headers={"Cache-Control": "no-cache"},
        )

    @app.get("/")
    def index() -> FileResponse:
        return _spa_index()

    # History-API deep links for the shell (Phase A). Keep ahead of API mounts
    # that already have their own prefixes; these paths never collide with /api
    # or /analyze.
    @app.get("/puzzles")
    @app.get("/profile")
    @app.get("/daily")
    @app.get("/daily/{rest:path}")
    @app.get("/openings")
    @app.get("/openings/{rest:path}")
    @app.get("/training")
    @app.get("/training/{rest:path}")
    @app.get("/game-review")
    @app.get("/game-review/{rest:path}")
    @app.get("/insights")
    @app.get("/insights/{rest:path}")
    @app.get("/duels")
    @app.get("/duels/{rest:path}")
    # Pre-merge aliases: Guess the Elo and Guess the Eval now share the Duels
    # tab, but old links must keep resolving.
    @app.get("/guess-the-elo")
    @app.get("/guess-the-eval")
    @app.get("/dev")
    def spa_routes(rest: str = "") -> FileResponse:  # noqa: ARG001
        return _spa_index()

    @app.get("/api/user")
    def get_user(
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        return serialize_user(user)

    @app.get("/api/openings")
    def get_openings(
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        return {
            "selected": db.parse_openings(user["selected_openings"]),
            "available": list(VALID_OPENINGS),
        }

    @app.put("/api/openings")
    def set_openings(
        request: OpeningsRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        invalid = [o for o in request.openings if o not in VALID_OPENINGS]
        if invalid:
            raise HTTPException(
                status_code=422,
                detail=f"Unknown opening(s): {', '.join(invalid)}",
            )
        serialized = db.serialize_openings(request.openings)
        connection.execute(
            "UPDATE users SET selected_openings = ? WHERE id = ?",
            (serialized, user["id"]),
        )
        connection.commit()
        return {"selected": db.parse_openings(serialized)}

    @app.get("/api/playout/capabilities")
    def get_playout_capabilities() -> dict[str, object]:
        return maia_capabilities()

    @app.post("/api/playout/start")
    def start_playout_route(
        request: PlayoutStartRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        if (
            request.position_id is not None
            and get_position_by_id(connection, request.position_id) is None
        ):
            raise HTTPException(status_code=404, detail="Position not found")
        try:
            result = start_playout(
                connection,
                user_id=int(user["id"]),
                position_id=request.position_id,
                fen=request.fen,
                maia_rating=normalize_maia_rating(request.maia_rating),
                user_color=request.user_color,
                move_selector=app.state.playout_move_fn,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {
            "playout_id": result.playout_id,
            "fen": result.fen,
            "status": result.status,
            "maia_move": result.maia_move,
            "engine": result.engine,
            "maia_rating": result.maia_rating,
            "initial_fen": result.initial_fen,
            "move_list": result.move_list,
            "supported_maia_ratings": list(MAIA_RATINGS),
        }

    @app.post("/api/playout/{playout_id}/move")
    def playout_move_route(
        playout_id: int,
        request: PlayoutMoveRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        try:
            result = play_user_move(
                connection,
                playout_id=playout_id,
                user_id=int(user["id"]),
                move_uci=request.move,
                move_selector=app.state.playout_move_fn,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except RuntimeError as exc:
            # Engine hiccup; the playout is unchanged and the move can be retried.
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        return {
            "maia_move": result.maia_move,
            "fen": result.fen,
            "status": result.status,
            "result": result.result,
            "engine": result.engine,
            "initial_fen": result.initial_fen,
            "move_list": result.move_list,
        }

    @app.post("/api/playout/{playout_id}/takeback")
    def playout_takeback_route(
        playout_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        try:
            result = takeback_playout(
                connection,
                playout_id=playout_id,
                user_id=int(user["id"]),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "fen": result.fen,
            "status": result.status,
            "engine": result.engine,
            "undone_plies": result.undone_plies,
            "initial_fen": result.initial_fen,
            "move_list": result.move_list,
        }

    @app.post("/api/playout/{playout_id}/end")
    def playout_end_route(
        playout_id: int,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        try:
            result = end_playout(
                connection,
                playout_id=playout_id,
                user_id=int(user["id"]),
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {
            "final_pgn": result.final_pgn,
            "result": result.result,
            "engine": result.engine,
        }

    @app.get("/api/playout/recent")
    def recent_playouts_route(
        limit: int = 20,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        clamped = max(1, min(100, int(limit)))
        return {"playouts": list_recent_playouts(connection, user_id=int(user["id"]), limit=clamped)}

    @app.post("/api/vol/play/maia-move")
    def vol_maia_move(request: VolMaiaMoveRequest) -> dict[str, object]:
        """Play one Maia reply from an arbitrary FEN (Game Review 2.0 Phase 5).

        Stateless and unauthenticated (the review lives on the vol tab): the
        client owns the game state and asks for the opponent's move per ply. Uses
        the same ``playout_move_fn`` seam as the trainer playouts (Maia at the
        requested rating, Stockfish fallback), so tests inject a fake.
        """
        try:
            board = chess.Board(request.fen.strip())
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=f"invalid FEN: {exc}") from exc
        if board.is_game_over(claim_draw=True):
            return {
                "move": None,
                "san": None,
                "engine": None,
                "fen": board.fen(),
                "game_over": True,
                "result": board.result(claim_draw=True),
            }
        try:
            reply = opponent_move(
                app.state.playout_move_fn, board, normalize_maia_rating(request.rating)
            )
        except OpponentUnavailable as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        san = board.san(reply.move)
        board.push(reply.move)
        over = board.is_game_over(claim_draw=True)
        return {
            "move": reply.uci,
            "san": san,
            "engine": reply.engine,
            "fen": board.fen(),
            "game_over": over,
            "result": board.result(claim_draw=True) if over else None,
        }

    @app.get("/api/stats")
    def stats_route(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        payload = load_stats(connection, int(user["id"]))
        payload["user_rating"] = int(user["rating"])
        payload["puzzle_ratings"] = puzzle_rating.summary(connection, user)
        return payload

    return app


def get_position_by_id(
    connection: sqlite3.Connection,
    position_id: int,
) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM positions WHERE id = ?",
        (position_id,),
    ).fetchone()


def serialize_user(user: sqlite3.Row) -> dict[str, object]:
    return {
        "rating": user["rating"],
        "selected_openings": db.parse_openings(user["selected_openings"]),
    }


app = create_app()
