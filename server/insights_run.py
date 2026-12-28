"""Insights run orchestration: ingest → shallow reviews → metrics → practice flags."""

from __future__ import annotations

import json
import logging
import sqlite3
import uuid
from collections import Counter
from typing import Any, Callable

from pipeline import chesscom, ingest, lichess
from server.game_sync import Reviewed, review_games
from server.insights_metrics import (
    compute_tier1_metrics, persist_practice_flags, recompute_run_metrics,
)
from server.insights_trend import compute_run_trend, record
from server.mistakes_run import _start_run, _update_run
from server.reviews import analyze_and_store, create_pending_review, find_review, mark_review_error

logger = logging.getLogger("server.insights")

EventFn = Callable[[str, dict[str, Any]], None]
MAX_RUNS_KEPT = 10
FULL_TIER_QUEUE_CAP = 5
ALL_TIME_CLASSES = "all"


def _queue_full_tier_for_flags(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    practice: dict[str, Any],
    engine: Any,
    policy_fn: Callable[..., Any] | None = None,
) -> int:
    """Run full-tier analysis for up to N flagged games that lack findability."""

    attach_fn = None
    if policy_fn is not None:
        from chess_vol.findability_review import attach_findability

        def attach_fn(plies: Any, user_rating: int | None = None) -> None:  # noqa: ANN401
            attach_findability(plies, policy_fn, user_rating=user_rating)

    queued = 0
    seen: set[str] = set()
    for item in practice.get("items") or []:
        if not item.get("needs_full"):
            continue
        game_id = item.get("game_id")
        if not game_id or game_id in seen:
            continue
        seen.add(str(game_id))
        existing = find_review(
            connection, user_id=user_id, game_id=str(game_id), depth_tier="full"
        )
        if existing is not None and existing["status"] == "complete":
            continue
        row = connection.execute(
            "SELECT pgn FROM games WHERE game_id = ?", (game_id,)
        ).fetchone()
        if row is None or not row["pgn"]:
            continue
        color = item.get("user_color") or "white"
        review_id = create_pending_review(
            connection,
            user_id=user_id,
            game_id=str(game_id),
            user_color=color,
            depth_tier="full",
            force_new=existing is not None and existing["status"] == "error",
        )
        try:
            analyze_and_store(
                connection,
                review_id=review_id,
                pgn=row["pgn"],
                user_color=color,
                depth_tier="full",
                engine=engine,
                attach_findability_fn=attach_fn,
                policy_fn=policy_fn,
            )
            queued += 1
        except Exception:  # noqa: BLE001 — best-effort upgrade
            logger.exception("full review of %s failed", game_id)
            mark_review_error(connection, review_id, "full review failed")
            continue
        if queued >= FULL_TIER_QUEUE_CAP:
            break
    return queued


def _trim_old_runs(connection: sqlite3.Connection, user_id: int) -> None:
    rows = connection.execute(
        "SELECT run_id FROM insight_runs WHERE user_id = ? ORDER BY created_at DESC",
        (user_id,),
    ).fetchall()
    # Focus edits and target comparisons still need the original report.
    # Keep at most one extra run until the plan is stopped or replaced.
    active = connection.execute(
        "SELECT run_id FROM study_plans WHERE user_id = ? AND status = 'active'",
        (user_id,),
    ).fetchone()
    for row in rows[MAX_RUNS_KEPT:]:
        rid = row["run_id"]
        if active is not None and rid == active["run_id"]:
            continue
        connection.execute("DELETE FROM insight_run_games WHERE run_id = ?", (rid,))
        connection.execute("DELETE FROM insight_runs WHERE run_id = ?", (rid,))
    connection.commit()


def _set_stage(
    connection: sqlite3.Connection,
    run_id: str,
    stage: str,
    detail: str = "",
    *,
    games_total: int | None = None,
) -> None:
    """Record which phase of the run is live.

    The generation animation narrates real work rather than a spinner, so the
    phase has to survive the poll round-trip. ``progress`` alone cannot say
    whether the run is fetching games, walking them through Stockfish, or
    computing metrics after the last game landed — all three sit at a progress
    number the client cannot interpret.
    """

    if games_total is None:
        connection.execute(
            "UPDATE insight_runs SET stage = ?, stage_detail = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE run_id = ?",
            (stage, detail, run_id),
        )
    else:
        connection.execute(
            "UPDATE insight_runs SET stage = ?, stage_detail = ?, games_total = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE run_id = ?",
            (stage, detail, int(games_total), run_id),
        )
    connection.commit()


