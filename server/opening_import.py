"""Bring a repertoire in from anywhere: a file, a paste, a Lichess study.

Every opening tool can give its lines as text, and most of them as PGN. This
reads PGN with variations and comments, bare move lists ("1. e4 c5 2. Nf3",
"e4 c5 Nf3", "e2e4 c7c5"), one line or many, with or without a title in front,
and lines that begin from a FEN.

* **Variations are branches.** ``1.e4 c5 2.Nf3 (2.Nc3 Nc6) d6`` is three
  decisions, and a repertoire keeps most of its content in the brackets.
* **Comments become notes**, without the arrows and clock marks tools hide in
  them.
* **A move of yours marked as a mistake is left out.** Authors write
  ``(4. Nxe5?? Nxe5)`` to explain a trap, not to recommend it.
* **What cannot be read is counted, never fatal.** Five games of which one is
  broken bring in four.

Whose repertoire it is has to be known, because it decides which moves are
drilled. Lichess writes it in the study; otherwise :func:`guess_color` reads it
off the shape, since a repertoire gives its owner one move and the opponent
several. The player confirms it before anything is saved.
"""

from __future__ import annotations

import io
import re
import sqlite3
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any

import chess
import chess.pgn

from core.repertoire import BLACK, WHITE
from pipeline.lichess_explorer import request_headers
from server import openings_build
from server.openings_build import NewMove

#: Half-moves kept of each line: 20 moves a side. Model games run on for ever.
MAX_PLIES = 40
#: Moves saved from one import, and games read from one text.
MAX_MOVES = 6000
MAX_GAMES = 300
MAX_NOTE = 2000

#: Fetches a study as text. Tests put a fake here.
FETCH_TEXT: Callable[[str], str] | None = None

_STUDY = re.compile(r"^\s*(?:https?://)?lichess\.org/study/(\w{8})(?:/(\w{8}))?\S*\s*$")
_HIDDEN = re.compile(r"\[%[^\]]*\]")
_NUMBER = re.compile(r"\d+\s*\.(?:\s*\.\s*\.|\.\.)?|\d+…")
_MOVE = re.compile(
    r"^(?:[KQRBNkqrbn♔-♟]?[a-h]?[1-8]?[x:]?[a-h][1-8](?:=?[QRBNqrbn])?|[a-h][1-8]-?[a-h][1-8]=?[qrbn]?"
    r"|[Oo0]-[Oo0](?:-[Oo0])?)[+#]?[!?]*$"
)
_FEN = re.compile(r"([1-8pnbrqkPNBRQK]+(?:/[1-8pnbrqkPNBRQK]+){7} [wb] (?:[KQkq]+|-) (?:[a-h][36]|-)(?: \d+ \d+)?)")
_FIGURINES = str.maketrans("♔♕♖♗♘♚♛♜♝♞", "KQRBNKQRBN", "♙♟")
#: Marks a move as bad: ?, ?? and ?!
_BAD = {2, 4, 6}


class ImportProblem(ValueError):
    """Nothing could be read, with the reason to show."""


@dataclass
class Chapter:
    """One game or line: its moves, parents before children."""

    name: str
    start: str
    eco: str | None = None
    orientation: str | None = None
    #: ``(fen, uci, moves before it, note, marked as a mistake)``
    moves: list[tuple[str, str, tuple[str, ...], str | None, bool]] = field(default_factory=list)
    too_deep: int = 0
    unreadable: int = 0

    @property
    def main(self) -> list[str]:
        line: tuple[str, ...] = ()
        for _, uci, before, _, _ in self.moves:
            if before == line:
                line = (*line, uci)
        return list(line)


# --------------------------------------------------------------------------- #
# Reading                                                                      #
# --------------------------------------------------------------------------- #


