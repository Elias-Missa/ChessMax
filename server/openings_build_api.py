"""Opening-builder API (``/api/opening-book/*``).

Deliberately **not** ``/api/openings`` — that path is already the legacy
selected-openings preference (``server/main.py``), and hanging a router off the
same prefix makes which handler answers a question of registration order.

Engine and Maia arrive through ``app.state`` like the rest of the trainer, so
the routes stay testable on a box with neither:

* ``app.state.analyze_fn``   — Stockfish, for the engine dot and the eval column.
* ``app.state.maia_topk_fn`` — the strongest Maia net, for the human dot.

The Lichess explorer is reached through :mod:`server.opening_cache`, whose
``FETCH_JSON`` seam is monkey-patched in tests the same way
``chess_vol.server.ENGINE_FACTORY`` is.

**Nothing here 503s when a source is missing.** Every evidence source degrades
to an unknown dot independently and the panel still renders — a builder that
refuses to show you legal moves because a statistics service is unreachable is
worse than one that shows them with a grey dot.
"""

from __future__ import annotations

import sqlite3
from typing import Any, Literal

import chess
from fastapi import APIRouter, Depends, FastAPI, HTTPException, Query, Response
from pydantic import BaseModel, Field

from core.opening_book import OpeningBookConstants
from pipeline.ingest import IngestError
from server import (
    book_fill,
    book_games,
    book_models,
    book_practice,
    book_report,
    opening_cache,
    opening_import,
    opening_prep,
    opening_tree_stats,
    openings_build,
    opponent_prep,
)
from server.deps import current_user, get_connection
from server.opening_import import ImportProblem
from server.opening_settings import GOALS, load_settings, save_settings
from server.openings_build import COLORS, START_FEN

Color = Literal["white", "black"]


class EdgeRequest(BaseModel):
    color: str = Field(min_length=1, max_length=10)
    fen: str = Field(min_length=10, max_length=120)
    uci: str = Field(min_length=4, max_length=5)
    path: list[str] = Field(default_factory=list, max_length=80)
    note: str | None = Field(default=None, max_length=2000)
    signals: dict[str, Any] | None = None
    opening_name: str | None = Field(default=None, max_length=160)
    opening_eco: str | None = Field(default=None, max_length=10)


class EdgeDeleteRequest(BaseModel):
    color: str = Field(min_length=1, max_length=10)
    fen: str = Field(min_length=10, max_length=120)
    uci: str = Field(min_length=4, max_length=5)


class LineRequest(BaseModel):
    color: Color
    base: str = Field(default=START_FEN, min_length=10, max_length=120)
    moves: list[str] = Field(min_length=1, max_length=80)


class NoteRequest(BaseModel):
    color: Color
    fen: str = Field(min_length=10, max_length=120)
    uci: str = Field(min_length=4, max_length=5)
    note: str = Field(max_length=2000)


class RemovedMove(BaseModel):
    fen: str = Field(min_length=10, max_length=120)
    uci: str = Field(min_length=4, max_length=5)
    path: str = Field(default="", max_length=600)
    note: str | None = Field(default=None, max_length=2000)


class RestoreRequest(BaseModel):
    color: Color
    moves: list[RemovedMove] = Field(max_length=20_000)


class UndoRequest(BaseModel):
    edge_ids: list[int] = Field(max_length=20_000)


class ColorRequest(BaseModel):
    color: Color


class LookUpRequest(BaseModel):
    color: Color
    limit: int = Field(default=3, ge=1, le=10)


class FillRequest(BaseModel):
    color: Color
    fen: str | None = Field(default=None, max_length=120)


class SettingsRequest(BaseModel):
    goal: int
    rating: int | None = Field(default=None, ge=0, le=3500)


class AnswerRequest(BaseModel):
    color: Color
    fen: str = Field(min_length=10, max_length=120)
    uci: str = Field(min_length=4, max_length=5)
    hinted: bool = False


