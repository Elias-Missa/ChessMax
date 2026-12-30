"""Two minutes on a game just played: the moves that mattered, and why.

An engine can say what a move cost. Only the player knows why it was played, so
that is what is asked, once the better move is on the board. Not seeing a move,
seeing it and judging it wrong, hurrying, and having no plan are four different
problems with four different exercises.

The answers are the player's own words about themselves. They are shown back as
"you said", never as something that was measured.
"""

from __future__ import annotations

import json
import sqlite3
from collections import Counter
from collections.abc import Callable
from typing import Any

import chess

from core.evaluation import win_prob_cp
from core.grading import GOOD_MAX, MISTAKE_MIN
from server import findings, ideas, practice, rules, threats
from server.insights_metrics import load_run_rows
from server.reviews import move_notes

AnalysisFn = Callable[..., Any]

MAX_MOMENTS = 3
#: Older games are out of memory, and the question is about memory.
WAIT_DAYS = 7
#: The tally covers what was said lately, not everything ever said.
TALLY_DAYS = 60
#: Winning chances outside this range before or after a mistake: it changed little.
DECIDED = 0.10
#: Half-moves of a line that are played, unless the review's sentence rests on more.
SHOWN = 4

REASONS = {
    "unseen": "I didn’t see it",
    "misjudged": "I saw it, but judged it wrong",
    "rushed": "I moved too fast",
    "no_plan": "I had no plan",
    "unsure": "I’m not sure",
}

#: What to do next, by reason: a habit for the next game, and an exercise. No two
#: reasons share an exercise, or giving a reason would change nothing.
ADVICE = {
    # Better with the player's own mistakes of the kind missed: see ``_unseen``.
    "unseen": (
        "Before you play a move, look at every check, capture and threat, yours and theirs.",
        "/puzzles", "Puzzles",
    ),
    "misjudged": (
        "When a line looks good or bad, go one move further before you decide.",
        "/training/forced", "Forced Lines",
    ),
    "rushed": (
        "Once you have chosen a move, take one more look at the whole board before you play it.",
        "/training/safe", "Is this safe?",
    ),
    "no_plan": (
        "When nothing is happening, find your worst-placed piece and give it a better square.",
        "/training/plans", "Middlegame plans",
    ),
}

#: A mistake by the player that changed what the game was worth.
_MATTERED = (
    "m.is_user_move = 1 AND m.is_book = 0 AND m.detail IS NOT NULL "
    f"AND m.delta_w >= {MISTAKE_MIN} AND m.win_prob > {DECIDED} "
    f"AND m.win_prob - m.delta_w / 100.0 < {1 - DECIDED}"
)


def _outcome(row: sqlite3.Row) -> str | None:
    if row["result"] == "1/2-1/2":
        return "drew"
    if row["result"] not in ("1-0", "0-1"):
        return None
    return "won" if (row["result"] == "1-0") == (row["user_color"] == "white") else "lost"


def _game(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "game_id": row["game_id"], "user_color": row["user_color"], "outcome": _outcome(row),
        "opponent": row["black_name" if row["user_color"] == "white" else "white_name"],
        "played_at": row["played_at"],
    }


def waiting(connection: sqlite3.Connection, user_id: int, limit: int = 3) -> list[dict[str, Any]]:
    """Recent games with something to look back on, newest first."""

    return _with_moments(
        connection, user_id, limit, "AND g.played_at >= strftime('%Y-%m-%dT%H:%M:%SZ', 'now', ?)",
        f"-{WAIT_DAYS} days",
    )


def last_lost(connection: sqlite3.Connection, user_id: int) -> dict[str, Any] | None:
    """The last game the player lost, however long ago: where a new player begins."""

    return next(iter(_with_moments(
        connection, user_id, 1, "AND g.result = CASE r.user_color WHEN 'white' THEN '0-1' ELSE '1-0' END",
    )), None)


