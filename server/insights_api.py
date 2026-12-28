"""API routes for Insights runs (POST/GET /api/insights*)."""

from __future__ import annotations

import contextlib
import logging
import sqlite3
import threading
import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, FastAPI, HTTPException
from pydantic import BaseModel, Field

from pipeline import chesscom
from server import db, study_progress
from server.deps import current_user, get_connection
from server.insights_metrics import current_metrics
from server.insights_run import ALL_TIME_CLASSES, run_insights
from server.insights_trend import history
from server.reviews_api import review_engine_count
from server.study_plan import build_study_plan

logger = logging.getLogger("server.insights")

VALID_TIME_CLASSES = frozenset({*chesscom.VALID_TIME_CLASSES, ALL_TIME_CLASSES})
VALID_SOURCES = frozenset({"chesscom", "lichess"})


class InsightsStartRequest(BaseModel):
    chesscom_handle: str | None = Field(default=None, max_length=64)
    handle: str | None = Field(default=None, max_length=64)
    source: Literal["chesscom", "lichess"] = "chesscom"
    window_days: Literal[7, 30, 90, 365] = 30
    time_class: str = Field(default="blitz", max_length=16)
    rated_only: bool = False

    def resolved_handle(self) -> str:
        raw = (self.handle or self.chesscom_handle or "").strip()
        if not raw:
            raise ValueError("handle is required")
        return raw


def _default_run(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    username: str,
    window_days: int,
    time_class: str,
    on_event: Any,
    is_cancelled: Any,
    fetch_json: chesscom.FetchJson | None,
    fetch_text: Any = None,
    run_id: str | None = None,
    source: str = "chesscom",
    rated_only: bool = False,
) -> dict[str, Any]:
    from chess_vol.engine import Engine
    from core.human import best_available_policy

    # Shallow reviews only need the vol Engine. Mistakes puzzles are created from
    # practice flags after metrics (no per-game Stockfish/Maia mining here).
    with contextlib.ExitStack() as stack:
        pool = [stack.enter_context(Engine()) for _ in range(review_engine_count())]
        return run_insights(
            connection,
            user_id=user_id,
            username=username,
            window_days=window_days,
            time_class=time_class,
            engine=pool[0],
            engines=pool,
            analysis_fn=None,
            maia_topk_fn=None,
            volatility_fn=None,
            fetch_json=fetch_json,
            fetch_text=fetch_text,
            on_event=on_event,
            is_cancelled=is_cancelled,
            run_id=run_id,
            source=source,
            rated_only=rated_only,
            policy_fn=best_available_policy(),
        )


