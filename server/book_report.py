"""A repertoire measured against what the player will really face.

Puts together the saved moves, how often each reply is played near the player's
rating, the player's own games and the practice schedule, and answers: how much
is covered, what is the biggest gap, what is due. ``core/book_coverage.py`` has
the arithmetic.

What opponents play comes from the Lichess cache. A position never asked about
falls back to the player's own games, and :func:`look_up` asks Lichess for the
likeliest unknown positions, a few per request, so a page can show progress.
"""

from __future__ import annotations

import sqlite3
from collections import Counter
from dataclasses import dataclass
from typing import Any

import chess

from core import book_coverage
from core.book_coverage import Coverage, Spot
from core.opening_book import OpeningBookConstants
from core.opening_signals import row_games
from core.openings import named_position
from core.repertoire import WHITE, position_key
from server import opening_cache, practice
from server.insights_pro import opening_family, user_points
from server.opening_settings import Settings, load_settings
from server.openings_build import MINE, START_FEN
from server.replay import mainline, position_keys

START_KEY = position_key(START_FEN)
#: How deep the player's own games are read for opening statistics.
OWN_PLIES = 40


# --------------------------------------------------------------------------- #
# What the player's own games say                                              #
# --------------------------------------------------------------------------- #


@dataclass
class OwnGames:
    """Moves played from each position in the player's games with one colour."""

    games: int
    moves: dict[str, Counter[str]]
    points: dict[tuple[str, str], float]

    def shares(self, key: str, at_least: int) -> dict[str, float] | None:
        played = self.moves.get(key)
        total = sum(played.values()) if played else 0
        return {u: n / total for u, n in played.items()} if played and total >= at_least else None

    def record(self, key: str, uci: str) -> dict[str, Any] | None:
        n = self.moves.get(key, Counter()).get(uci, 0)
        return {"games": n, "score": self.points.get((key, uci), 0.0) / n} if n else None


def own_games(connection: sqlite3.Connection, user_id: int, color: str) -> OwnGames:
    out = OwnGames(0, {}, {})
    for row in connection.execute(
        "SELECT g.pgn, g.result FROM best_reviews r JOIN games g ON g.game_id = r.game_id "
        "WHERE r.user_id = ? AND r.user_color = ?",
        (user_id, color),
    ):
        line, points = mainline(str(row["pgn"] or "")), user_points(row["result"], color)
        if line is None or not line.from_start or points is None:
            continue
        out.games += 1
        keys = position_keys(str(row["pgn"]), OWN_PLIES)
        seen = set()
        for key, uci in zip(keys, line.moves):
            if (key, uci) in seen:
                continue
            seen.add((key, uci))
            out.moves.setdefault(key, Counter())[uci] += 1
            out.points[key, uci] = out.points.get((key, uci), 0.0) + points
    return out


# --------------------------------------------------------------------------- #
# The repertoire as a graph                                                    #
# --------------------------------------------------------------------------- #


@dataclass
class Book:
    color: str
    spots: dict[str, Spot]
    edges: list[sqlite3.Row]
    #: The start, and any position a study chapter began from.
    roots: list[str]

    @property
    def decisions(self) -> int:
        return sum(1 for e in self.edges if e["role"] == MINE)


def load_book(connection: sqlite3.Connection, user_id: int, color: str) -> Book:
    fens = {
        row["fen_key"]: row["fen"] for row in connection.execute(
            "SELECT fen_key, fen FROM opening_nodes WHERE user_id = ? AND color = ?",
            (user_id, color),
        )
    }
    edges = connection.execute(
        """
        SELECT e.id, e.uci, e.san, e.role, e.note, e.child_key, n.fen_key, n.ply
        FROM opening_edges e JOIN opening_nodes n ON n.id = e.node_id
        WHERE e.user_id = ? AND n.color = ? ORDER BY n.ply, e.id
        """,
        (user_id, color),
    ).fetchall()
    moves: dict[str, list[tuple[str, str]]] = {}
    for edge in edges:
        moves.setdefault(edge["fen_key"], []).append((edge["uci"], edge["child_key"]))
        moves.setdefault(edge["child_key"], [])
    turn = "w" if color == WHITE else "b"
    spots = {
        key: Spot(key, fens.get(key, f"{key} 0 1"), key.split()[1] == turn, tuple(saved))
        for key, saved in moves.items()
    }
    led_to = {e["child_key"] for e in edges}
    roots = [key for key, spot in spots.items() if spot.moves and key not in led_to]
    if START_KEY in roots:
        roots.remove(START_KEY)
    return Book(color, spots, edges, [START_KEY, *roots])