def _with_moments(
    connection: sqlite3.Connection, user_id: int, limit: int, which: str, *params: Any
) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT r.game_id, r.user_color, g.result, g.white_name, g.black_name, g.played_at, "
        f" (SELECT COUNT(*) FROM review_moves m WHERE m.review_id = r.review_id AND {_MATTERED}) AS n "
        "FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "LEFT JOIN debriefs d ON d.user_id = r.user_id AND d.game_id = r.game_id "
        f"WHERE r.user_id = ? AND d.finished_at IS NULL AND n > 0 {which} "
        "ORDER BY g.played_at DESC LIMIT ?",
        (user_id, *params, limit),
    ).fetchall()
    return [{**_game(r), "moments": min(MAX_MOMENTS, int(r["n"]))} for r in rows]


def _open(connection: sqlite3.Connection, user_id: int, review: sqlite3.Row) -> None:
    """Choose the moments once, so a deeper review later does not change them."""

    game_id = review["game_id"]
    if connection.execute(
        "SELECT 1 FROM debriefs WHERE user_id = ? AND game_id = ?", (user_id, game_id)
    ).fetchone():
        return
    worst = connection.execute(
        f"SELECT m.ply, m.delta_w FROM review_moves m WHERE m.review_id = ? AND {_MATTERED} "
        "ORDER BY m.delta_w DESC, m.ply LIMIT ?", (review["review_id"], MAX_MOMENTS),
    ).fetchall()
    with connection:
        connection.execute(
            "INSERT OR IGNORE INTO debriefs (user_id, game_id, finished_at) "
            "VALUES (?, ?, CASE WHEN ? THEN CURRENT_TIMESTAMP END)", (user_id, game_id, not worst),
        )
        connection.executemany(
            "INSERT OR IGNORE INTO debrief_moments (user_id, game_id, ply, loss) VALUES (?, ?, ?, ?)",
            [(user_id, game_id, r["ply"], r["delta_w"]) for r in worst],
        )


def _review(connection: sqlite3.Connection, user_id: int, game_id: str) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT r.review_id, r.game_id, r.user_color, g.result, g.white_name, g.black_name, g.played_at "
        "FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.user_id = ? AND r.game_id = ?", (user_id, game_id),
    ).fetchone()


class _Moves:
    """One reviewed game, read once: the moves, and what the review says of them."""

    def __init__(self, connection: sqlite3.Connection, review: sqlite3.Row) -> None:
        _, by_review = load_run_rows(connection, [str(review["review_id"])])
        rows = by_review.get(str(review["review_id"]), [])
        moves = findings.read_moves(rows, str(review["user_color"]))
        self.game = findings.Game(fact={}, moves=moves, low_clock=0.0)
        self.at = {m.ply: i for i, m in enumerate(moves)}
        self.rows, self.moves = rows, moves
        self._notes: list[dict[str, Any] | None] | None = None

    def note(self, index: int) -> dict[str, Any]:
        if self._notes is None:
            self._notes = move_notes(self.rows)
        return self._notes[index] or {}

    def lines(self, index: int) -> tuple[list[str], list[str]]:
        """The better move, and the best answer to the one played, each with what
        follows. The answer counts even when the opponent missed it in the game."""

        detail = json.loads(self.rows[index]["detail"])
        again = detail.get("again")
        if again:
            return (
                threats.line_uci(detail["fen_before"], {"pv_san": again["best"]}),
                threats.answer_uci(detail, again["reply"]),
            )
        reply: list[str] = []
        if index + 1 < len(self.rows) and self.moves[index + 1].ply == self.moves[index].ply + 1:
            reply = next(iter(self.good(index + 1).values()), [])
            whole = [self.moves[index].uci, *reply]
            if len(threats.line_san(str(self.moves[index].fen), whole)) < len(whole):
                reply = []
        return next(iter(self.good(index).values())), reply

    def good(self, index: int) -> dict[str, list[str]]:
        """First moves as good as the best one, from the stored lines, with each line."""

        lines = (json.loads(self.rows[index]["detail"] or "{}") or {}).get("top_lines") or []
        fen = self.moves[index].fen
        out = {}
        best = None
        for line in lines:
            chance = win_prob_cp(int(line.get("eval_cp") or 0))
            best = chance if best is None else best
            if best - chance <= GOOD_MAX / 100:
                ucis = threats.line_uci(fen, line)
                if ucis:
                    out[ucis[0]] = ucis
        return out


