"""One practice queue for everything a player got wrong or chose to learn.

Failed puzzles, mistakes from real games, repertoire moves and positions flagged
in a review are all the same thing here: a card with a position, the move or
line to find, and a date it is due (``core/schedule.py``). The modes keep their
own screens; they add cards and report answers here instead of each forgetting
in its own way.

Times are stored as UTC ISO strings so they sort as text.
"""

from __future__ import annotations

import html
import json
import logging
import re
import sqlite3
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

import chess

from core.grading import GOOD_MAX
from core.courses import moves_known
from core.schedule import RELEARN_AFTER, Memory, next_due, review
from server import ideas, threats
from server.evalcheck import check_eval_drop
from server.when import zone

logger = logging.getLogger("server.practice")

PUZZLE, MISTAKE, REPERTOIRE, REVIEW = "puzzle", "mistake", "repertoire", "review"
KINDS = (PUZZLE, MISTAKE, REPERTOIRE, REVIEW)
#: Where an answer was given: asked in a drill, missed in the feed or in a review,
#: or played in one of the player's own games.
Source = Literal["practice", "feed", "review", "game"]

#: A move this close to the best one, in win-probability points, is an answer.
#: The same line the review draws under "good".
NEAR_BEST_WIN_LOSS = GOOD_MAX
CHECK_DEPTH = 16

#: Minutes of practice a day behind one new card a day. Every new card comes back:
#: simulated with ``core/schedule.py``, one new card a day has grown to 6 answers a
#: day after two months (first tries right 50% or 70%), and at 45 s an answer
#: (PLACEHOLDER) that is 4.5 minutes. More new cards only make a pile.
MINUTES_A_NEW_CARD = 5
DEFAULT_MINUTES = 15

AnalysisFn = Callable[..., Any]


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _iso(moment: datetime) -> str:
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def now_text() -> str:
    """The time as the cards store it, for comparing with ``due_at``."""

    return _iso(_now())


def _parse(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


# --------------------------------------------------------------------------- #
# Cards                                                                        #
# --------------------------------------------------------------------------- #


def add_card(
    connection: sqlite3.Connection,
    user_id: int,
    *,
    kind: str,
    ref: str,
    fen: str,
    line: Sequence[str],
    accepted: Sequence[str] = (),
    title: str = "",
    note: str = "",
) -> int:
    """Create the card, or refresh what it says and keep its schedule.

    ``line`` alternates the player's moves with the replies, starting with the
    player. ``accepted`` lists other first moves that also count. A card the
    player removed stays removed until :func:`restore`. Does not commit.
    """

    if kind not in KINDS:
        raise ValueError(f"unknown card kind: {kind!r}")
    board = chess.Board(fen)
    if not line:
        raise ValueError("a card needs a move to find")
    for uci in line:
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            raise ValueError(f"{uci} is not legal in the card's line")
        board.push(move)
    # A line that stops on the opponent's reply has nothing left to ask.
    asked = list(line[: len(line) - (len(line) + 1) % 2])
    row = connection.execute(
        """
        INSERT INTO practice_cards (user_id, kind, ref, fen, line, accepted, title, note, due_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT (user_id, kind, ref) DO UPDATE SET
            fen = excluded.fen, line = excluded.line, accepted = excluded.accepted,
            title = excluded.title, note = excluded.note, retired = 0
        RETURNING id
        """,
        (
            int(user_id), kind, str(ref), fen, " ".join(asked), " ".join(accepted),
            title, note, _iso(_now()),
        ),
    ).fetchone()
    return int(row[0])


def get_card(
    connection: sqlite3.Connection, user_id: int, card_id: int
) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM practice_cards WHERE id = ? AND user_id = ?",
        (int(card_id), int(user_id)),
    ).fetchone()


