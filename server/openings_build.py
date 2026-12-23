"""The authored opening repertoire: a tree the player builds, move by move.

ChessMax already mines a repertoire out of the games you played
(:mod:`core.repertoire`) — that one is *descriptive*, and its whole value is
telling you what you actually do. This one is *prescriptive*: you walk a board,
look at the evidence, and decide what you will play. They answer different
questions and both feed the same drill.

Three things are load-bearing here:

* **Identity is the position, so transpositions merge for free.** A node is
  keyed by ``position_key`` (board, side, castling, en-passant — no clocks), so
  1.d4 Nf6 2.c4 e6 3.Nf3 and 1.Nf3 Nf6 2.c4 e6 3.d4 land on the same row and a
  move chosen down one order is already chosen down the other. ``path_uci``
  records *one* way of reaching the node so the UI can show how; it is display
  context and never identity. The spec calls for exactly this (§5, §6.4).

  It is ``position_key`` and not the plain ``fen_key`` because the browser and
  the server disagree about the en-passant square: chess.js writes it after
  every double push, python-chess only when a capture is legal. So the FEN the
  client sends for the position after 1.e4 and the one the server computes by
  pushing 1.e4 differ, and keying on either raw string forks the node, forks the
  explorer cache, and quietly disables transposition merging.
* **Coverage is weighted by how likely a reply is, not by how many there are.**
  Covering the three replies you meet 80% of the time is a finished repertoire;
  covering twelve rare ones and missing the main line is not. Weight comes from
  the peer explorer corpus, so "likely" means likely *at your rating*.
* **Engine and explorer are both optional.** Every evidence source degrades to
  unknown independently, and the builder is fully usable with none of them —
  which is also the only way it is testable on a box with no Stockfish and no
  network.
"""

from __future__ import annotations

import json
import logging
import sqlite3
from dataclasses import dataclass
from typing import Any, Callable, Iterable, Mapping, Sequence

import chess
import chess.pgn

from core.opening_book import (
    OpeningBookConstants,
    build_candidates,
    rank_candidates,
)
from core.opening_signals import row_games, signals_for_position
from core.openings import named_position
from core.repertoire import BLACK, WHITE, position_key
from pipeline.lichess_explorer import LICHESS, MASTERS
from server import opening_cache, position_cache
from server.opening_settings import load_settings

logger = logging.getLogger(__name__)

COLORS: tuple[str, ...] = (WHITE, BLACK)
MINE = "mine"
THEIRS = "theirs"
ROLES: tuple[str, ...] = (MINE, THEIRS)

START_FEN = chess.Board().fen()

AnalyzeFn = Callable[..., Mapping[str, Any]]
MaiaFn = Callable[..., Sequence[str] | None]


# --------------------------------------------------------------------------- #
# Evidence                                                                     #
# --------------------------------------------------------------------------- #


#: Marks what this panel stored in ``position_cache``. An evaluation of an
#: opening position does not change enough between Stockfish versions to ask again.
_CACHE_TAG = "openings"
#: Depth for one move that was not among the engine's own first choices.
SINGLE_MOVE_DEPTH = 14
#: Depth for a first look, about half a second where the full depth takes four.
QUICK_DEPTH = 12


def engine_lines(
    connection: sqlite3.Connection,
    fen: str,
    analyze_fn: AnalyzeFn | None,
    *,
    depth: int,
    multipv: int,
) -> tuple[list[dict[str, Any]] | None, str]:
    """The engine's first choices, remembered, and where they came from."""

    board = chess.Board(fen)
    if analyze_fn is None or board.is_game_over():
        return None, "off"
    known = position_cache.get_features(
        connection, board, depth=depth, multipv=multipv, engine_version=_CACHE_TAG
    )
    if known is not None:
        return known["top_moves"], "engine"
    try:
        found = [
            {"move": str(m["move"]), "eval": m.get("eval"), "pv": list(m.get("pv") or [])[:8]}
            for m in analyze_fn(fen, depth=depth, multipv=multipv).get("top_moves") or []
        ]
    except Exception:  # noqa: BLE001 - a missing binary must not take the panel down
        logger.warning("no engine for an opening position", exc_info=True)
        return None, "unavailable"
    if not found:
        return None, "empty"
    position_cache.put_features(
        connection, board, depth=depth, multipv=multipv, features={"top_moves": found},
        engine_version=_CACHE_TAG,
    )
    return found, "engine"