def fetch_study(url: str) -> str | None:
    """The study behind a Lichess link as PGN, or ``None`` when it is no such link."""

    match = _STUDY.match(url)
    if match is None:
        return None
    study, chapter = match.groups()
    path = f"{study}/{chapter}" if chapter else study
    try:
        return (FETCH_TEXT or _fetch)(f"https://lichess.org/api/study/{path}.pgn")
    except urllib.error.HTTPError as exc:
        raise ImportProblem(
            "Lichess does not let anyone read this study. Make it public or unlisted, "
            "or download its PGN and paste that here."
            if exc.code in (401, 403, 404) else f"Lichess answered with an error ({exc.code})."
        ) from exc
    except (OSError, TimeoutError) as exc:
        raise ImportProblem(
            "Lichess could not be reached. Download the study's PGN and paste it here."
        ) from exc


def _fetch(url: str) -> str:
    request = urllib.request.Request(url, headers=request_headers(accept="application/x-chess-pgn"))
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read(4_000_000).decode("utf-8", "replace")


def read(text: str, *, max_plies: int = MAX_PLIES) -> list[Chapter]:
    """Every chapter in a text. Raises :class:`ImportProblem` when there is none."""

    text = text.replace("\r\n", "\n").replace("\ufeff", "").translate(_FIGURINES)
    chapters: list[Chapter] = []
    if re.search(r'^\s*\[\w+\s+"', text, re.MULTILINE):
        chapters = _read_pgn(text, max_plies)
    else:
        for name, fen, moves in _bare_lines(text):
            found = _read_line(name, fen, moves, max_plies)
            if found.moves or found.unreadable:
                chapters.append(found)
    if not any(c.moves for c in chapters):
        raise ImportProblem(
            "No moves found in that text. It reads PGN, or plain lines such as “1. e4 c5 2. Nf3”."
        )
    return chapters


def _read_pgn(text: str, max_plies: int) -> list[Chapter]:
    stream, chapters = io.StringIO(text), []
    while len(chapters) < MAX_GAMES:
        try:
            game = chess.pgn.read_game(stream)
        except (ValueError, RuntimeError):
            break
        if game is None:
            break
        try:
            board = game.board()
        except ValueError:
            chapters.append(Chapter("Unreadable position", chess.STARTING_FEN, unreadable=1))
            continue
        chapters.append(_from_game(game, board, len(chapters) + 1, max_plies))
    return chapters


def _from_game(game: chess.pgn.Game, board: chess.Board, number: int, max_plies: int) -> Chapter:
    tags = {k: v for k, v in game.headers.items() if v and v not in ("?", "*", "????.??.??")}
    event = tags.get("Event", "")
    players = " – ".join(filter(None, (tags.get("White"), tags.get("Black"))))
    chapter = Chapter(
        # Lichess calls a chapter "Study: Chapter", which says more than its opening.
        name=tags.get("ChapterName") or (event if ": " in event else "") or tags.get("Opening")
        or event or players or f"Line {number}",
        start=board.fen(), eco=tags.get("ECO"),
        orientation=str(tags.get("Orientation", "")).lower() or None,
        unreadable=len(game.errors),
    )
    # A deep study would overflow Python's stack if this called itself.
    todo = [(game, board, ())]
    while todo:
        node, here, before = todo.pop()
        later = []
        for child in node.variations:
            if len(before) >= max_plies:
                chapter.too_deep += 1
                continue
            chapter.moves.append((
                here.fen(), child.move.uci(), before, _note(child.comment), bool(child.nags & _BAD)
            ))
            after = here.copy(stack=False)
            after.push(child.move)
            later.append((child, after, (*before, child.move.uci())))
        todo.extend(reversed(later))
    return chapter


def _note(comment: str) -> str | None:
    clean = re.sub(r"\s+", " ", _HIDDEN.sub(" ", comment)).strip()
    return clean[:MAX_NOTE] or None