def record(
    connection: sqlite3.Connection,
    user_id: int,
    card_id: int,
    *,
    remembered: bool,
    move: str | None = None,
    now: datetime | None = None,
    source: Source = "practice",
) -> str:
    """Log one answer and move the card. Returns when it is due. Commits.

    ``source`` says where the answer was given: only ``practice`` means that the
    player was asked to remember it.
    """

    now = now or _now()
    card = get_card(connection, user_id, card_id)
    if card is None:
        raise ValueError(f"no such card: {card_id}")
    memory = (
        None if card["stability"] is None
        else Memory(float(card["stability"]), float(card["difficulty"]))
    )
    elapsed = (
        0.0 if card["last_at"] is None
        else max(0.0, (now - _parse(card["last_at"])).total_seconds() / 86400.0)
    )
    after = review(memory, remembered=remembered, elapsed_days=elapsed)
    due = _iso(next_due(after, remembered=remembered, now=now))
    with connection:
        connection.execute(
            """
            UPDATE practice_cards SET
                stability = ?, difficulty = ?, reps = reps + 1, lapses = lapses + ?,
                last_at = ?, last_correct = ?, due_at = ?, step = 0
            WHERE id = ?
            """,
            (
                after.stability, after.difficulty, int(not remembered),
                _iso(now), int(remembered), due, int(card_id),
            ),
        )
        connection.execute(
            "INSERT INTO practice_reviews "
            "(card_id, user_id, remembered, move, elapsed_days, answered_at, source) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (int(card_id), int(user_id), int(remembered), move, elapsed, _iso(now), source),
        )
    return due


def skip(connection: sqlite3.Connection, user_id: int, card_id: int) -> None:
    """Move on without an answer: the card returns later in the sitting."""

    with connection:
        connection.execute(
            "UPDATE practice_cards SET due_at = ?, step = 0, skipped = 1 "
            "WHERE id = ? AND user_id = ?",
            (_iso(_now() + RELEARN_AFTER), int(card_id), int(user_id)),
        )


def retire(connection: sqlite3.Connection, user_id: int, card_id: int) -> bool:
    """Take a card out of Practice. A repertoire move stays in the Openings drill."""

    with connection:
        done = connection.execute(
            "UPDATE practice_cards SET muted = 1 WHERE id = ? AND user_id = ?",
            (int(card_id), int(user_id)),
        ).rowcount
    return bool(done)


def restore(connection: sqlite3.Connection, user_id: int, card_id: int) -> None:
    """Undo :func:`retire`: asked for by the player, or by a new miss. Does not commit."""

    connection.execute(
        "UPDATE practice_cards SET muted = 0 WHERE id = ? AND user_id = ?",
        (int(card_id), int(user_id)),
    )


# --------------------------------------------------------------------------- #
# The queue                                                                    #
# --------------------------------------------------------------------------- #


def minutes_a_day(user: sqlite3.Row | None) -> int:
    """How long the player wants to practise a day."""

    try:
        minutes = json.loads(user["settings"] or "{}").get("minutes") if user is not None else None
    except (TypeError, AttributeError, json.JSONDecodeError):
        minutes = None
    return minutes if isinstance(minutes, int) and minutes > 0 else DEFAULT_MINUTES