def evals_for(
    connection: sqlite3.Connection, fen: str, ucis: Sequence[str], analyze_fn: AnalyzeFn | None
) -> dict[str, int]:
    """Centipawns for the mover after each move, for moves the engine did not list."""

    out: dict[str, int] = {}
    for uci in ucis:
        board = chess.Board(fen)
        move = chess.Move.from_uci(uci)
        if move not in board.legal_moves:
            continue
        board.push(move)
        lines, _ = engine_lines(
            connection, board.fen(), analyze_fn, depth=SINGLE_MOVE_DEPTH, multipv=1
        )
        if lines and lines[0]["eval"] is not None:
            out[uci] = -int(lines[0]["eval"])
    return out


def band_of(connection: sqlite3.Connection, user_id: int) -> tuple[int, int]:
    """The Lichess rating groups whose games count as the player's level."""

    return load_settings(connection, user_id).band


def gather_evidence(
    connection: sqlite3.Connection,
    fen: str,
    *,
    user_id: int,
    analyze_fn: AnalyzeFn | None = None,
    maia_fn: MaiaFn | None = None,
    constants: OpeningBookConstants | None = None,
    allow_network: bool = True,
    quick: bool = False,
) -> dict[str, Any]:
    """Everything known about one position, with each source failing alone.

    Returns the three raw inputs plus a ``sources`` map saying, per source,
    whether we got an answer and from where. The UI needs that map: "no games
    here" and "we could not reach the explorer" produce the same empty list and
    mean opposite things.
    """

    constants = constants or OpeningBookConstants.load()
    board = chess.Board(fen)

    explorer = opening_cache.begin(  # answers while the engine thinks
        connection,
        fen,
        ratings=list(band_of(connection, user_id)),
        allow_network=allow_network,
    )

    asked = {"depth": constants.default_depth, "multipv": constants.default_multipv}
    if quick and position_cache.get_features(
        connection, board, engine_version=_CACHE_TAG, **asked
    ) is None:
        asked["depth"] = QUICK_DEPTH
    engine_top, engine_source = engine_lines(connection, fen, analyze_fn, **asked)

    maia_top: list[str] | None = None
    maia_source = "off"
    if maia_fn is not None and not board.is_game_over():
        try:
            result = maia_fn(fen, net=constants.maia_rating, k=3)
            maia_top = list(result) if result else None
            maia_source = "maia" if maia_top else "unavailable"
        except Exception:  # noqa: BLE001 — same contract as the engine above
            maia_top, maia_source = None, "unavailable"

    answers = explorer()
    masters, masters_source = answers[MASTERS]
    peers, peers_source = answers[LICHESS]
    return {
        "masters": masters,
        "peers": peers,
        "engine_top": engine_top,
        "maia_top": maia_top,
        "sources": {
            "masters": masters_source,
            "peers": peers_source,
            "engine": engine_source,
            "maia": maia_source,
            "maia_rating": constants.maia_rating,
        },
    }