def run_insights(
    connection: sqlite3.Connection,
    *,
    user_id: int,
    username: str,
    window_days: int,
    time_class: str,
    engine: Any,
    engines: list[Any] | None = None,
    analysis_fn: Callable[..., Any] | None = None,
    maia_topk_fn: Callable[[str], list[str] | None] | None = None,
    volatility_fn: Callable[[str], float | None] | None = None,
    fetch_json: chesscom.FetchJson | None = None,
    fetch_text: lichess.FetchText | None = None,
    on_event: EventFn | None = None,
    is_cancelled: Callable[[], bool] | None = None,
    max_games: int = chesscom.MAX_GAMES,
    run_id: str | None = None,
    source: str = "chesscom",
    policy_fn: Callable[..., Any] | None = None,
    rated_only: bool = False,
) -> dict[str, Any]:
    """Execute one immutable Insights run (shallow tier + Mistakes bridge).

    ``engines`` is a pool to walk each game on; it includes ``engine``.
    """

    emit = on_event or (lambda _e, _p: None)
    cancelled = is_cancelled or (lambda: False)
    since = chesscom.default_since(window_days)
    run_id = run_id or str(uuid.uuid4())
    source = (source or "chesscom").strip().lower()
    if source not in ("chesscom", "lichess"):
        raise ValueError(f"unsupported insights source: {source!r}")

    existing = connection.execute(
        "SELECT run_id FROM insight_runs WHERE run_id = ?", (run_id,)
    ).fetchone()
    if existing is None:
        connection.execute(
            """
            INSERT INTO insight_runs (
                run_id, user_id, chesscom_handle, source, window_days, time_class,
                rated_only, status, progress, games_analyzed, games_capped
            ) VALUES (?, ?, ?, ?, ?, ?, ?, 'running', 0, 0, 0)
            """,
            (run_id, user_id, username, source, window_days, time_class, int(rated_only)),
        )
    else:
        connection.execute(
            """
            UPDATE insight_runs SET status = 'running', progress = 0,
                chesscom_handle = ?, source = ?, window_days = ?, time_class = ?, rated_only = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE run_id = ?
            """,
            (username, source, window_days, time_class, int(rated_only), run_id),
        )
    connection.commit()
    emit("start", {"run_id": run_id, "username": username, "source": source})
    _set_stage(
        connection,
        run_id,
        "fetching",
        f"Pulling {username}'s games from "
        f"{'Lichess' if source == 'lichess' else 'Chess.com'}",
    )

    games_capped = False
    mistake_run_id: int | None = None

    try:
        skipped: Counter[str] = Counter()
        games, games_capped = ingest.collect(
            source,
            username,
            since,
            time_class=None if time_class == ALL_TIME_CLASSES else time_class,
            max_games=max_games,
            fetch_json=fetch_json,
            fetch_text=fetch_text,
            rated_only=rated_only,
            skipped=skipped,
        )
        connection.execute(
            "UPDATE insight_runs SET games_capped = ? WHERE run_id = ?",
            (1 if games_capped else 0, run_id),
        )
        connection.commit()

        total = max(1, len(games))
        _set_stage(
            connection,
            run_id,
            "analyzing",
            f"{len(games)} games to walk through the engine",
            games_total=len(games),
        )
        # Practice puzzles come from persist_practice_flags after metrics — not a
        # second full Stockfish/Maia pass per game (that made 30-day runs unusable).
        mistake_run_id = _start_run(connection, user_id, username, since, source)

        def after_game(
            idx: int, game_id: str, meta: dict[str, Any], so_far: Reviewed
        ) -> None:
            if game_id:
                connection.execute(
                    "INSERT OR IGNORE INTO insight_run_games (run_id, game_id) VALUES (?, ?)",
                    (run_id, game_id),
                )
            user_color = meta.get("user_color") or "white"
            opponent = meta.get("opponent") or "opponent"
            connection.execute(
                "UPDATE insight_runs SET progress = ?, games_analyzed = ?, stage = 'analyzing', "
                "stage_detail = ?, updated_at = CURRENT_TIMESTAMP WHERE run_id = ?",
                (
                    (idx + 1) / total,
                    len(so_far.review_ids),
                    f"{user_color.capitalize()} vs {opponent}",
                    run_id,
                ),
            )
            connection.commit()
            emit("progress", {
                "run_id": run_id,
                "progress": (idx + 1) / total,
                "games_analyzed": len(so_far.review_ids),
                "newly_analyzed": len(so_far.new_ids),
                "cached": len(so_far.review_ids) - len(so_far.new_ids),
                "failed": len(so_far.failed),
                "games_capped": games_capped,
            })

        result = review_games(
            connection, user_id=user_id, source=source, games=games, engine=engine,
            engines=engines, on_game=after_game, is_cancelled=cancelled,
        )
        review_ids = result.review_ids
        analyzed = len(result.new_ids)
        skipped_cached = len(review_ids) - analyzed

        if mistake_run_id is not None:
            _update_run(
                connection,
                mistake_run_id,
                status="interrupted" if cancelled() else "done",
                games_scanned=len(games),
                games_eligible=len(games),
            )

        _set_stage(
            connection, run_id, "measuring", "Measuring every move you played"
        )
        metrics = compute_tier1_metrics(connection, review_ids=review_ids)
        metrics["games_failed"] = len(result.failed)
        metrics["games_skipped"] = dict(skipped)
        _set_stage(connection, run_id, "practice", "Selecting positions worth drilling")
        flags_written = persist_practice_flags(
            connection,
            run_id=run_id,
            user_id=user_id,
            practice=metrics.get("practice_flags") or {},
            mistake_run_id=mistake_run_id,
        )
        metrics["practice_flags"] = {
            **(metrics.get("practice_flags") or {}),
            "persisted": flags_written,
            "full_tier_queued": 0,
        }
        _set_stage(connection, run_id, "story", "Writing your report")
        trend = compute_run_trend(
            connection,
            user_id=user_id,
            run_id=run_id,
            handle=username,
            window_days=window_days,
            time_class=time_class,
            source=source,
            rated_only=rated_only,
            current_metrics=metrics,
        )
        if trend is not None:
            metrics["trend"] = trend
        # Persist complete *before* any full-tier upgrades — those can take many
        # minutes and used to leave the UI stuck at 100% / status=running.
        status = "interrupted" if cancelled() else "complete"
        connection.execute(
            """
            UPDATE insight_runs SET
                status = ?, progress = 1, games_analyzed = ?, games_capped = ?,
                metrics = ?, stage = 'complete', stage_detail = ?,
                updated_at = CURRENT_TIMESTAMP
            WHERE run_id = ?
            """,
            (
                status,
                analyzed + skipped_cached,
                1 if games_capped else 0,
                json.dumps(metrics),
                f"{analyzed + skipped_cached} games analyzed",
                run_id,
            ),
        )
        if status == "complete":
            record(connection, run_id, metrics)
        connection.commit()
        _trim_old_runs(connection, user_id)

        payload = {
            "run_id": run_id,
            "status": status,
            "games_analyzed": analyzed + skipped_cached,
            "newly_analyzed": analyzed,
            "cached": skipped_cached,
            "games_capped": games_capped,
            "metrics": metrics,
        }
        if status == "complete":
            emit("done", payload)

        if status == "complete" and not cancelled():
            try:
                full_queued = _queue_full_tier_for_flags(
                    connection,
                    user_id=user_id,
                    practice=metrics.get("practice_flags") or {},
                    engine=engine,
                    policy_fn=policy_fn,
                )
                if full_queued:
                    metrics["practice_flags"] = {
                        **(metrics.get("practice_flags") or {}),
                        "full_tier_queued": full_queued,
                    }
                    # The deeper reviews say how hard the missed moves were.
                    payload["metrics"] = (
                        recompute_run_metrics(connection, run_id, keep=metrics) or metrics
                    )
            except Exception:  # noqa: BLE001 — never fail a finished run for upgrades
                logger.exception("full reviews after run %s failed", run_id)

        return payload

    except Exception as exc:  # noqa: BLE001
        connection.execute(
            "UPDATE insight_runs SET status = 'error', stage = 'error', detail = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE run_id = ?",
            (repr(exc), run_id),
        )
        connection.commit()
        raise