def build_insights_router(app: FastAPI) -> APIRouter:
    router = APIRouter(prefix="/api")
    running_users: set[int] = set()
    lock = threading.Lock()

    def _start(body: InsightsStartRequest, user: sqlite3.Row) -> dict[str, object]:
        try:
            handle = body.resolved_handle()
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        source = (body.source or "chesscom").strip().lower()
        if source not in VALID_SOURCES:
            raise HTTPException(
                status_code=422,
                detail=f"source must be one of {sorted(VALID_SOURCES)}",
            )
        time_class = body.time_class.strip().lower()
        if time_class not in VALID_TIME_CLASSES:
            raise HTTPException(
                status_code=422,
                detail=f"time_class must be one of {sorted(VALID_TIME_CLASSES)}",
            )
        user_id = int(user["id"])
        with lock:
            if user_id in running_users:
                raise HTTPException(
                    status_code=409,
                    detail="An insights run is already in progress.",
                )
            running_users.add(user_id)

        run_id = str(uuid.uuid4())
        bootstrap = db.connect(app.state.db_path)
        try:
            bootstrap.execute(
                """
                INSERT INTO insight_runs (
                    run_id, user_id, chesscom_handle, source, window_days, time_class,
                    rated_only, status, progress
                ) VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0)
                """,
                (
                    run_id, user_id, handle, source, int(body.window_days), time_class,
                    int(body.rated_only),
                ),
            )
            bootstrap.commit()
        finally:
            bootstrap.close()

        run_fn = getattr(app.state, "insights_run_fn", None)
        fetch_json = getattr(app.state, "fetch_json", None)
        fetch_text = getattr(app.state, "fetch_text", None)

        def worker() -> None:
            connection = db.connect(app.state.db_path)
            try:
                kwargs = dict(
                    user_id=user_id,
                    username=handle,
                    window_days=int(body.window_days),
                    time_class=time_class,
                    on_event=lambda _e, _p: None,
                    is_cancelled=lambda: False,
                    fetch_json=fetch_json,
                    fetch_text=fetch_text,
                    run_id=run_id,
                    source=source,
                    rated_only=body.rated_only,
                )
                if run_fn is not None:
                    run_fn(connection, **kwargs)
                else:
                    _default_run(connection, **kwargs)
            except Exception as exc:  # noqa: BLE001
                logger.exception("insights run failed")
                connection.execute(
                    "UPDATE insight_runs SET status = 'error', detail = ? WHERE run_id = ?",
                    (repr(exc), run_id),
                )
                connection.commit()
            finally:
                connection.close()
                with lock:
                    running_users.discard(user_id)

        threading.Thread(target=worker, daemon=True).start()
        return {"run_id": run_id}

    @router.post("/insights")
    def start_insights(
        body: InsightsStartRequest,
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        return _start(body, user)

    @router.get("/insights/history")
    def insights_history(
        handle: str | None = None,
        window_days: int | None = None,
        time_class: str | None = None,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        """The headline numbers of every report, oldest first."""

        return {"reports": history(
            connection, int(user["id"]), handle=handle, window_days=window_days,
            time_class=time_class,
        )}

    @router.get("/insights/{run_id}")
    def get_insights_run(
        run_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        row = connection.execute(
            "SELECT * FROM insight_runs WHERE run_id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Insights run not found")
        metrics = current_metrics(connection, row)
        source = row["source"] if "source" in row.keys() else "chesscom"
        keys = row.keys()
        return {
            "run_id": row["run_id"],
            "status": row["status"],
            "progress": row["progress"],
            # Phase narration for the generation animation — see
            # insights_run._set_stage. Absent on runs that predate the columns.
            "stage": row["stage"] if "stage" in keys else None,
            "stage_detail": row["stage_detail"] if "stage_detail" in keys else None,
            "games_total": (row["games_total"] or 0) if "games_total" in keys else 0,
            "games_analyzed": row["games_analyzed"],
            "games_capped": bool(row["games_capped"]),
            "chesscom_handle": row["chesscom_handle"],
            "handle": row["chesscom_handle"],
            "source": source or "chesscom",
            "window_days": row["window_days"],
            "time_class": row["time_class"],
            "rated_only": bool(row["rated_only"]),
            "metrics": metrics,
            "detail": row["detail"],
            "created_at": row["created_at"],
        }

    @router.get("/insights")
    def list_insights(
        handle: str | None = None,
        window_days: int | None = None,
        time_class: str | None = None,
        limit: int = 10,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        clauses = ["user_id = ?"]
        params: list[Any] = [user["id"]]
        if handle:
            clauses.append("chesscom_handle = ?")
            params.append(handle.strip())
        if window_days is not None:
            clauses.append("window_days = ?")
            params.append(int(window_days))
        if time_class:
            clauses.append("time_class = ?")
            params.append(time_class.strip().lower())
        params.append(max(1, min(50, int(limit))))
        # A report is a few hundred kilobytes; a list of ten needs none of them.
        rows = connection.execute(
            "SELECT run_id, chesscom_handle, chesscom_handle AS handle, source, window_days, "
            "time_class, rated_only, status, progress, stage, stage_detail, games_total, games_analyzed, "
            "games_capped, detail, created_at, updated_at, metrics IS NOT NULL AS has_report, "
            "json_extract(metrics, '$.narrative.verdict.headline') AS headline "
            f"FROM insight_runs WHERE {' AND '.join(clauses)} ORDER BY created_at DESC LIMIT ?",
            params,
        ).fetchall()
        return {"runs": [
            {
                **dict(row), "games_capped": bool(row["games_capped"]),
                "rated_only": bool(row["rated_only"]),
                "has_report": bool(row["has_report"]),
            }
            for row in rows
        ]}

    @router.post("/insights/{run_id}/refresh")
    def refresh_insights(
        run_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        row = connection.execute(
            "SELECT * FROM insight_runs WHERE run_id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Insights run not found")
        source = row["source"] if "source" in row.keys() else "chesscom"
        return _start(
            InsightsStartRequest(
                chesscom_handle=row["chesscom_handle"],
                source=source or "chesscom",  # type: ignore[arg-type]
                window_days=int(row["window_days"]),  # type: ignore[arg-type]
                time_class=row["time_class"],
                rated_only=bool(row["rated_only"]),
            ),
            user,
        )

    @router.get("/insights/{run_id}/flags")
    def list_insight_flags(
        run_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        row = connection.execute(
            "SELECT run_id FROM insight_runs WHERE run_id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Insights run not found")
        flags = connection.execute(
            "SELECT * FROM insight_flags WHERE run_id = ? ORDER BY delta_w DESC",
            (run_id,),
        ).fetchall()
        return {"run_id": run_id, "flags": [dict(f) for f in flags]}

    @router.get("/insights/{run_id}/study-plan")
    def get_study_plan(
        run_id: str,
        hours_per_week: float = 5.0,
        weeks: int = 4,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        """Rebuild the plan for a different budget.

        Pure arithmetic over the metrics already stored on the run — no engine,
        no re-analysis — so the hours/weeks controls can be live. The run's own
        ``metrics.study_plan`` holds the default-budget copy for the launcher.
        """

        row = connection.execute(
            "SELECT * FROM insight_runs WHERE run_id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Insights run not found")
        metrics = current_metrics(connection, row)
        if metrics is None:
            raise HTTPException(
                status_code=409,
                detail="This run has no metrics yet — wait for it to finish.",
            )
        plan = build_study_plan(
            metrics, hours_per_week=hours_per_week, weeks=weeks,
            focus=study_progress.focus_of(connection, int(user["id"])),
        )
        return {"run_id": run_id, "study_plan": plan}

    @router.post("/insights/{run_id}/recompute")
    def recompute_insights(
        run_id: str,
        connection: sqlite3.Connection = Depends(get_connection),
        user: sqlite3.Row = Depends(current_user),
    ) -> dict[str, object]:
        from server.insights_metrics import recompute_run_metrics

        row = connection.execute(
            "SELECT run_id FROM insight_runs WHERE run_id = ? AND user_id = ?",
            (run_id, user["id"]),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="Insights run not found")
        metrics = recompute_run_metrics(connection, run_id)
        return {"run_id": run_id, "status": "complete", "metrics": metrics}

    return router