def candidates_for(
    connection: sqlite3.Connection,
    fen: str,
    *,
    user_id: int,
    color: str,
    analyze_fn: AnalyzeFn | None = None,
    maia_fn: MaiaFn | None = None,
    constants: OpeningBookConstants | None = None,
    allow_network: bool = True,
    quick: bool = False,
) -> dict[str, Any]:
    """Ranked candidates for one position, each with its three dots."""

    constants = constants or OpeningBookConstants.load()
    board = chess.Board(fen)
    evidence = gather_evidence(
        connection,
        fen,
        user_id=user_id,
        analyze_fn=analyze_fn,
        maia_fn=maia_fn,
        constants=constants,
        allow_network=allow_network,
        quick=quick,
    )

    peers = evidence["peers"] or {}
    masters = evidence["masters"] or {}
    # The dot is about the moves we are actually showing, so the universe is the
    # union of everything any source mentioned — computed once here and reused
    # for the signals so a move can never be scored against a list it is not in.
    mentioned = {
        str(r["uci"])
        for source in (peers, masters)
        for r in (source.get("moves") or [])
        if r.get("uci")
    }
    mentioned |= {
        str(r["move"]) for r in (evidence["engine_top"] or []) if r.get("move")
    }
    legal = {m.uci() for m in board.legal_moves}
    ucis = sorted(mentioned & legal)

    signals = signals_for_position(
        ucis,
        engine_top_moves=evidence["engine_top"],
        maia_top_moves=evidence["maia_top"],
        explorer_rows=(peers.get("moves") if evidence["peers"] is not None else None),
        for_white=board.turn == chess.WHITE,
    )

    node = find_node(connection, user_id, color=color, fen=fen)
    chosen = [e["uci"] for e in load_edges(connection, user_id, node["id"])] if node else []

    ranked = rank_candidates(
        build_candidates(
            fen,
            masters=masters or None,
            peers=peers or None,
            engine_top_moves=evidence["engine_top"],
            signals=signals,
            repertoire_ucis=chosen,
            constants=constants,
        ),
        constants=constants,
    )

    for candidate in ranked:
        after = chess.Board(fen)
        after.push_uci(candidate.uci)
        named = named_position(after.epd())
        if named:
            candidate.opening_name, candidate.opening_eco = named.name, named.eco
    here = named_position(position_key(fen))
    return {
        "fen": fen,
        "fen_key": position_key(fen),
        "turn": WHITE if board.turn == chess.WHITE else BLACK,
        "user_to_move": (board.turn == chess.WHITE) == (color == WHITE),
        "ply": board.ply(),
        "legal_moves": sorted(legal),
        "candidates": [c.as_dict() for c in ranked],
        "chosen": chosen,
        "opening_name": here.name if here else (
            peers.get("opening_name") or masters.get("opening_name")
        ),
        "opening_eco": here.eco if here else (
            peers.get("opening_eco") or masters.get("opening_eco")
        ),
        "sources": evidence["sources"],
        "totals": {
            "masters": sum(row_games(r) for r in (masters.get("moves") or [])),
            "peers": sum(row_games(r) for r in (peers.get("moves") or [])),
        },
    }


# --------------------------------------------------------------------------- #
# The tree                                                                     #
# --------------------------------------------------------------------------- #


def find_node(
    connection: sqlite3.Connection, user_id: int, *, color: str, fen: str
) -> sqlite3.Row | None:
    return connection.execute(
        "SELECT * FROM opening_nodes WHERE user_id = ? AND color = ? AND fen_key = ?",
        (user_id, color, position_key(fen)),
    ).fetchone()