def _bare_lines(text: str) -> list[tuple[str, str, str]]:
    """``(title, starting FEN, moves)`` for every line in a text without PGN tags."""

    found: list[list[str]] = []
    title = ""
    for raw in text.splitlines():
        row = raw.strip().strip("•*-–—|").strip()
        if not row:
            title = ""
            continue
        fen = chess.STARTING_FEN
        if match := _FEN.search(row):
            fen, row = match[1], (row[: match.start()] + " " + row[match.end():]).strip()
        head, moves = _split_title(row)
        if not moves:
            if fen != chess.STARTING_FEN:
                found.append([head or title, fen, ""])
            else:
                title = head
            continue
        number = _NUMBER.match(moves)
        carries_on = (
            found and not head and fen == chess.STARTING_FEN
            and ((number and not re.match(r"1\s*\.(?!\s*\.)", moves)) or _open(found[-1][2]) or not found[-1][2])
        )
        if carries_on:
            found[-1][2] += f" {moves}"
        else:
            found.append([head or title, fen, moves])
    return [(name, fen, moves) for name, fen, moves in found if moves][:MAX_GAMES]


def _open(moves: str) -> bool:
    return moves.count("(") > moves.count(")") or moves.count("{") > moves.count("}")


def _split_title(row: str) -> tuple[str, str]:
    """A title in front of the moves, such as ``Italian Game: 1. e4 e5``."""

    words = row.split()
    for index, word in enumerate(words):
        bare = _NUMBER.sub("", word)
        if _NUMBER.match(word) and (bare or index + 1 < len(words)):
            following = bare or _NUMBER.sub("", words[index + 1])
            if _MOVE.match(following.strip("(){},;")) or following.startswith(("(", "{")):
                return " ".join(words[:index]).strip(" :,-–—"), " ".join(words[index:])
        elif _MOVE.match(bare) and all(
            _MOVE.match(_NUMBER.sub("", w) or "e4") for w in words[index:index + 3]
        ):
            return " ".join(words[:index]).strip(" :,-–—"), " ".join(words[index:])
    return row.strip(" :,-–—"), ""


def _read_line(name: str, fen: str, moves: str, max_plies: int) -> Chapter:
    if "(" in moves or "{" in moves:
        game = chess.pgn.read_game(io.StringIO(
            moves if fen == chess.STARTING_FEN else f'[SetUp "1"]\n[FEN "{fen}"]\n\n{moves}'
        ))
        if game is not None and game.variations:
            chapter = _from_game(game, game.board(), 1, max_plies)
            chapter.name = name
            return chapter
    board = chess.Board(fen)
    chapter = Chapter(name=name, start=board.fen())
    before: tuple[str, ...] = ()
    for word in _NUMBER.sub(" ", moves).replace(",", " ").split():
        if word in ("1-0", "0-1", "1/2-1/2", "½-½", "*"):
            break
        move = _move(board, word.rstrip("!?"))
        if move is None:
            chapter.unreadable += 1
            break  # what follows no longer fits the position
        if len(before) >= max_plies:
            chapter.too_deep += 1
            continue
        bad = word.endswith(("?", "?!"))
        chapter.moves.append((board.fen(), move.uci(), before, None, bad))
        before = (*before, move.uci())
        board.push(move)
    return chapter


def _move(board: chess.Board, word: str) -> chess.Move | None:
    plain = word.replace("0", "O").replace("o-o", "O-O").replace(":", "x")
    for text in (plain, plain[:1].upper() + plain[1:]):
        try:
            return board.parse_san(text)
        except ValueError:
            continue
    try:
        return board.parse_uci(word.replace("-", "").replace("=", "").lower())
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# Whose repertoire is it                                                       #
# --------------------------------------------------------------------------- #


def named_color(name: str) -> str | None:
    """The side a title names, as in "Caro-Kann for Black" or "White: Italian"."""

    found = [c for c in (WHITE, BLACK) if re.search(rf"\b{c}\b", name, re.IGNORECASE)]
    return found[0] if len(found) == 1 else None


