"""Rules for the next game whose moment can be seen on the board. Pure rules, no engine.

"Think more carefully" cannot be checked. "When something of yours can be won, ask
what they take after your move" can: whether something could be won is a fact about
the position, whatever was played then. So a rule can be counted in later games.

A moment never depends on the move that was chosen. Otherwise a player who looks
first and then leaves the bad capture alone would get no credit for it.

Which rules are here was measured on 300 rapid games, for each side apart (a bot
rated about 1580, and the people it played). Of the moments tried, these are the ones
in which mistakes of the kind the rule is about pile up on both sides:

==============  ===========  ==========================================  =============
rule            times a game such a mistake there, and elsewhere          share of them
==============  ===========  ==========================================  =============
``threatened``  9, 9         let a tactic through: 3.2 / 1.8, 3.6 / 1.5  42%, 50%
``checked``     7, 6         let a tactic through: 3.8 / 1.7, 3.3 / 1.8  37%, 28%
``free``        4, 4         missed a tactic: 2.3 / 0.4, 2.3 / 0.5       44%, 42%
``check``       6, 7         missed a tactic: 2.1 / 0.4, 1.4 / 0.6       56%, 42%
==============  ===========  ==========================================  =============

The two in the middle columns are per 100 moves. Left out: a king still in the middle,
an even trade, a piece without a guard, a quiet position, being ahead. Mistakes did not
pile up there, or on one side only.
"""

from __future__ import annotations

from dataclasses import dataclass

import chess

_VALUE = {chess.PAWN: 1, chess.KNIGHT: 3, chess.BISHOP: 3, chess.ROOK: 5, chess.QUEEN: 9, chess.KING: 99}


@dataclass(frozen=True)
class Rule:
    name: str
    #: When, and then what. The first half is what ``moments`` looks for.
    text: str
    #: What counts as its moment, in words.
    moment: str
    #: The skill it belongs to, a key of ``server.chooser.AREAS``.
    skill: str


RULES: dict[str, Rule] = {
    "threatened": Rule(
        "What can they take?",
        "When something of yours can be won, ask what they take after your move.",
        "One of your pieces or pawns is attacked, and it has no guard or the attacker is worth less.", "allowed",
    ),
    "checked": Rule(
        "What comes after their check?",
        "When they have a check, look at what comes after it before you move.",
        "They would have a check in which you cannot take the piece that gives it.", "allowed",
    ),
    "check": Rule(
        "What comes after your check?",
        "When you have a check, look at what comes after it before you choose.",
        "You have a check in which they cannot take the piece that gives it.", "found",
    ),
    "free": Rule(
        "Is it really free?",
        "When something of theirs looks free, work out the whole exchange before anything else.",
        "You attack one of their pieces or pawns, and it has no guard or your attacker is worth less. "
        "Taking back does not count.", "found",
    ),
}


def _looks_free(board: chess.Board, move: chess.Move) -> bool:
    taken = board.piece_type_at(move.to_square) or chess.PAWN  # en passant
    taker = board.piece_type_at(move.from_square)
    return _VALUE[taken] > _VALUE[taker] or not board.attackers(not board.turn, move.to_square)


def _has_check(board: chess.Board) -> bool:
    """A check whose piece cannot simply be taken."""

    for move in board.legal_moves:
        if not board.gives_check(move):
            continue
        after = board.copy(stack=False)
        after.push(move)
        if not any(reply.to_square == move.to_square for reply in after.legal_moves):
            return True
    return False


def moments(board: chess.Board, retakes: int | None = None) -> set[str]:
    """The rules whose moment this is, for the side to move.

    ``retakes`` is the square the last move took on, if it did.
    """

    out = set()
    if any(m.to_square != retakes and _looks_free(board, m) for m in board.generate_legal_captures()):
        out.add("free")
    if _has_check(board):
        out.add("check")
    if not board.is_check():
        theirs = board.copy(stack=False)
        theirs.push(chess.Move.null())
        if any(_looks_free(theirs, m) for m in theirs.generate_legal_captures()):
            out.add("threatened")
        if _has_check(theirs):
            out.add("checked")
    return out


__all__ = ["RULES", "Rule", "moments"]