def load_edges(
    connection: sqlite3.Connection, user_id: int, node_id: int
) -> list[dict[str, Any]]:
    rows = connection.execute(
        "SELECT * FROM opening_edges WHERE user_id = ? AND node_id = ? ORDER BY id",
        (user_id, node_id),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        try:
            signals = json.loads(row["signals"]) if row["signals"] else None
        except (json.JSONDecodeError, TypeError):
            signals = None
        out.append(
            {
                "id": int(row["id"]),
                "uci": str(row["uci"]),
                "san": str(row["san"]),
                "role": str(row["role"]),
                "note": row["note"],
                "signals": signals,
            }
        )
    return out


def add_edge(
    connection: sqlite3.Connection,
    user_id: int,
    *,
    color: str,
    fen: str,
    uci: str,
    path_uci: Sequence[str] = (),
    note: str | None = None,
    signals: Mapping[str, Any] | None = None,
    opening_name: str | None = None,
    opening_eco: str | None = None,
) -> dict[str, Any]:
    """Choose ``uci`` at ``fen``. Creates the node and the child node.

    ``role`` is derived, never passed: whose move it is at this position and
    which colour the repertoire is for together decide whether this is the
    player's decision or an opponent reply being covered. Letting the caller
    send it invites a repertoire that drills you on your opponent's moves.

    The signals are **snapshotted onto the edge**. They are a statement about
    what the evidence said when the choice was made, and the evidence moves —
    the engine gets deeper, the explorer accrues games. Same reasoning as
    ``dev_labels`` storing the score it was shown.
    """

    move = NewMove(
        fen=fen, uci=uci, path=tuple(path_uci), note=note, signals=signals,
        opening_name=opening_name, opening_eco=opening_eco,
    )
    return add_moves(connection, user_id, color=color, moves=[move])[0]


@dataclass(frozen=True)
class NewMove:
    """One move to put in a repertoire, and where it is played."""

    fen: str
    uci: str
    path: tuple[str, ...] = ()
    note: str | None = None
    signals: Mapping[str, Any] | None = None
    opening_name: str | None = None
    opening_eco: str | None = None


def add_moves(
    connection: sqlite3.Connection, user_id: int, *, color: str, moves: Iterable[NewMove]
) -> list[dict[str, Any]]:
    """Save moves in one transaction. Raises ``ValueError`` for an illegal one.

    Each answer says whether the move is ``new``, so that an import can be
    undone without touching what was there before.
    """

    nodes = {
        str(row["fen_key"]): int(row["id"])
        for row in connection.execute(
            "SELECT id, fen_key FROM opening_nodes WHERE user_id = ? AND color = ?",
            (user_id, color),
        )
    }

    def node_id(board: chess.Board, path: Sequence[str], name: str | None, eco: str | None) -> int:
        key = board.epd()
        if key not in nodes:
            known = named_position(key)
            nodes[key] = int(connection.execute(
                """
                INSERT INTO opening_nodes
                    (user_id, color, fen_key, fen, ply, path_uci, opening_name, opening_eco)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id
                """,
                (
                    user_id, color, key, board.fen(), board.ply(), " ".join(path),
                    known.name if known else name, known.eco if known else eco,
                ),
            ).fetchone()[0])
        elif name:
            connection.execute(
                "UPDATE opening_nodes SET opening_name = ?, opening_eco = ? "
                "WHERE id = ? AND opening_name IS NULL",
                (name, eco, nodes[key]),
            )
        return nodes[key]

    saved = []
    with connection:
        for wanted in moves:
            board = chess.Board(wanted.fen)
            move = chess.Move.from_uci(wanted.uci)
            if move not in board.legal_moves:
                raise ValueError(f"{wanted.uci} is not legal in that position")
            san = board.san(move)
            role = MINE if (board.turn == chess.WHITE) == (color == WHITE) else THEIRS
            parent = node_id(board, wanted.path, wanted.opening_name, wanted.opening_eco)
            board.push(move)
            child = node_id(board, [*wanted.path, wanted.uci], None, None)
            before = connection.execute(
                "SELECT id FROM opening_edges WHERE node_id = ? AND uci = ?", (parent, wanted.uci)
            ).fetchone()
            edge = connection.execute(
                """
                INSERT INTO opening_edges
                    (user_id, node_id, uci, san, role, note, signals, child_key)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(node_id, uci) DO UPDATE SET
                    note = COALESCE(excluded.note, opening_edges.note),
                    signals = COALESCE(excluded.signals, opening_edges.signals)
                RETURNING id
                """,
                (
                    user_id, parent, wanted.uci, san, role, wanted.note,
                    json.dumps(dict(wanted.signals)) if wanted.signals else None, board.epd(),
                ),
            ).fetchone()
            saved.append({
                "edge_id": int(edge[0]), "new": before is None,
                "node_id": parent, "child_id": child,
                "uci": wanted.uci, "san": san, "role": role, "fen_after": board.fen(),
            })
    return saved


def moves_of_line(base: str, line: Sequence[str]) -> list[NewMove]:
    """A line of moves from ``base``, each with the position it is played in."""

    board = chess.Board(base)
    from_start = board.fen() == START_FEN
    out = []
    for index, uci in enumerate(line):
        out.append(NewMove(board.fen(), uci, tuple(line[:index]) if from_start else ()))
        try:
            board.push_uci(uci)
        except ValueError as exc:
            raise ValueError(f"{uci} is not legal in that position") from exc
    return out


def set_note(
    connection: sqlite3.Connection, user_id: int, *, color: str, fen: str, uci: str, note: str
) -> bool:
    node = find_node(connection, user_id, color=color, fen=fen)
    if node is None:
        return False
    with connection:
        return connection.execute(
            "UPDATE opening_edges SET note = ? WHERE node_id = ? AND uci = ?",
            (note.strip() or None, int(node["id"]), uci),
        ).rowcount > 0


def remove_edge(
    connection: sqlite3.Connection, user_id: int, *, color: str, fen: str, uci: str
) -> list[dict[str, Any]]:
    """Take a move out, with whatever only that move led to.

    A position another line still reaches keeps its moves. Returns everything
    taken out, in a form :func:`restore` puts back, and an empty list when the
    move was not there.
    """

    links = _links(connection, user_id, color)
    key = position_key(fen)
    target = [e for e in links if e["fen_key"] == key and e["uci"] == uci]
    if not target:
        return []
    led_to = {e["child_key"] for e in links}
    roots = {e["fen_key"] for e in links} - led_to
    rest = [e for e in links if e is not target[0]]
    by_node: dict[str, list[sqlite3.Row]] = {}
    for edge in rest:
        by_node.setdefault(edge["fen_key"], []).append(edge)
    reached: set[str] = set()
    todo = list(roots)
    while todo:
        here = todo.pop()
        if here not in reached:
            reached.add(here)
            todo.extend(e["child_key"] for e in by_node.get(here, []))
    return _delete(connection, target + [e for e in rest if e["fen_key"] not in reached])


def remove_edges(
    connection: sqlite3.Connection, user_id: int, edge_ids: Sequence[int]
) -> int:
    """Undo an import or a fill: take out exactly these moves."""

    with connection:
        return sum(
            connection.execute(
                "DELETE FROM opening_edges WHERE user_id = ? AND id = ?", (user_id, int(i))
            ).rowcount
            for i in edge_ids
        )


def clear(connection: sqlite3.Connection, user_id: int, *, color: str) -> list[dict[str, Any]]:
    """Empty one repertoire."""

    return _delete(connection, _links(connection, user_id, color))


def restore(
    connection: sqlite3.Connection, user_id: int, *, color: str, moves: Sequence[Mapping[str, Any]]
) -> int:
    """Put back what :func:`remove_edge` or :func:`clear` took out."""

    return len(add_moves(connection, user_id, color=color, moves=[
        NewMove(str(m["fen"]), str(m["uci"]), tuple(str(m.get("path") or "").split()), m.get("note"))
        for m in moves
    ]))


def _links(connection: sqlite3.Connection, user_id: int, color: str) -> list[sqlite3.Row]:
    return connection.execute(
        """
        SELECT e.id, e.uci, e.note, e.child_key, n.fen_key, n.fen, n.path_uci
        FROM opening_edges e JOIN opening_nodes n ON n.id = e.node_id
        WHERE e.user_id = ? AND n.color = ? ORDER BY n.ply, e.id
        """,
        (user_id, color),
    ).fetchall()


def _delete(connection: sqlite3.Connection, edges: Sequence[sqlite3.Row]) -> list[dict[str, Any]]:
    with connection:
        connection.executemany("DELETE FROM opening_edges WHERE id = ?", [(e["id"],) for e in edges])
    return [
        {"fen": e["fen"], "uci": e["uci"], "path": e["path_uci"], "note": e["note"]} for e in edges
    ]


def load_tree(
    connection: sqlite3.Connection, user_id: int, *, color: str
) -> dict[str, Any]:
    """Every node and edge for one colour, plus what it adds up to."""

    nodes = connection.execute(
        "SELECT * FROM opening_nodes WHERE user_id = ? AND color = ? ORDER BY ply, id",
        (user_id, color),
    ).fetchall()
    edges = connection.execute(
        """
        SELECT e.*, n.fen, n.fen_key, n.ply, n.path_uci
        FROM opening_edges e JOIN opening_nodes n ON n.id = e.node_id
        WHERE e.user_id = ? AND n.color = ?
        ORDER BY n.ply, e.id
        """,
        (user_id, color),
    ).fetchall()

    node_payload = [
        {
            "id": int(n["id"]),
            "fen": str(n["fen"]),
            "fen_key": str(n["fen_key"]),
            "ply": int(n["ply"]),
            "path": str(n["path_uci"]).split() if n["path_uci"] else [],
            "opening_name": n["opening_name"],
            "opening_eco": n["opening_eco"],
        }
        for n in nodes
    ]
    edge_payload = [
        {
            "id": int(e["id"]),
            "node_id": int(e["node_id"]),
            "fen": str(e["fen"]),
            "ply": int(e["ply"]),
            "uci": str(e["uci"]),
            "san": str(e["san"]),
            "role": str(e["role"]),
            "note": e["note"],
            "path": str(e["path_uci"]).split() if e["path_uci"] else [],
        }
        for e in edges
    ]
    mine = [e for e in edge_payload if e["role"] == MINE]
    return {
        "color": color,
        "nodes": node_payload,
        "edges": edge_payload,
        "moves": len(edge_payload),
        "decisions": len(mine),
        "max_ply": max((n["ply"] for n in node_payload), default=0),
        "lines": build_lines(node_payload, edge_payload),
    }


def build_lines(
    nodes: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Walk the tree into displayable lines, one per leaf.

    Depth-first from every root, following every chosen edge. A cycle is
    impossible in a legal game tree keyed by position *plus* side to move, but
    repetition can revisit a position, so the walk carries a visited set —
    without it a repetition in a stored line hangs the request.

    A root is a node nothing points *at*, not "the node at ply 0". A PGN
    imported from a ``[FEN]``/``[SetUp]`` header — which is how most study
    chapters are written — has no ply-0 node at all, and anchoring on one made
    every such import vanish from this view while still sitting in the database.
    """

    by_fen: dict[str, list[Mapping[str, Any]]] = {}
    for edge in edges:
        by_fen.setdefault(position_key(str(edge["fen"])), []).append(edge)
    if not by_fen:
        return []

    reached: set[str] = set()
    for edge in edges:
        try:
            board = chess.Board(str(edge["fen"]))
            board.push(chess.Move.from_uci(str(edge["uci"])))
        except ValueError:
            continue
        reached.add(position_key(board.fen()))

    roots = [
        n
        for n in nodes
        if position_key(str(n["fen"])) in by_fen
        and position_key(str(n["fen"])) not in reached
    ]
    if not roots:
        return []

    lines: list[dict[str, Any]] = []

    def walk(fen: str, moves: list[Mapping[str, Any]], seen: frozenset[str]) -> None:
        key = position_key(fen)
        children = by_fen.get(key, [])
        if not children or key in seen or len(moves) > 60:
            if moves:
                lines.append(
                    {
                        "key": " ".join(str(m["uci"]) for m in moves),
                        "moves": [
                            {
                                "uci": str(m["uci"]),
                                "san": str(m["san"]),
                                "role": str(m["role"]),
                                "fen": str(m["fen"]),
                                "note": m.get("note"),
                            }
                            for m in moves
                        ],
                        "plies": len(moves),
                    }
                )
            return
        for edge in children:
            board = chess.Board(str(edge["fen"]))
            board.push(chess.Move.from_uci(str(edge["uci"])))
            walk(board.fen(), [*moves, edge], seen | {key})

    for root in roots:
        walk(str(root["fen"]), [], frozenset())
    lines.sort(key=lambda line: (-line["plies"], line["key"]))
    return lines


def book_pgn(tree: Mapping[str, Any]) -> str:
    """The book as PGN: one game per starting position, choices as variations.

    What :mod:`server.opening_import` reads back, and what every study tool
    accepts. A position reached a second time is not written out again.
    """

    by_key: dict[str, list[Mapping[str, Any]]] = {}
    for edge in tree["edges"]:
        by_key.setdefault(position_key(edge["fen"]), []).append(edge)

    def add(node: chess.pgn.GameNode, seen: set[str]) -> None:
        key = position_key(node.board().fen())
        if key in seen:
            if key in by_key:
                node.comment = " ".join(filter(None, (node.comment, "Transposes to a line above.")))
            return
        seen.add(key)
        for edge in by_key.get(key, []):
            child = node.add_variation(
                chess.Move.from_uci(edge["uci"]), comment=str(edge["note"] or "")
            )
            add(child, seen)

    games = []
    for root in build_graph(tree["nodes"], tree["edges"])["nodes"]:
        if root["parent"] is not None:
            continue
        game = chess.pgn.Game()
        game.headers["Event"] = f"My repertoire as {str(tree['color']).title()}"
        if root["key"] != position_key(chess.STARTING_FEN):
            game.setup(root["fen"])
        add(game, set())
        games.append(str(game))
    return "\n\n".join(games) + "\n" if games else ""


# --------------------------------------------------------------------------- #
# The graph                                                                    #
# --------------------------------------------------------------------------- #


def build_graph(
    nodes: Sequence[Mapping[str, Any]], edges: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """The tree as a drawable graph: nodes with parents, edges between them.

    Distinct from :func:`build_lines`, which flattens the tree into readable
    lines and duplicates shared prefixes across them — fine for a text list,
    wrong for a picture, where 1.e4 must be *one* circle with several children
    rather than one per line through it.

    Transpositions are the reason this returns a DAG's spanning tree rather than
    the DAG: a position reachable two ways has two parents, and a node with two
    parents has no place on a tidy layered layout. The first parent found (by
    ply, then insertion order) keeps the child; the other link is reported in
    ``transpositions`` so the UI can draw it as a hint rather than a branch.
    """

    by_key: dict[str, dict[str, Any]] = {}
    for node in nodes:
        key = position_key(str(node["fen"]))
        by_key.setdefault(
            key,
            {
                "key": key,
                "fen": str(node["fen"]),
                "ply": int(node["ply"]),
                "opening_name": node.get("opening_name"),
                "parent": None,
                "san": None,
                "uci": None,
                "role": None,
                "children": 0,
            },
        )

    links: list[dict[str, Any]] = []
    transpositions: list[dict[str, Any]] = []
    for edge in sorted(edges, key=lambda e: (int(e["ply"]), int(e["id"]))):
        parent_key = position_key(str(edge["fen"]))
        try:
            board = chess.Board(str(edge["fen"]))
            board.push(chess.Move.from_uci(str(edge["uci"])))
        except ValueError:
            continue
        child_key = position_key(board.fen())
        child = by_key.get(child_key)
        if child is None:
            # An edge whose child node row is missing (a half-written import).
            # Draw the edge but do not invent a node for it.
            continue
        link = {
            "from": parent_key,
            "to": child_key,
            "san": str(edge["san"]),
            "uci": str(edge["uci"]),
            "role": str(edge["role"]),
        }
        if child["parent"] is None and child_key != parent_key:
            child["parent"] = parent_key
            child["san"] = str(edge["san"])
            child["uci"] = str(edge["uci"])
            child["role"] = str(edge["role"])
            links.append(link)
            if parent_key in by_key:
                by_key[parent_key]["children"] += 1
        else:
            transpositions.append(link)

    # Only nodes that are on the tree — a position with no parent and no
    # children is a stray row (a child node created for an edge later removed)
    # and drawing it as a floating circle is noise.
    roots = [n for n in by_key.values() if n["parent"] is None and n["children"]]
    keep = {n["key"] for n in by_key.values() if n["parent"] is not None}
    keep |= {n["key"] for n in roots}

    return {
        "nodes": [n for n in by_key.values() if n["key"] in keep],
        "links": [l for l in links if l["from"] in keep and l["to"] in keep],
        "transpositions": [
            t for t in transpositions if t["from"] in keep and t["to"] in keep
        ],
        "roots": [n["key"] for n in roots],
    }


# --------------------------------------------------------------------------- #
# Coverage                                                                     #
# --------------------------------------------------------------------------- #


def coverage_for(
    connection: sqlite3.Connection,
    fen: str,
    *,
    user_id: int,
    color: str,
    allow_network: bool = False,
) -> dict[str, Any]:
    """How much of the likely reply space at ``fen`` this repertoire answers.

    Weighted by frequency in the peer corpus, so three replies covering 80% of
    what you actually face beats twelve covering 30%. Returns ``None`` coverage
    — not ``0`` — when there is no explorer data, because "you have covered
    nothing" and "we do not know what you face" are different and only one of
    them is your fault.
    """

    peers, source = opening_cache.lookup(
        connection,
        fen,
        ratings=list(band_of(connection, user_id)),
        allow_network=allow_network,
    )
    node = find_node(connection, user_id, color=color, fen=fen)
    chosen = {e["uci"] for e in load_edges(connection, user_id, node["id"])} if node else set()

    if peers is None:
        return {"coverage": None, "source": source, "uncovered": [], "chosen": sorted(chosen)}

    rows = peers.get("moves") or []
    total = sum(row_games(r) for r in rows)
    if not total:
        return {"coverage": None, "source": source, "uncovered": [], "chosen": sorted(chosen)}

    covered = sum(row_games(r) for r in rows if str(r.get("uci")) in chosen)
    uncovered = sorted(
        (
            {
                "uci": str(r["uci"]),
                "san": str(r.get("san") or ""),
                "share": round(row_games(r) / total, 4),
                "games": row_games(r),
            }
            for r in rows
            if str(r.get("uci")) not in chosen and row_games(r) > 0
        ),
        key=lambda r: -r["share"],
    )
    return {
        "coverage": round(min(1.0, covered / total), 4),
        "source": source,
        "uncovered": uncovered[:8],
        "chosen": sorted(chosen),
    }


__all__ = [
    "COLORS",
    "MINE",
    "ROLES",
    "START_FEN",
    "THEIRS",
    "NewMove",
    "add_edge",
    "add_moves",
    "band_of",
    "build_graph",
    "build_lines",
    "candidates_for",
    "clear",
    "coverage_for",
    "engine_lines",
    "evals_for",
    "find_node",
    "gather_evidence",
    "load_edges",
    "load_tree",
    "moves_of_line",
    "remove_edge",
    "remove_edges",
    "restore",
    "set_note",
]