def guess_color(chapters: list[Chapter]) -> str | None:
    """The side that always has one move where the other has several."""

    choices: dict[str, set[str]] = {}
    last = {WHITE: 0, BLACK: 0}
    for chapter in chapters:
        for fen, uci, _, _, bad in chapter.moves:
            if not bad:
                choices.setdefault(" ".join(fen.split()[:4]), set()).add(uci)
        if chapter.main:
            board = chess.Board(chapter.start)
            for uci in chapter.main:
                board.push_uci(uci)
            last[BLACK if board.turn == chess.WHITE else WHITE] += 1
    extra = {WHITE: 0, BLACK: 0}
    for key, moves in choices.items():
        extra[WHITE if key.split()[1] == "w" else BLACK] += len(moves) - 1
    if extra[WHITE] != extra[BLACK]:
        return WHITE if extra[WHITE] < extra[BLACK] else BLACK
    # Lines are written up to the move worth remembering.
    if last[WHITE] != last[BLACK]:
        return WHITE if last[WHITE] > last[BLACK] else BLACK
    return None


# --------------------------------------------------------------------------- #
# Preview and import                                                           #
# --------------------------------------------------------------------------- #


def preview(
    connection: sqlite3.Connection, user_id: int, text: str, *, max_plies: int = MAX_PLIES
) -> dict[str, Any]:
    """What an import would do, per chapter, without saving anything."""

    chapters = read(fetch_study(text) or text, max_plies=max_plies)
    guess = guess_color([c for c in chapters if not named_color(c.name)])
    saved = {c: _saved(connection, user_id, c) for c in (WHITE, BLACK)}
    rows = []
    for index, chapter in enumerate(chapters):
        own = chapter.orientation if chapter.orientation in (WHITE, BLACK) else None
        # Lichess writes "white" for studies nobody turned round, so a clear
        # shape beats it.
        color = named_color(chapter.name) or (guess if own != BLACK and guess else own or guess)
        rows.append({
            "index": index, "name": chapter.name, "color": color, "moves": len(chapter.moves),
            "start": chapter.start, "main": chapter.main,
            "too_deep": chapter.too_deep, "unreadable": chapter.unreadable,
            "sides": {c: _compare(chapter, c, saved[c]) for c in (WHITE, BLACK)},
        })
    return {"chapters": rows, "color": guess}


def _saved(connection: sqlite3.Connection, user_id: int, color: str) -> dict[str, dict[str, str]]:
    out: dict[str, dict[str, str]] = {}
    for row in connection.execute(
        "SELECT n.fen_key, e.uci, e.san FROM opening_edges e "
        "JOIN opening_nodes n ON n.id = e.node_id WHERE e.user_id = ? AND n.color = ?",
        (user_id, color),
    ):
        out.setdefault(row["fen_key"], {})[row["uci"]] = row["san"]
    return out


def _compare(chapter: Chapter, color: str, saved: Mapping[str, Mapping[str, str]]) -> dict[str, Any]:
    new = yours = 0
    clashes = []
    for fen, uci, before, _, bad in chapter.moves:
        mine = (fen.split()[1] == "w") == (color == WHITE)
        if mine and bad:
            continue
        here = saved.get(" ".join(fen.split()[:4]), {})
        if uci in here:
            continue
        new += 1
        yours += mine
        if mine and here:
            board = chess.Board(fen)
            clashes.append({
                "path": list(before), "yours": list(here.values()),
                "theirs": board.san(chess.Move.from_uci(uci)),
            })
    return {"new": new, "yours": yours, "clashes": clashes[:20], "clash_count": len(clashes)}