class PreviewRequest(BaseModel):
    text: str = Field(min_length=2, max_length=4_000_000)
    max_plies: int = Field(default=opening_import.MAX_PLIES, ge=2, le=120)


class ImportRequest(BaseModel):
    #: The side for chapters that ``colors`` does not name. None: work it out.
    color: str | None = Field(default=None, max_length=10)
    # Generous for a book of studies; ``MAX_MOVES`` bounds the work.
    pgn: str = Field(min_length=2, max_length=4_000_000)
    colors: dict[int, Color | None] | None = None
    max_plies: int = Field(default=opening_import.MAX_PLIES, ge=2, le=120)
    keep_mine: bool = False


class OpponentRequest(BaseModel):
    source: Literal["chesscom", "lichess"]
    name: str = Field(min_length=2, max_length=64, pattern=r"^\s*[\w-]+\s*$")


def build_openings_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api/opening-book")

    def _color(value: str) -> str:
        if value not in COLORS:
            raise HTTPException(status_code=422, detail=f"unknown colour: {value!r}")
        return value

    def _fen(value: str) -> str:
        try:
            board = chess.Board(value)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=f"invalid FEN: {exc}") from exc
        if not board.is_valid():
            raise HTTPException(status_code=422, detail="that position is not legal")
        return value

    def _engine() -> Any:
        return getattr(app.state, "analyze_fn", None)

    # ── One position ──────────────────────────────────────────────────────

    @router.get("/candidates")
    def candidates(
        fen: str = Query(default=START_FEN),
        color: str = Query(default="white"),
        path: str = Query(default="", max_length=600),
        network: bool = Query(default=True),
        engine: Literal["off", "quick", "full"] = Query(default="full"),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Every move worth knowing here. ``engine=off`` answers at once, without
        Stockfish and Maia, so the page has something to show while they think;
        ``quick`` is a first look by both, and ``full`` the evaluation to keep."""

        user_id = int(user["id"])
        found = openings_build.candidates_for(
            connection,
            _fen(fen),
            user_id=user_id,
            color=_color(color),
            analyze_fn=None if engine == "off" else _engine(),
            maia_fn=None if engine == "off" else getattr(app.state, "maia_topk_fn", None),
            constants=OpeningBookConstants.load(),
            allow_network=network,
            quick=engine == "quick",
        )
        own = book_report.own_games(connection, user_id, color)
        for row in found["candidates"]:
            row["own"] = own.record(found["fen_key"], row["uci"])
        settings = load_settings(connection, user_id)
        shares = book_report.Shares(
            connection, settings, own, OpeningBookConstants.load().own_games_min
        )
        node = openings_build.find_node(connection, user_id, color=color, fen=fen)
        return {
            **found,
            "saved": openings_build.load_edges(connection, user_id, node["id"]) if node else [],
            "chance": book_report.chance_of(path.split(), color, shares),
            "settings": settings.as_dict(),
            "problem": opening_cache.problem(),
        }

    @router.get("/evals")
    def evals(
        fen: str,
        moves: str = Query(max_length=120),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),  # noqa: ARG001 - signed in is enough
    ) -> dict[str, Any]:
        """Evaluations of moves the engine did not list by itself."""

        try:
            return {"evals": openings_build.evals_for(
                connection, _fen(fen), moves.split()[:10], _engine()
            )}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.get("/models")
    def models(
        fen: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),  # noqa: ARG001
    ) -> dict[str, Any]:
        return {"games": book_models.top_games(connection, _fen(fen)), "problem": opening_cache.problem()}

    @router.get("/models/{game_id}")
    def model_game(
        game_id: str,
        user: sqlite3.Row = Depends(current_user),  # noqa: ARG001
    ) -> dict[str, Any]:
        pgn = book_models.game_pgn(game_id)
        if pgn is None:
            raise HTTPException(status_code=503, detail="Lichess did not send that game. Try again later.")
        return {"pgn": pgn}

    # ── The whole repertoire ──────────────────────────────────────────────

    @router.get("/overview")
    def overview(
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Both colours, from what is already known. Asks nobody."""

        user_id = int(user["id"])
        return {
            "sides": {
                color: book_report.report(
                    connection, user_id, book_report.measure(connection, user_id, color)
                )
                for color in COLORS
            },
            "practice": book_report.practice_record(connection, user_id),
            "problem": opening_cache.problem(),
        }

    @router.post("/look-up")
    def look_up(
        request: LookUpRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Ask Lichess about the likeliest replies nobody has asked about yet."""

        measured = book_report.measure(connection, int(user["id"]), request.color)
        answered = book_report.look_up(measured, request.limit)
        return {
            **book_report.report(connection, int(user["id"]), measured),
            "answered": answered, "problem": opening_cache.problem(),
        }

    @router.put("/settings")
    def put_settings(
        request: SettingsRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        if request.goal not in GOALS:
            raise HTTPException(status_code=422, detail=f"the goal must be one of {GOALS}")
        save_settings(connection, int(user["id"]), goal=request.goal, rating=request.rating)
        return load_settings(connection, int(user["id"])).as_dict()

    @router.get("/tree")
    def tree(
        color: str = Query(default="white"),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return openings_build.load_tree(connection, int(user["id"]), color=_color(color))

    @router.get("/export")
    def export(
        color: str = Query(default="white"),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> Response:
        resolved = _color(color)
        tree = openings_build.load_tree(connection, int(user["id"]), color=resolved)
        return Response(
            openings_build.book_pgn(tree),
            media_type="application/x-chess-pgn",
            headers={"Content-Disposition": f'attachment; filename="repertoire-{resolved}.pgn"'},
        )

    @router.get("/graph")
    def graph(
        color: str = Query(default="white"),
        stats: bool = Query(default=True),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """The book as a drawable tree, each node coloured by how you do there."""

        resolved = _color(color)
        tree = openings_build.load_tree(connection, int(user["id"]), color=resolved)
        graph = openings_build.build_graph(tree["nodes"], tree["edges"])
        if stats:
            graph["stats"] = opening_tree_stats.stats_for_nodes(
                connection,
                int(user["id"]),
                color=resolved,
                position_keys=[n["key"] for n in graph["nodes"]],
            )
        graph["color"] = resolved
        graph["decisions"] = tree["decisions"]
        graph["moves"] = tree["moves"]
        return graph

    @router.get("/coverage")
    def coverage(
        fen: str = Query(default=START_FEN),
        color: str = Query(default="white"),
        network: bool = Query(default=False),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return openings_build.coverage_for(
            connection,
            _fen(fen),
            user_id=int(user["id"]),
            color=_color(color),
            allow_network=network,
        )

    # ── Changing it ───────────────────────────────────────────────────────

    @router.post("/edges")
    def add_edge(
        request: EdgeRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            return openings_build.add_edge(
                connection,
                int(user["id"]),
                color=_color(request.color),
                fen=_fen(request.fen),
                uci=request.uci,
                path_uci=request.path,
                note=request.note,
                signals=request.signals,
                opening_name=request.opening_name,
                opening_eco=request.opening_eco,
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/line")
    def save_line(
        request: LineRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Save every move of a line at once, all or none."""

        try:
            saved = openings_build.add_moves(
                connection, int(user["id"]), color=request.color,
                moves=openings_build.moves_of_line(_fen(request.base), request.moves),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        new = [s for s in saved if s["new"]]
        return {
            "added": len(new), "yours": sum(s["role"] == openings_build.MINE for s in new),
            "edge_ids": [s["edge_id"] for s in new],
        }

    @router.post("/note")
    def note(
        request: NoteRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, bool]:
        if not openings_build.set_note(
            connection, int(user["id"]), color=request.color, fen=_fen(request.fen),
            uci=request.uci, note=request.note,
        ):
            raise HTTPException(status_code=404, detail="that move is not in your repertoire")
        return {"saved": True}

    @router.post("/edges/delete")
    def delete_edge(
        request: EdgeDeleteRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Take a move out with what follows it. ``moves`` puts it all back."""

        gone = openings_build.remove_edge(
            connection, int(user["id"]), color=_color(request.color), fen=_fen(request.fen),
            uci=request.uci,
        )
        return {"removed": bool(gone), "moves": gone}

    @router.post("/clear")
    def clear(
        request: ColorRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return {"moves": openings_build.clear(connection, int(user["id"]), color=request.color)}

    @router.post("/restore")
    def restore(
        request: RestoreRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, int]:
        try:
            return {"restored": openings_build.restore(
                connection, int(user["id"]), color=request.color,
                moves=[m.model_dump() for m in request.moves],
            )}
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/undo")
    def undo(
        request: UndoRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, int]:
        """Take back an import or a fill: exactly the moves it added."""

        return {"removed": openings_build.remove_edges(connection, int(user["id"]), request.edge_ids)}

    @router.post("/fill")
    def fill(
        request: FillRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Answer the biggest gap. The page asks again until it has enough."""

        return book_fill.step(
            connection, int(user["id"]), request.color, analyze_fn=_engine(),
            fen=_fen(request.fen) if request.fen else None,
        )

    # ── Practice and real games ───────────────────────────────────────────

    @router.get("/session")
    def session(
        mode: book_practice.Mode = "mix",
        color: Color | None = None,
        opening: str | None = Query(default=None, max_length=160),
        fen: str | None = Query(default=None, max_length=120),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        return book_practice.session(
            connection, int(user["id"]), mode=mode, color=color, opening=opening,
            fen=_fen(fen) if fen else None,
        )

    @router.post("/answer")
    def answer(
        request: AnswerRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            result = book_practice.answer(
                connection, int(user["id"]), color=request.color, fen=_fen(request.fen),
                uci=request.uci, hinted=request.hinted, analyzer=_engine(),
            )
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if result is None:
            raise HTTPException(status_code=404, detail="that position is not in your repertoire")
        return result

    @router.get("/games")
    def games(
        color: Color = "white",
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        counted = book_games.count_as_practice(connection, int(user["id"]))
        return {**book_games.check(connection, int(user["id"]), color=color), "practised": counted}

    @router.get("/prep")
    def prep(
        limit: int = Query(default=opening_prep.MAX_SUGGESTIONS, ge=1, le=20),
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """Openings worth prepping, ranked by what Insights already measured."""

        return opening_prep.suggestions(connection, int(user["id"]), limit=limit)

    @router.post("/opponent")
    def opponent(
        request: OpponentRequest,
        user: sqlite3.Row = Depends(current_user),  # noqa: ARG001 - signed in is enough
    ) -> dict[str, Any]:
        """What another player usually opens with. Nothing is stored."""

        try:
            return opponent_prep.fetch_and_scout(
                request.source, request.name.strip(),
                fetch_json=getattr(app.state, "fetch_json", None),
                fetch_text=getattr(app.state, "fetch_text", None),
            )
        except IngestError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

    # ── Import ────────────────────────────────────────────────────────────

    @router.post("/import/preview")
    def preview(
        request: PreviewRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        """What a text or a Lichess study link holds. Saves nothing."""

        try:
            return opening_import.preview(
                connection, int(user["id"]), request.text, max_plies=request.max_plies
            )
        except ImportProblem as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    @router.post("/import")
    def import_text(
        request: ImportRequest,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, Any]:
        try:
            return opening_import.import_text(
                connection, int(user["id"]), request.pgn,
                color=_color(request.color) if request.color else None,
                colors=request.colors, max_plies=request.max_plies, keep_mine=request.keep_mine,
            ).as_dict()
        except ImportProblem as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc

    return router


__all__ = ["build_openings_router"]
