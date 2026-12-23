# Openings

The section at `/openings`: an authored repertoire, modelled on how Chessbook works. Research notes and the ranking formula: `docs/chessbook-clone-spec.md`. API: `/api/opening-book/*`, deliberately not `/api/openings`, which is the older selected-openings preference in `server/main.py`.

| Page | Front end (`frontend/openings/`) | Behind it |
|------|------|------|
| Overview | `home.js` | `server/book_report.py`, `core/book_coverage.py`, `server/book_fill.py` |
| Build | `build.js` | `server/openings_build.py`, `core/opening_book.py`, `core/opening_signals.py` |
| Practise | `practice.js` | `server/book_practice.py`, the shared queue in `server/practice.py` |
| Your games | `games.js` | `server/book_games.py`, and `core/repertoire.py` for costly habits |
| Import | `import.js` | `server/opening_import.py` |
| Map | `map.js` | `server/opening_tree_stats.py`, `build_graph` |
| Opponent | `opponent.js` | `server/opponent_prep.py` |

`board.js` holds the board, the shared words and the "Undo" line at the bottom. `app.js` shows one view at a time; a view is `{enter(query), leave()}`. `/daily/repertoire` is the old address and still leads here.

## How complete a repertoire is (`core/book_coverage.py`)

The player picks a goal: be ready for positions that come up once in 25, 50, 100, 200 or 400 games. The search multiplies how often each reply is played at their level, adds up the ways into the same position, and stops where a position is rarer than the goal. A **gap** is a commoner position without an answer, or a line that just ends.

- Completion is how far the average game gets, on a scale of rarity, before it meets a gap: `1 - Σ p·(1 - log(1/p)/log(goal))`. Plain "1 minus the chance of a gap" stayed near zero until the repertoire was almost done, because every game meets some gap in the end. This measure grows with every answer and is 100% only without gaps. `test_every_answer_makes_it_more_complete_until_it_is_finished` pins that.
- Shares come from Lichess at the player's level; where nobody looked a position up, from the player's own games when there are at least `own_games_min`. When more than half of what comes up is unknown the figure is `null`, and the page says so.
- The page asks for missing answers a few at a time (`POST look-up`), so it opens at once.
- `server/opening_settings.py`: the level is the median of the last 20 ratings, with Chess.com moved to the Lichess scale. That table is a PLACEHOLDER, and so is `goal_by_rating`.

## Building

A line can be played out freely and is saved with one button, in one transaction. Removing a move takes along what only that move led to; `edges/delete` returns what went and `restore` puts it back.

The builder asks for each position three times: `engine=off` (statistics, at once), `quick` (depth 12, about half a second), and `full` (depth 18, about four seconds) only when the player stays. **Later answers fill cells in and never move a row**, so a click lands on what was under it. Each depth is kept in `position_cache` and searched once.

**The three dots are the point of the screen** (`core/opening_signals.py`). Each candidate move carries three independent signals: **engine** (Stockfish's top move), **human** (the move the strongest Maia net plays — 1900, the ceiling of the shipped nets), **results** (best score in the Lichess database at the player's own rating band). A move all three light up needs no thought; the interesting rows are where they disagree — an engine move nobody wins with is a line you will not hold, a move that scores well and the engine dislikes is a practical try worth *knowing* is one.

- **Every signal is tri-state and the third state is load-bearing.** `True` lit, `False` unlit, **`None` unknown** — no engine, no Maia weights, no explorer data. `None` is never rendered as `False`: "Stockfish does not like this" and "we never asked Stockfish" are different claims, and conflating them is the one way this display can lie. It would lie on *every row* of a box without Maia. The CSS gives unknown a **dashed** ring, distinct from unlit's solid one; `is-off` and `is-unknown` looking alike is a correctness bug, not a cosmetic one.
- An explorer that answered but whose every row is under `MIN_RESULTS_GAMES` is **known-and-unlit**, not unknown — it told us nothing scores best here. `server/opening_cache.py:lookup` returns a `source` (`cache`/`network`/`unavailable`/`off`) precisely so the two can be told apart; the payload looks identical either way.
- **The explorer reports W/D/L from White regardless of whose move it is.** `results_best` flips for the mover; reading it raw hands Black the move *White* scores best with. Pinned by `test_results_best_flips_perspective_for_black`.