class Shares:
    """How often each reply is played here, near the player's rating."""

    def __init__(
        self, connection: sqlite3.Connection, settings: Settings, own: OwnGames, own_min: int
    ) -> None:
        self.connection, self.settings, self.own, self.own_min = connection, settings, own, own_min
        self.answers: dict[str, tuple[dict[str, float] | None, str]] = {}

    def __call__(self, key: str) -> dict[str, float] | None:
        return self.of(key)[0]

    def of(self, key: str) -> tuple[dict[str, float] | None, str]:
        """The shares, and where they come from: ``lichess``, ``own`` or ``none``."""

        if key not in self.answers:
            peers, _ = opening_cache.lookup(
                self.connection, f"{key} 0 1", ratings=list(self.settings.band), allow_network=False
            )
            shares = shares_from(peers)
            if shares is not None:
                self.answers[key] = (shares, "lichess")
            else:
                shares = self.own.shares(key, self.own_min)
                self.answers[key] = (shares, "own" if shares else "none")
        return self.answers[key]

    def ask(self, key: str) -> bool:
        """Ask Lichess about one position. ``False`` when it did not answer."""

        peers, source = opening_cache.lookup(
            self.connection, f"{key} 0 1", ratings=list(self.settings.band)
        )
        if source not in ("network", "cache"):
            return False
        # No games at all is an answer too: nobody plays this.
        self.answers[key] = (shares_from(peers) or {}, "lichess")
        return True


def shares_from(peers: dict[str, Any] | None) -> dict[str, float] | None:
    rows = (peers or {}).get("moves") or []
    total = max(
        sum(row_games(r) for r in rows),
        sum(int((peers or {}).get(k) or 0) for k in ("white", "draws", "black")),
    )
    return {str(r["uci"]): row_games(r) / total for r in rows if row_games(r)} if total else None


# --------------------------------------------------------------------------- #
# The report                                                                   #
# --------------------------------------------------------------------------- #


@dataclass
class Measured:
    book: Book
    settings: Settings
    own: OwnGames
    shares: Shares
    coverage: Coverage


def measure(
    connection: sqlite3.Connection,
    user_id: int,
    color: str,
    constants: OpeningBookConstants | None = None,
) -> Measured:
    constants = constants or OpeningBookConstants.load()
    settings = load_settings(connection, user_id, constants)
    book = load_book(connection, user_id, color)
    own = own_games(connection, user_id, color)
    shares = Shares(connection, settings, own, constants.own_games_min)
    return Measured(book, settings, own, shares, _cover(book, settings, shares))


def _cover(book: Book, settings: Settings, shares: Shares) -> Coverage:
    return book_coverage.measure(
        book.spots, START_KEY, shares, goal=settings.goal, root_mine=book.color == WHITE
    )


def look_up(measured: Measured, limit: int) -> bool:
    """Ask Lichess about the likeliest unknown replies. ``False`` if it is silent."""

    for _ in range(limit):
        # What the player's own games answer is worth asking Lichess about too,
        # because a handful of games is a rough guide.
        wanted = measured.coverage.ask or [
            key for key, chance in sorted(measured.coverage.reach.items(), key=lambda kv: -kv[1])
            if chance >= 1 / measured.settings.goal
            and measured.shares.answers.get(key, (None, ""))[1] == "own"
        ]
        if not wanted:
            return True
        if not measured.shares.ask(wanted[0]):
            return False
        measured.coverage = _cover(measured.book, measured.settings, measured.shares)
    return True


def left_to_ask(measured: Measured) -> int:
    rough = sum(
        1 for key, chance in measured.coverage.reach.items()
        if chance >= 1 / measured.settings.goal
        and measured.shares.answers.get(key, (None, ""))[1] == "own"
    )
    return len(measured.coverage.ask) + rough


def report(connection: sqlite3.Connection, user_id: int, measured: Measured) -> dict[str, Any]:
    """What the Openings page shows for one colour."""

    book, coverage = measured.book, measured.coverage
    practice.sync_repertoire(connection, user_id)
    cards = load_cards(connection, user_id, book.color)
    labels = labels_of(book)
    gaps = [gap_payload(measured, gap, labels) for gap in coverage.gaps[:40]]

    openings: dict[str, dict[str, Any]] = {}

    def group(name: str) -> dict[str, Any]:
        return openings.setdefault(name, {
            "name": name, "moves": 0, "due": 0, "new": 0, "chance": 0.0, "gaps": 0,
            "missing": [], "biggest_gap": None, "key": None,
        })

    for key, spot in book.spots.items():
        entry = group(labels.get(key, OTHER))
        chance = coverage.reach.get(key, 0.0)
        if entry["key"] is None or chance > entry["chance"]:
            entry["chance"], entry["key"] = chance, key
        if spot.mine and spot.moves:
            entry["moves"] += 1
            state = cards.get(key)
            entry["due"] += bool(state and state["due"])
            entry["new"] += bool(state is None or state["new"])
    for index, gap in enumerate(coverage.gaps):
        shown = gaps[index] if index < len(gaps) else gap_payload(measured, gap, labels)
        entry = group(shown["opening"])
        entry["gaps"] += 1
        entry["missing"].append(gap.chance)
        entry["chance"] = max(entry["chance"], gap.chance)
        entry["biggest_gap"] = entry["biggest_gap"] or shown
    rows = []
    for entry in openings.values():
        # What comes before the opening has a name is only news when it has a gap.
        if not entry["gaps"] and (not entry["moves"] or entry["name"] == OTHER):
            continue
        path = book_coverage.path_to(book.spots, book.roots, entry["key"]) if entry["key"] else None
        missing = entry.pop("missing")
        rows.append({
            **entry,
            "path": path if path is not None else (entry["biggest_gap"] or {}).get("path", []),
            "complete": None if coverage.complete is None or not entry["chance"]
            else book_coverage.completion(
                missing, goal=measured.settings.goal, entry=entry["chance"]
            ),
        })
    rows.sort(key=lambda r: (-r["chance"], -r["moves"], r["name"]))

    due = sum(1 for c in cards.values() if c["due"])
    return {
        "color": book.color,
        "settings": measured.settings.as_dict(),
        "moves": book.decisions,
        "saved": len(book.edges),
        "complete": coverage.complete,
        "depth": round(coverage.depth, 1) if book.decisions else None,
        "gaps": gaps,
        "gap_count": len(coverage.gaps),
        "to_ask": left_to_ask(measured),
        "sources": sorted({s for _, s in measured.shares.answers.values()} - {"none"}),
        "openings": rows,
        "due": due,
        "new": sum(1 for c in cards.values() if c["new"]),
        "known": sum(1 for c in cards.values() if c["days"] >= 21),
        "loose": len(book.roots) - 1,
        "games": measured.own.games,
    }