def _moment(row: sqlite3.Row, moves: _Moves) -> dict[str, Any] | None:
    index = moves.at.get(int(row["ply"]))
    if index is None:
        return None
    move = moves.moves[index]
    if not move.fen or not moves.good(index):
        return None
    usual = moves.game.usual_seconds[True]
    out = {
        "id": int(row["id"]), "ply": move.ply, "number": move.number, "fen": move.fen,
        "played_uci": move.uci, "played_san": move.san, "loss": round(float(row["loss"])),
        "before_uci": moves.moves[index - 1].uci if index else None,
        "seconds": None if move.spent is None else round(move.spent),
        "usual_seconds": None if usual is None or move.spent is None else round(usual),
        "found": None if row["found"] is None else bool(row["found"]), "reason": row["reason"],
    }
    if row["shown"]:
        out["answer"] = _answer(moves, index)
    return out


def _answer(moves: _Moves, index: int) -> dict[str, Any]:
    """What the review says about a move, and both lines as far as that needs them."""

    move, note = moves.moves[index], moves.note(index)
    best, reply = moves.lines(index)
    proof = note.get("shows") or {}
    needed = len(proof.get("line") or [])
    of_best = bool(needed) and proof["fen"] == chess.Board(move.fen).fen()
    return {
        "punish_uci": [move.uci, *reply[: max(SHOWN - 1, 0 if of_best else needed)]] if reply else [],
        "best_uci": best[0], "best_san": move.best_san,
        "line_uci": best[: max(SHOWN, needed if of_best else 0)],
        "says": note.get("coach") or "",
    }


def opened(connection: sqlite3.Connection, user_id: int, game_id: str) -> dict[str, Any] | None:
    """The debrief of one game. ``None`` when it has no finished review."""

    review = _review(connection, user_id, game_id)
    if review is None:
        return None
    _open(connection, user_id, review)
    rows = connection.execute(
        "SELECT * FROM debrief_moments WHERE user_id = ? AND game_id = ? ORDER BY ply",
        (user_id, game_id),
    ).fetchall()
    moves = _Moves(connection, review) if rows else None
    moments = [m for m in (_moment(r, moves) for r in rows) if m] if moves else []
    return {
        "game": _game(review), "moments": moments,
        "ending": ending(connection, user_id, game_id) if all(m["reason"] for m in moments) else None,
    }


def get(connection: sqlite3.Connection, user_id: int, moment_id: int) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM debrief_moments WHERE id = ? AND user_id = ?", (int(moment_id), user_id)
    ).fetchone()


def try_move(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, move: str | None,
    analyzer: AnalysisFn | None,
) -> dict[str, Any]:
    """One attempt at the better move; ``None`` asks to be shown.

    Only a first try counts as found. ``ValueError`` when the move is not legal.
    """

    review = _review(connection, user_id, row["game_id"])
    moves = _Moves(connection, review) if review is not None else None
    index = moves.at.get(int(row["ply"])) if moves is not None else None
    if moves is None or index is None:
        raise LookupError("The review of this game has changed.")
    played = moves.moves[index]
    right = False
    if move is not None:
        chess.Board(played.fen).parse_uci(move)
        right = move in moves.good(index) or (
            move != played.uci and bool(practice.near_best(str(played.fen), move, analyzer))
        )
    shown = right or move is None
    with connection:
        connection.execute(
            "UPDATE debrief_moments SET found = COALESCE(found, ?), shown = MAX(shown, ?) WHERE id = ?",
            (int(right), int(shown), row["id"]),
        )
        if shown:
            _keep(connection, user_id, row, played, moves.lines(index)[0])
    return {"right": right, "answer": _answer(moves, index) if shown else None}


def _keep(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, played: findings.Move, best: list[str]
) -> None:
    """Put the position in the practice queue, unless the game's sync already did."""

    if connection.execute(
        "SELECT 1 FROM mistake_puzzles WHERE user_id = ? AND fen = ?", (user_id, played.fen)
    ).fetchone():
        return
    practice.add_card(
        connection, user_id, kind=practice.REVIEW, ref=f"debrief:{row['game_id']}:{row['ply']}",
        fen=str(played.fen), line=ideas.lesson_line(str(played.fen), best), title="From a game you looked back on",
        note=f"You played {played.san}.",
    )