**Ranking follows the spec's §6.1 formula** (`core/constants/opening_book.json`, every weight a PLACEHOLDER carried over verbatim — there is no ground truth for "the right repertoire move" to fit against). Three parts of it are deliberate: popularity is `log(1+n)` **normalized within the position**, because on raw counts move one of the game outranks everything downstream forever; engine quality is a bounded transform of centipawn **loss vs the position's own best**, because near the start every sane move evaluates within a few centipawns and raw eval ranks on search noise; and the obscure penalty has an escape hatch, because a rare move the engine tops is a find rather than an obscurity. **No legal move is ever suppressed** — ranking decides order, never permission (spec §2.3, §10).

**`position_key`, not `fen_key`** (`core/repertoire.py`). chess.js writes the en-passant square after *every* double pawn push; python-chess writes it only when a capture is legal (`fen()` defaults to `en_passant="legal"`). So the browser calls the position after 1.e4 `… b KQkq e3` and the server, pushing the same move, calls it `… b KQkq -`. Keyed on either raw string that is **two nodes**: the explorer cache forks, a node created by the client is a different row from the same node created server-side, and transposition merging silently stops working. `canonical_fen` round-trips through python-chess to drop the unusable square while **preserving a genuinely capturable one** — those positions really do differ and the spec forbids merging them (§6.4). Pinned by `test_a_chess_js_fen_and_a_python_chess_fen_are_one_node`.

**Nothing 503s when a source is missing.** Engine, Maia and explorer each degrade to an unknown dot on their own, and the panel still renders every legal move — refusing to show candidates because a third-party statistics service is unreachable is the wrong trade. `lookup` catches broadly for the same reason: `_default_fetch_json` normalizes its own failures into `ExplorerError`, but an *injected* fetcher makes no such promise.

**Explorer answers are cached by position** (`explorer_cache`, no `user_id` — the answer is a property of the position and the query, like `position_cache`), keyed by corpus + `position_key` + the rating band and speeds, because the same FEN in the masters corpus and in a 1400-1600 blitz corpus are different questions. A warmed position is fully usable **with no network at all**. Answers are asked again after 90 days (`MAX_AGE_DAYS`), and after a failure the site is left alone for a minute (`RETRY_SECONDS`).

**Filling gaps** (`server/book_fill.py`) answers the commonest gap, one per request, so the page can show progress and stop. A move the player already plays is kept when it is within `SOUND_CP` of the best; otherwise the best-ranked sound move is taken. Every step returns its `edge_ids`, which `undo` takes back.

Tree storage: `opening_nodes` + `opening_edges` in `server/db.py`; `child_key` links an edge to the position it reaches. `role` (`mine`/`theirs`) is **derived** from whose move it is, never accepted from the client. Signals are **snapshotted onto the edge** when the move is chosen, because the evidence moves underneath. Chapters that start from a set-up position are extra roots: they are practised and drawn, but left out of the completion figure.

## Practice (`server/book_practice.py`)

A session is a list of lines, not of cards: the fewest lines, near enough, that pass every move wanted now. Moves already known are played for the player. A new move is shown, then asked when the line comes round again; a missed one comes back before the line is over. Only the first answer to a move is recorded, and a hint counts as not remembered.

**A sound alternative counts as a miss only while the repertoire goes on from there**, because the next moves depend on the saved one. Where the line ends it costs nothing.

Cards are the shared practice queue's (`practice_cards`, kind `repertoire`), so Training → Practice shows the same ones.

## Real games (`server/book_games.py`)

`check` finds where each game left the repertoire and who left: `you`, `they` (a reply without an answer) or `end`. A game that comes back by another move order has not left. `count_as_practice` moves the cards of saved moves that came up in new games, once per game (`opening_games_seen`), and never for a game older than the move or its last review.

## Import (`server/opening_import.py`)

Reads PGN with side lines, comments and several chapters, bare lines with or without numbers, titles before a line, figurines, UCI, lines from a FEN, and Lichess study links. `import/preview` saves nothing and says per chapter how many moves are new and where they differ from what is saved. Limits: 40 plies, 6,000 moves, 300 chapters; what cannot be read is counted, never fatal.