OTHER = "First moves"


def labels_of(book: Book) -> dict[str, str]:
    """Each position's opening: the last named one on the way to it."""

    labels: dict[str, str] = {}
    for root in book.roots:
        todo = [(root, OTHER)]
        for key, name in todo:
            if key in labels:
                continue
            known = named_position(key)
            labels[key] = opening_family(known.name) if known else name
            if key in book.spots:
                todo.extend((child, labels[key]) for _, child in book.spots[key].moves)
    return labels


def gap_payload(
    measured: Measured, gap: book_coverage.Gap, labels: dict[str, str] | None = None
) -> dict[str, Any]:
    """A gap as somewhere to go: the moves that lead there, and how often."""

    book = measured.book
    labels = labels if labels is not None else labels_of(book)
    path = book_coverage.path_to(book.spots, book.roots, gap.key) or []
    spot = book.spots.get(gap.key)
    board = chess.Board(spot.fen if spot else f"{gap.key} 0 1")
    name = labels.get(gap.key, OTHER)
    faced = None
    if gap.uci:
        faced = measured.own.record(gap.key, gap.uci)
        board.push_uci(gap.uci)
        known = named_position(board.epd())
        name = opening_family(known.name) if known else name
    return {
        "fen": board.fen(), "path": [*path, *([gap.uci] if gap.uci else [])],
        "chance": gap.chance, "opening": name, "faced": faced["games"] if faced else 0,
        "score": faced["score"] if faced else None,
    }


def chance_of(path: list[str], color: str, shares: Shares) -> float | None:
    """How often a line comes up when the player makes these moves themselves.

    ``None`` when nobody knows how often one of the replies is played.
    """

    board, chance = chess.Board(), 1.0
    for uci in path:
        try:
            move = chess.Move.from_uci(uci)
        except ValueError:
            return None
        if move not in board.legal_moves:
            return None  # the line began from a set-up position
        if (board.turn == chess.WHITE) != (color == WHITE):
            known = shares(board.epd())
            if known is None:
                return None
            chance *= known.get(uci, 0.0)
        board.push(move)
    return chance


def practice_record(connection: sqlite3.Connection, user_id: int) -> dict[str, Any]:
    """How practice of the repertoire has gone over the last 30 days."""

    row = connection.execute(
        """
        SELECT COUNT(*) AS n, COALESCE(SUM(p.remembered), 0) AS hits,
               COUNT(DISTINCT substr(p.answered_at, 1, 10)) AS days
        FROM practice_reviews p JOIN practice_cards c ON c.id = p.card_id
        WHERE p.user_id = ? AND c.kind = ? AND p.answered_at >= datetime('now', '-30 days')
        """,
        (user_id, practice.REPERTOIRE),
    ).fetchone()
    return {"answered": int(row["n"]), "right": int(row["hits"]), "days": int(row["days"])}


def load_cards(connection: sqlite3.Connection, user_id: int, color: str) -> dict[str, dict[str, Any]]:
    """Practice state of each position in the repertoire."""

    now = practice.now_text()
    return {
        str(row["ref"]).split(":", 1)[1]: {
            "id": int(row["id"]), "new": row["last_at"] is None,
            "due": row["last_at"] is not None and row["due_at"] <= now,
            "due_at": row["due_at"], "days": float(row["stability"] or 0.0),
            "missed": int(row["lapses"]), "last_correct": row["last_correct"],
        }
        for row in connection.execute(
            "SELECT id, ref, last_at, due_at, stability, lapses, last_correct FROM practice_cards "
            "WHERE user_id = ? AND kind = ? AND from_book = 1 AND retired = 0 AND ref LIKE ?",
            (user_id, practice.REPERTOIRE, f"{color}:%"),
        )
    }


__all__ = [
    "Book", "Measured", "OwnGames", "Shares", "chance_of", "gap_payload", "labels_of", "left_to_ask", "load_book",
    "load_cards", "look_up", "measure", "own_games", "practice_record", "report", "shares_from",
]
