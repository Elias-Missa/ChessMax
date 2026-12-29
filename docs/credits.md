# Where the borrowed knowledge comes from

| What | Used for | Source and licence |
|------|----------|--------------------|
| Tournament games of the endgame lessons, and the positions of their tests (`core/constants/lesson_positions.json`) | Lessons | [Lichess broadcast database](https://database.lichess.org/#broadcasts), [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/). Changed: cut to the ending, with the results of every move added. This file is shared under the same licence. Each game shown links to its page |
| Tournament games and test positions of the pawn structure lessons, and the share of games in which an opening leads to a structure (`core/constants/plan_positions.json`; a few games in `attack_positions.json`) | Lessons, drills | The same database and licence. Changed: cut to a few moves, with Stockfish's judgement of every move added. `plan_positions.json` is shared under the same licence. The reading names the players and links to the game |
| Boards of the attack, tactics and opening lessons (`core/constants/attack_positions.json`) | Lessons, drills | [Lichess puzzle database](https://database.lichess.org/#puzzles), CC0 (public domain). The reading links to the puzzle |
| Master games to guess in the pawn structure lessons (`core/constants/structure_games.json`) | Lessons, Middlegame Plans | Found with the [Lichess masters explorer](https://lichess.org/api#tag/Opening-Explorer) |
| Quotations in the lessons (`core/constants/lessons.json`) | Lessons | J. R. Capablanca, *Chess Fundamentals*, 1921, [Project Gutenberg](https://www.gutenberg.org/ebooks/33870), public domain in the United States and in countries that protect a work for 70 years after its author's death (1942) |
| Results of endgame positions | Lessons | Computed with the Syzygy tables when the file was made, and asked of the [Lichess tablebase](https://tablebase.lichess.ovh) while an ending is played. The tables themselves are not included |

The text of the lessons is ChessMax's own. A page that shows one of these games has to name the players, the source and the licence; `frontend/trainer/lessons.js` does.