def give_reason(
    connection: sqlite3.Connection, user_id: int, row: sqlite3.Row, reason: str
) -> dict[str, Any]:
    with connection:
        connection.execute(
            "UPDATE debrief_moments SET reason = ?, answered_at = CURRENT_TIMESTAMP WHERE id = ?",
            (reason, row["id"]),
        )
        connection.execute(
            "UPDATE debriefs SET finished_at = CURRENT_TIMESTAMP "
            "WHERE user_id = ? AND game_id = ? AND finished_at IS NULL AND NOT EXISTS ("
            " SELECT 1 FROM debrief_moments m WHERE m.user_id = debriefs.user_id "
            " AND m.game_id = debriefs.game_id AND m.reason IS NULL)",
            (user_id, row["game_id"]),
        )
    done = connection.execute(
        "SELECT finished_at FROM debriefs WHERE user_id = ? AND game_id = ?", (user_id, row["game_id"])
    ).fetchone()[0]
    return {"ending": ending(connection, user_id, row["game_id"]) if done else None}


def ending(connection: sqlite3.Connection, user_id: int, game_id: str) -> dict[str, Any]:
    """One thing to take into the next game, and what has been said so far."""

    said = Counter(
        r["reason"] for r in connection.execute(
            "SELECT reason FROM debrief_moments WHERE user_id = ? AND game_id = ? "
            "AND reason IS NOT NULL ORDER BY loss DESC", (user_id, game_id),
        ) if r["reason"] in ADVICE
    )
    # The reason given most often here; the costliest moment settles a tie.
    top = said.most_common(1)[0][0] if said else None
    advice = None
    if top:
        habit, route, drill = _unseen(connection, user_id, game_id) if top == "unseen" else ADVICE[top]
        advice = {"reason": top, "habit": habit, "route": route, "drill": drill}
    return {
        "advice": advice, "rule": rules.in_game(connection, user_id, game_id), "tally": tally(connection, user_id),
        "next": next(iter(waiting(connection, user_id, 1)), None),
    }


#: Not seeing one's own chance and not seeing the opponent's are trained apart.
_UNSEEN = {
    threats.ALLOWED: (
        "Before you play a move, look at every check, capture and threat the other side would have after it.",
        "/training/mistakes?tactics=allowed", "What are they threatening?",
    ),
    threats.MISSED: (
        "Before you settle on a move, look at every check, capture and threat you have yourself.",
        "/training/mistakes?tactics=missed", "Tactics you missed",
    ),
}


def _unseen(connection: sqlite3.Connection, user_id: int, game_id: str) -> tuple[str, str, str]:
    """The exercise for what was not seen in this game: the costliest moment decides.

    The player's own positions of that kind, once there are any to practise.
    """

    review = _review(connection, user_id, game_id)
    moves = _Moves(connection, review) if review is not None else None
    sets = practice.summary(connection, user_id)["mistake_sets"]
    for row in connection.execute(
        "SELECT ply FROM debrief_moments WHERE user_id = ? AND game_id = ? AND reason = 'unseen' "
        "ORDER BY loss DESC", (user_id, game_id),
    ):
        index = moves.at.get(int(row["ply"])) if moves is not None else None
        kind = moves.moves[index].tactic if moves is not None and index is not None else None
        if kind in _UNSEEN and sets[kind]["total"]:
            return _UNSEEN[kind]
    return ADVICE["unseen"]


def tally(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """How often each reason was given lately."""

    said = Counter(dict(connection.execute(
        "SELECT reason, COUNT(*) FROM debrief_moments WHERE user_id = ? AND reason IS NOT NULL "
        "AND answered_at >= datetime('now', ?) GROUP BY reason", (user_id, f"-{TALLY_DAYS} days"),
    ).fetchall()))
    return {
        "total": sum(said.values()),
        "reasons": [
            {"reason": k, "label": REASONS[k], "n": n} for k, n in said.most_common() if k in REASONS
        ],
    }


__all__ = [
    "ADVICE", "REASONS", "ending", "get", "give_reason", "opened", "tally", "try_move", "waiting",
]