def new_left(connection: sqlite3.Connection, user_id: int) -> int:
    """How many cards never seen may still be shown today, in the player's own day.

    A puzzle missed in the feed does not use one up: it was met there, not here.
    """

    user = connection.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
    local = _now().astimezone(zone(user["timezone"] if user is not None else None))
    since = _iso(local.replace(hour=0, minute=0, second=0, microsecond=0))
    begun = connection.execute(
        "SELECT COUNT(DISTINCT r.card_id) FROM practice_reviews r WHERE r.user_id = ? "
        "AND r.source = 'practice' AND r.answered_at >= ? AND NOT EXISTS ("
        " SELECT 1 FROM practice_reviews e WHERE e.card_id = r.card_id AND e.id < r.id)",
        (int(user_id), since),
    ).fetchone()[0]
    return max(0, max(1, minutes_a_day(user) // MINUTES_A_NEW_CARD) - int(begun))


def _kind_clause(kinds: Sequence[str]) -> tuple[str, list[str]]:
    chosen = [k for k in kinds if k in KINDS] or list(KINDS)
    return f"kind IN ({','.join('?' for _ in chosen)})", chosen


#: Cards that Practice asks. The Openings drill reads ``retired`` alone.
_IN_QUEUE = "retired = 0 AND muted = 0"

#: In ``step``: the threat is being asked, and the card's own line comes after it.
ASKING = -1

#: Cards of one set of the player's mistakes (``threats.SETS``).
_IN_SET = (
    "AND kind = 'mistake' AND ref IN (SELECT CAST(id AS TEXT) FROM mistake_puzzles "
    "WHERE user_id = practice_cards.user_id AND COALESCE(tactic, 'other') = ?)"
)


def next_card(
    connection: sqlite3.Connection,
    user_id: int,
    kinds: Sequence[str] = KINDS,
    *,
    early: bool = False,
    tactics: str | None = None,
) -> sqlite3.Row | None:
    """The card to show now: overdue ones first, then ones never seen, as many as
    the day allows (``new_left``).

    With nothing due, a card missed or skipped a moment ago is still worth
    showing rather than ending the sitting. ``early`` goes further and offers
    cards that are not due for days, and new ones past the day's limit.
    """

    clause, chosen = _kind_clause(kinds)
    base = f"SELECT * FROM practice_cards WHERE user_id = ? AND {_IN_QUEUE} AND {clause} "
    params: list[Any] = [int(user_id), *chosen]
    if tactics is not None:
        base += _IN_SET + " "
        params.append(tactics)
    now = _iso(_now())
    for where, order, extra in (
        ("AND last_at IS NOT NULL AND due_at <= ?", "due_at, id", [now]),
        *([("AND last_at IS NULL AND due_at <= ?", "id DESC", [now])]
          if early or new_left(connection, user_id) else []),
        ("AND last_at IS NOT NULL AND due_at <= ?", "due_at, id", [_iso(_now() + RELEARN_AFTER)]),
        *([("", "due_at, id", [])] if early else []),
    ):
        row = connection.execute(
            f"{base} {where} ORDER BY {order} LIMIT 1", [*params, *extra]
        ).fetchone()
        if row is not None:
            return row
    return None


def summary(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """Counts for the queue: due again, never seen, and when the next one is.

    ``waiting`` is what there is to do today: of the new ones, only those that
    today still has room for.
    """

    now = _iso(_now())
    by_kind = {kind: {"due": 0, "new": 0, "total": 0} for kind in KINDS}
    for row in connection.execute(
        """
        SELECT kind, COUNT(*) AS total,
               SUM(last_at IS NOT NULL AND due_at <= ?) AS due,
               SUM(last_at IS NULL) AS new
        FROM practice_cards WHERE user_id = ? AND retired = 0 AND muted = 0 GROUP BY kind
        """,
        (now, int(user_id)),
    ):
        by_kind[row["kind"]] = {
            "due": int(row["due"]), "new": int(row["new"]), "total": int(row["total"])
        }
    sets = {name: {"due": 0, "new": 0, "total": 0} for name in threats.SETS}
    for row in connection.execute(
        """
        SELECT COALESCE(m.tactic, 'other') AS name, COUNT(*) AS total,
               SUM(c.last_at IS NOT NULL AND c.due_at <= ?) AS due,
               SUM(c.last_at IS NULL) AS new
        FROM practice_cards c JOIN mistake_puzzles m ON c.ref = CAST(m.id AS TEXT)
        WHERE c.user_id = ? AND c.kind = 'mistake' AND c.retired = 0 AND c.muted = 0 GROUP BY name
        """,
        (now, int(user_id)),
    ):
        sets[row["name"]] = {k: int(row[k]) for k in ("due", "new", "total")}
    upcoming = connection.execute(
        "SELECT MIN(due_at) FROM practice_cards "
        f"WHERE user_id = ? AND {_IN_QUEUE} AND due_at > ?",
        (int(user_id), now),
    ).fetchone()[0]
    since = _iso(_now() - timedelta(days=30))
    recent = connection.execute(
        "SELECT COUNT(*) AS n, COALESCE(SUM(remembered), 0) AS hits FROM practice_reviews "
        "WHERE user_id = ? AND answered_at >= ?",
        (int(user_id), since),
    ).fetchone()
    due, new = (sum(k[part] for k in by_kind.values()) for part in ("due", "new"))
    left = new_left(connection, user_id)
    return {
        "due": due, "new": new, "new_left": left, "waiting": due + min(new, left),
        "total": sum(k["total"] for k in by_kind.values()),
        "by_kind": by_kind,
        "mistake_sets": sets,
        "next_due_at": upcoming,
        "answered_30d": int(recent["n"]),
        "remembered_30d": int(recent["hits"]),
    }


# --------------------------------------------------------------------------- #
# Answers                                                                      #
# --------------------------------------------------------------------------- #


def near_best(
    fen: str, move_uci: str, analyzer: AnalysisFn | None, *, depth: int = CHECK_DEPTH
) -> bool | None:
    """Is this move nearly as good as the best? ``None`` when nobody could check."""

    if analyzer is None:
        return None
    try:
        check = check_eval_drop(fen, move_uci, depth=depth, analyzer=analyzer)
    except (RuntimeError, OSError):
        logger.warning("could not check a practice answer", exc_info=True)
        return None
    return check.mate_delivered or move_uci == check.best_move_uci or check.win_loss <= NEAR_BEST_WIN_LOSS


def answer(
    connection: sqlite3.Connection,
    user_id: int,
    card: sqlite3.Row,
    move_uci: str,
    analyzer: AnalysisFn | None,
) -> dict[str, Any]:
    """Play one move of a card. Raises ``ValueError`` for an illegal move."""

    step = int(card["step"])
    if step == ASKING:
        asked = threats.question(connection, int(card["ref"]), None)
        if asked is not None:
            return _answer_threat(connection, user_id, card, asked, move_uci, analyzer)
        step = 0
    line = str(card["line"]).split()
    game = _game_of(connection, card)
    played = play_line(
        str(card["fen"]), line, step, move_uci, analyzer,
        accepted=str(card["accepted"] or "").split(), barred=game.get("game_move_uci"),
        # A repertoire card asks what *you* chose, so another good move is not it. And
        # where every right move is known, an engine has nothing to add.
        exact=card["kind"] == REPERTOIRE or moves_known(str(card["fen"])) is not None,
    )
    if played["status"] == "continue":
        with connection:
            connection.execute(
                "UPDATE practice_cards SET step = ? WHERE id = ?", (played["step"], card["id"])
            )
        return {"card_id": int(card["id"]), **played}
    due = record(
        connection, user_id, int(card["id"]), remembered=played["status"] == "solved", move=move_uci
    )
    return {
        **played, "card_id": int(card["id"]), "note": card["note"], "due_at": due, **game,
        # The game went wrong at the first move, whichever move ended the card.
        "first_san": _line_san(str(card["fen"]), line[:1])[0] if step else None,
    }


def play_line(
    fen: str,
    line: Sequence[str],
    step: int,
    move_uci: str,
    analyzer: AnalysisFn | None,
    *,
    accepted: Sequence[str] = (),
    barred: str | None = None,
    exact: bool = False,
) -> dict[str, Any]:
    """Judge the player's move at ``step`` of a line. Stores nothing.

    ``continue`` comes with the reply; ``solved`` and ``failed`` end the line. A
    move as good as the listed one solves it, unless ``exact``. ``accepted`` and
    ``barred`` are about the first move. ``ValueError`` for an illegal move.
    """

    board = chess.Board(fen)
    for uci in line[:step]:
        board.push_uci(uci)
    move = chess.Move.from_uci(move_uci)
    if move not in board.legal_moves:
        raise ValueError(f"Illegal move for position: {move_uci}")
    expected, asked = line[step], board.fen()
    best_san, played_san = board.san(chess.Move.from_uci(expected)), board.san(move)
    board.push(move)
    if move_uci == expected and step + 2 < len(line):
        reply = chess.Move.from_uci(line[step + 1])
        reply_san = board.san(reply)
        board.push(reply)
        return {
            "status": "continue", "step": step + 2,
            "reply_uci": reply.uci(), "reply_san": reply_san, "fen": board.fen(),
        }
    listed = move_uci == expected or (step == 0 and move_uci in accepted)
    alternative = not listed and not exact and not (step == 0 and move_uci == barred) and (
        board.is_checkmate() or bool(near_best(asked, move_uci, analyzer))
    )
    return {
        "status": "solved" if listed or alternative else "failed",
        "alternative": alternative, "played_san": played_san,
        "best_uci": expected, "best_san": best_san, "position": asked,
        "line_uci": list(line[step:]), "line_san": _line_san(asked, line[step:]),
    }


def _answer_threat(
    connection: sqlite3.Connection,
    user_id: int,
    card: sqlite3.Row,
    asked: dict[str, Any],
    move_uci: str,
    analyzer: AnalysisFn | None,
) -> dict[str, Any]:
    """The opponent's move, before the player's own. Missing it misses the card."""

    board = chess.Board(asked["fen"])
    move = chess.Move.from_uci(move_uci)
    if move not in board.legal_moves:
        raise ValueError(f"Illegal move for position: {move_uci}")
    best = asked["line"][0]
    played_san = board.san(move)
    found = move_uci == best
    if not found:
        after = board.copy(stack=False)
        after.push(move)
        found = after.is_checkmate() or bool(near_best(asked["fen"], move_uci, analyzer))
    shown = {
        "card_id": int(card["id"]), "threat": True, "form": asked["form"], "says": asked["says"],
        "played_san": played_san, "best_uci": best,
        "best_san": board.san(chess.Move.from_uci(best)), "alternative": move_uci != best,
    }
    if found:
        with connection:
            connection.execute("UPDATE practice_cards SET step = 0 WHERE id = ?", (card["id"],))
        return {**shown, "status": "continue", "step": 0, "fen": card["fen"]}
    due = record(connection, user_id, int(card["id"]), remembered=False, move=move_uci)
    return {
        **shown, "status": "failed", "alternative": False, "position": asked["fen"],
        "line_uci": asked["line"], "line_san": _line_san(asked["fen"], asked["line"]),
        "note": card["note"], "due_at": due,
        "game_url": _game_of(connection, card).get("game_url"),
    }


def _game_of(connection: sqlite3.Connection, card: sqlite3.Row) -> dict[str, Any]:
    """For a mistake: what was played in the game, which is never an answer."""

    if card["kind"] != MISTAKE:
        return {}
    row = connection.execute(
        "SELECT user_actual_move, game_url FROM mistake_puzzles WHERE id = ?", (card["ref"],)
    ).fetchone()
    if row is None:
        return {}
    move = chess.Move.from_uci(row["user_actual_move"])
    board = chess.Board(card["fen"])
    return {
        "game_move_uci": move.uci(),
        "game_move_san": board.san(move) if move in board.legal_moves else move.uci(),
        "game_url": row["game_url"],
    }


def _board_html(board: chess.Board) -> str:
    """The position as a plain table, so a flashcard needs no pictures or add-ons."""

    rows = []
    ranks = range(7, -1, -1) if board.turn == chess.WHITE else range(8)
    files = range(8) if board.turn == chess.WHITE else range(7, -1, -1)
    for rank in ranks:
        cells = "".join(
            f'<td style="width:36px;height:36px;padding:0;color:#111;background:'
            f'{"#eeeed2" if (rank + file) % 2 else "#8fae6b"}">'
            f'{piece.unicode_symbol() if (piece := board.piece_at(chess.square(file, rank))) else ""}</td>'
            for file in files
        )
        rows.append(f"<tr>{cells}</tr>")
    return (
        '<table style="border-collapse:collapse;margin:auto;font-size:30px;line-height:1;'
        f'text-align:center">{"".join(rows)}</table>'
    )


def anki_text(connection: sqlite3.Connection, user_id: int) -> str:
    """The queue in Anki's text format: a stable id, the position, the answer."""

    out = ["#separator:tab", "#html:true", "#guid column:1", "#deck:ChessMax"]
    for card in connection.execute(
        f"SELECT * FROM practice_cards WHERE user_id = ? AND {_IN_QUEUE} ORDER BY id", (user_id,)
    ):
        board = chess.Board(card["fen"])
        side = "White" if board.turn == chess.WHITE else "Black"
        front = f"{_board_html(board)}<p>{side} to move. {html.escape(card['title'] or '')}</p>"
        line = [chess.Move.from_uci(uci) for uci in str(card["line"]).split()]
        back = f"<b>{html.escape(board.variation_san(line))}</b>"
        if card["note"]:
            back += f"<p>{html.escape(card['note'])}</p>"
        fields = (f"chessmax-{card['kind']}-{card['ref']}", front, back)
        out.append("\t".join(re.sub(r"\s+", " ", field) for field in fields))
    return "\n".join(out) + "\n"


def _line_san(fen: str, line: Sequence[str]) -> list[str]:
    board = chess.Board(fen)
    out = []
    for uci in line:
        move = chess.Move.from_uci(uci)
        out.append(board.san(move))
        board.push(move)
    return out


def begin(
    connection: sqlite3.Connection, card: sqlite3.Row, analyzer: AnalysisFn | None
) -> dict[str, Any]:
    """Start a card from its first question, and say what the player sees."""

    asked = (
        threats.question(connection, int(card["ref"]), analyzer) if card["kind"] == MISTAKE else None
    )
    with connection:
        connection.execute(
            "UPDATE practice_cards SET step = ? WHERE id = ?",
            (0 if asked is None else ASKING, card["id"]),
        )
    return {**card_payload(card), "ask": threats.ask_payload(asked)}


def card_payload(card: sqlite3.Row) -> dict[str, Any]:
    """What the player sees before answering. Never the solution."""

    return {
        "card_id": int(card["id"]),
        "kind": card["kind"],
        "ref": card["ref"],
        "fen": card["fen"],
        "side_to_move": str(card["fen"]).split()[1],
        "title": card["title"],
        "moves_to_find": (len(str(card["line"]).split()) + 1) // 2,
        "seen": int(card["reps"]),
        "missed": int(card["lapses"]),
        "due_at": card["due_at"],
    }


# --------------------------------------------------------------------------- #
# Where cards come from                                                        #
# --------------------------------------------------------------------------- #


def card_for_mistake(connection: sqlite3.Connection, row: sqlite3.Row) -> int:
    """Asks for the whole line when the best move was a tactic, else for one move."""

    line = str(row["solution_moves"] or "").split()
    if line[:1] != [row["best_move"]]:
        line = [row["best_move"]]
    opponent = row["opponent"] or "an opponent"
    return add_card(
        connection, int(row["user_id"]), kind=MISTAKE, ref=str(row["id"]),
        fen=row["fen"], line=ideas.lesson_line(row["fen"], line),
        title=f"From your game against {opponent}", note=row["caption"] or "",
    )


def sync_mistakes(connection: sqlite3.Connection, user_id: int) -> None:
    """Give every unsolved mistake a card. Cheap when there is nothing new."""

    rows = connection.execute(
        """
        SELECT m.* FROM mistake_puzzles m
        LEFT JOIN practice_cards c
          ON c.user_id = m.user_id AND c.kind = 'mistake' AND c.ref = CAST(m.id AS TEXT)
        WHERE m.user_id = ? AND m.solved = 0 AND c.id IS NULL ORDER BY m.id
        """,
        (int(user_id),),
    ).fetchall()
    with connection:
        for row in rows:
            try:
                card_for_mistake(connection, row)
            except ValueError:
                logger.warning("mistake %s has an unplayable solution", row["id"])
    threats.sort_stored(connection, user_id)
    ideas.name_stored(connection, user_id)


def sync_repertoire(connection: sqlite3.Connection, user_id: int) -> None:
    """Every move chosen in the Build tab becomes a card; removed ones retire."""

    rows = connection.execute(
        """
        SELECT n.color, n.fen_key, n.fen, n.opening_name,
               GROUP_CONCAT(e.uci, ' ') AS moves, GROUP_CONCAT(e.note, ' ') AS notes
        FROM opening_nodes n
        JOIN (SELECT * FROM opening_edges ORDER BY id) e ON e.node_id = n.id
        WHERE n.user_id = ? AND e.role = 'mine'
        GROUP BY n.id ORDER BY n.ply DESC
        """,
        (int(user_id),),
    ).fetchall()
    known = {
        row["ref"]: row
        for row in connection.execute(
            "SELECT id, ref, accepted, retired, from_book, title, note FROM practice_cards "
            "WHERE user_id = ? AND kind = 'repertoire'",
            (int(user_id),),
        )
    }
    wanted: set[str] = set()
    with connection:
        for row in rows:
            ref = f"{row['color']}:{row['fen_key']}"
            wanted.add(ref)
            moves = str(row["moves"]).split()
            state = known.get(ref)
            title = row["opening_name"] or f"Your {row['color']} repertoire"
            note = row["notes"] or "You chose this move in your repertoire."
            if (state and state["from_book"] and not state["retired"]
                    and state["accepted"] == " ".join(moves)
                    and state["title"] == title and state["note"] == note):
                continue
            card_id = add_card(
                connection, user_id, kind=REPERTOIRE, ref=ref, fen=row["fen"],
                line=moves[:1], accepted=moves,
                title=title, note=note,
            )
            connection.execute(
                "UPDATE practice_cards SET from_book = 1 WHERE id = ?", (card_id,)
            )
        gone = [
            state["id"] for ref, state in known.items()
            if state["from_book"] and not state["retired"] and ref not in wanted
        ]
        # Choosing the move again later is a fresh start, so forget a removal too.
        connection.executemany(
            "UPDATE practice_cards SET retired = 1, muted = 0 WHERE id = ?", [(i,) for i in gone]
        )


def add_failed_puzzle(
    connection: sqlite3.Connection, user_id: int, position: sqlite3.Row, best_uci: str | None
) -> None:
    """A puzzle missed in the feed comes back in the queue, removed before or not."""

    line = str(position["solution_moves"] or "").split() or ([best_uci] if best_uci else [])
    if line:
        add_missed(connection, user_id, str(position["id"]), position["fen"], line, "A puzzle you missed")


def add_missed(
    connection: sqlite3.Connection, user_id: int, ref: str, fen: str, line: Sequence[str], title: str,
    *, accepted: Sequence[str] = (),
) -> None:
    """Queue a puzzle as missed just now. Commits."""

    try:
        card_id = add_card(connection, user_id, kind=PUZZLE, ref=ref, fen=fen, line=line, accepted=accepted, title=title)
    except ValueError:
        logger.warning("puzzle %s has an unplayable solution", ref)
        return
    restore(connection, user_id, card_id)
    record(connection, user_id, card_id, remembered=False, source="feed")


__all__ = [
    "KINDS", "MISTAKE", "NEAR_BEST_WIN_LOSS", "PUZZLE", "REPERTOIRE", "REVIEW",
    "add_card", "add_failed_puzzle", "add_missed", "answer", "begin", "card_for_mistake", "card_payload",
    "get_card", "minutes_a_day", "near_best", "new_left", "next_card", "now_text", "play_line", "record", "restore", "retire", "skip",
    "summary", "sync_mistakes", "sync_repertoire",
]