@dataclass
class ImportReport:
    games: int = 0
    added: int = 0
    decisions: int = 0
    already: int = 0
    skipped_depth: int = 0
    skipped_illegal: int = 0
    skipped_mistakes: int = 0
    kept_yours: int = 0
    truncated: bool = False
    openings: list[str] = field(default_factory=list)
    #: The moves that are new, to take the whole import back with.
    edge_ids: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {**self.__dict__, "message": self.message()}

    def message(self) -> str:
        if not self.added:
            return (
                f"Every move was already in your repertoire ({self.already})." if self.already
                else "Nothing in that text could be added."
            )
        parts = [f"Added {self.added} move{'' if self.added == 1 else 's'}, {self.decisions} of them yours"]
        if not self.decisions:
            # A repertoire filed under the wrong colour saves cleanly and is
            # then never practised, which nobody would notice.
            parts = [f"Added {self.added} moves but none of them yours. If this is your own "
                     "repertoire, import it as the other colour"]
        for count, words in (
            (self.already, "were already there"),
            (self.kept_yours, "left out because you play something else there"),
            (self.skipped_mistakes, "marked as mistakes and left out"),
            (self.skipped_depth, "past the depth limit"),
            (self.skipped_illegal, "could not be read"),
        ):
            if count:
                parts.append(f"{count} {words}")
        if self.truncated:
            parts.append(f"stopped at {MAX_MOVES} moves")
        return " · ".join(parts) + "."


def import_text(
    connection: sqlite3.Connection,
    user_id: int,
    text: str,
    *,
    color: str | None = None,
    colors: Mapping[int, str | None] | None = None,
    max_plies: int = MAX_PLIES,
    max_moves: int = MAX_MOVES,
    keep_mine: bool = False,
) -> ImportReport:
    """Save chapters. ``colors`` gives a chapter's side, and ``None`` leaves it out.

    With ``keep_mine`` a position that already has a move of the player's keeps
    only that one, and what followed the other move is left out with it.
    """

    chapters = read(fetch_study(text) or text, max_plies=max_plies)
    report = ImportReport()
    wanted: dict[str, list[NewMove]] = {WHITE: [], BLACK: []}
    saved = {c: _saved(connection, user_id, c) for c in (WHITE, BLACK)} if keep_mine else {}
    seen: set[tuple[str, str, str]] = set()
    guess = guess_color(chapters)
    for index, chapter in enumerate(chapters):
        side = colors[index] if colors and index in colors else color or guess
        report.skipped_illegal += chapter.unreadable
        if side is None:
            continue
        report.games += 1
        report.skipped_depth += chapter.too_deep
        if chapter.name and chapter.name not in report.openings:
            report.openings.append(chapter.name)
        dropped: list[tuple[str, ...]] = []
        for fen, uci, before, note, bad in chapter.moves:
            if any(before[: len(d)] == d for d in dropped):
                continue
            key = " ".join(fen.split()[:4])
            if (fen.split()[1] == "w") == (side == WHITE):
                here = saved.get(side, {}).get(key, {})
                if bad:
                    report.skipped_mistakes += 1
                    dropped.append((*before, uci))
                    continue
                if here and uci not in here:
                    report.kept_yours += 1
                    dropped.append((*before, uci))
                    continue
            if (side, key, uci) in seen:
                continue
            if len(seen) >= max_moves:
                report.truncated = True
                break
            seen.add((side, key, uci))
            path = before if chapter.start == chess.STARTING_FEN else ()
            wanted[side].append(NewMove(
                fen, uci, path, note, opening_name=chapter.name or None, opening_eco=chapter.eco
            ))
    for side, moves in wanted.items():
        for done in openings_build.add_moves(connection, user_id, color=side, moves=moves):
            if done["new"]:
                report.added += 1
                report.decisions += done["role"] == openings_build.MINE
                report.edge_ids.append(done["edge_id"])
            else:
                report.already += 1
    return report


__all__ = [
    "MAX_GAMES", "MAX_MOVES", "MAX_PLIES", "Chapter", "ImportProblem", "ImportReport",
    "fetch_study", "guess_color", "import_text", "preview", "read",
]