Whose repertoire it is: a title that names one side decides for its chapter; then the shape of the tree, because the owner's side has one move where the other has several; then who made the last move. **Roles are derived**, so a paste under the wrong colour would save cleanly and never be practised: a chapter with none of the player's own moves is flagged.

## Openings that cost points (`server/opening_prep.py`)

**Prep suggestions come from the Insights ROI board, and are never re-ranked** (`server/opening_prep.py` → `GET /api/opening-book/prep`). `insights_pro.compute_opening_roi` already answers "what should I work on" in win% lost per 100 games; this is only the bridge from that answer to somewhere to act on it. A second ranking that can disagree with the dashboard is worse than one that can be wrong, so `roi_score` decides the order verbatim.

The ROI row names an *opening*; a prep card has to name a *position*. So the games behind the row (`game_ids` → `games.pgn`) are replayed and their **common prefix** taken — with a super-majority (`PREFIX_SHARE` 0.6), not unanimity, because one odd game otherwise cuts the prefix to nothing and the position before *that* is where one game went strange, not where preparation ran out. The card reports `first_gap_ply`, counting **only the player's own turns**: an unanswered opponent reply is a branch not yet explored, not a hole, and counting it reports a gap at every other ply. A line whose accuracy is already above the player's own norm says so — ROI's attribution term has demoted it, and the copy explains why rather than leaving the ranking mysterious. The `why` text obeys the same no-jargon rule as the narrative tabs.

## Map

**The map is the repertoire as a picture** (`server/opening_tree_stats.py` + `openings_build.build_graph` → `GET /api/opening-book/graph`). Circles are positions, edges are moves, and colour is how the player actually does at that position. Clicking a circle opens that position in the builder, so the picture is a way in rather than only a readout.

`build_graph` is separate from `build_lines` because they want opposite things. The line list duplicates a shared prefix across every line through it — right for text, wrong for a picture, where 1.e4 must be **one** circle with several children. A transposition gives a node two parents, which has no place on a layered layout, so the first parent found keeps the child and the other route is reported in `transpositions` as a hint rather than drawn as a branch.

**Colour is a comparison, not a level**, and three things make it honest:

- **Results are measured against Elo expectancy** for the opponents actually faced, not against 50%. Raw win% paints a whole repertoire red for anyone who plays up — the same mistake the ROI leak board already rejected.
- **Both baselines are leave-one-out.** Without it a line that is most of what you play sets the baseline it is judged against and scores a flat zero, exactly as `compute_opening_roi` documents for openings.
- **Accuracy is compared per ply.** Accuracy falls with depth and a first move is near-perfect for everybody, so measuring a shallow node against an all-depths mean makes the top of every tree glow green for an artefact of depth. Pinned by `test_accuracy_is_compared_at_the_same_ply`.

**Grey is not neutral.** `health` is `null` for a position never reached and renders as a dashed hollow ring; `0.5` means "as usual" and renders as a filled slate dot. Most nodes of a young book are the former, and painting them neutral would claim results that do not exist. Small samples are shrunk toward neutral by `n/(n+6)` rather than hidden, and node *radius* carries sample size — so a confident red reads louder than a tentative one even after shrinkage has muted it.

Accuracy attaches to the node the move was played **from**, so an opponent-to-move node has none and is coloured on results alone. That is correct, not a gap: you played no move there.

Layout traps already paid for: rows need to clear a full-size circle *and* the label above it (at 34px the labels landed on the circles of the row above), and each node carries a transparent hit circle wider than the drawn one — `fill: transparent` receives pointer events where `fill: none` does not, and without it the only target is a disc as small as 7px.

Tests: `tests/core/test_book_coverage.py`, `tests/core/test_opening_*.py`, `tests/puzzles/test_openings_section.py`, `test_opening_builder.py`, `test_opening_prep_import.py`, `test_opening_tree_graph.py`, and `tests/browser/openings.spec.js`. The browser tests' explorer is a stand-in built from the named openings.

## Opponent prep (`server/opponent_prep.py`)

`POST /api/opening-book/opponent {source, name}` reads another player's last 180 days (at most 200 games) and lists what they open with, per colour, and where they score below what the ratings predict. No engine. A line needs 5 games to be called weak, and `clear` is only true when the shortfall is larger than chance would explain; otherwise the page says so. Opening names are grouped as in Insights (`group_opening_names`). Nothing is stored.
