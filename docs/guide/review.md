# Game Review and stored reviews

## Grading a move

- **One table.** `core/grading.py` holds the cut-offs, in win-probability points: good up to 5, inaccuracy up to 10, mistake up to 20, blunder above. Reviews, Insights, the story and the mistakes trainer all read them there.
- `chess_vol/game_review.py:played_eval` values the played move: the engine's own top move costs nothing, another move is valued by the search of the position it led to. The last move of a game is searched too.
- **Who moved is read from the position**, never from the ply number: a game may start from a set-up position with Black to move.
- Phases come from the board (`core/phases.py`) and never go backwards. Openings and book moves come from the Lichess list (`core/openings.py`, `core/constants/openings.tsv`), by position, so move order does not matter.
- `core/clocks.py` reads the clocks; time spent adds the increment back.
- `server/tactic_tags.py` names a tactic only when the main line plays it out.
- **`GRADING_VERSION`** (`server/reviews.py`) is stored on each review. Raise it when a grading rule or the coach's reading of a line changes: `ensure_graded` then grades old reviews again from stored numbers, without an engine.

## Why a move was a mistake

`core/coach.py` writes the sentence under a move, only from the board and from engine lines. What was measured is in [`measurement.md`](measurement.md).

- **A mistake gets a reason only when its lines prove one** (`reasons`): a mate the engine shows, a piece that falls at once, or a gain that both looks show. The gain has to be worth a third of the loss, and must not be there after the other move too. Everything else reads "Nf3 was better, but not for one short reason."
- **A line is read only at its quiet points** (`core/lines.py`), where nobody is in check and the next move takes nothing. The earliest gain that stays to the end counts. An engine's line stops where its search did, often in the middle of an exchange, so its last position says little.
- **The second look** (`chess_vol/second_look.py`) searches the better move and the answer to the move played once more each, and plays both on to a quiet end. Quick reviews do it at depth 12 for moves that lost 10 points or more, full ones at depth 16 from 5 points.
- An even trade is no gain: what the move played only takes back is left out (`_evens_a_trade`), and a better move that takes back "would win back the knight".
- **The moves shown end where the pieces named have fallen** (`Balance.until`, `proof`), so that the text and the board agree.
- A weak king or a bad piece is never given as a reason. Of the positional signs that were tried, only losing the right to castle passed.
- Without a reason, a full review compares: `detail.positions` holds where both moves lead after equally many moves. A pair is kept only when it is a mistake's worth apart.
- **A tactic is a mate or two pawns' worth** (`MIN_GAIN`). The report, the practice cards and "Is this safe?" count from there, while a reason can be a single pawn. They read `detail.tactics`, which the second look stores, through `findings.tactics_of`.
- An older review gets its second look when the game is opened, or comes up again in a sync or a report (`reviews.add_second_look`). `GET /api/review/{id}` has `lacks_second_look`, and `busy` while a job is still writing to it.

## Storage

`games`, `reviews`, `review_moves`, `position_cache`. A review is quick (`shallow`: depth 10, 3 lines) or `full` (depth 18, 6 lines, findability, Human Eval).

- Provider IDs identify linked games. Without one, use the owner and full PGN with normalized line endings. Exact earlier imports and recognized individual game links can reuse a stored review. Unique per user, game and tier. The `best_reviews` view keeps one per game, full before quick: **count games through that view**, or games with both are counted twice.
- `review_moves.win_prob` is mover-relative (0-1); `detail` holds the lines, evaluations and tags. Per-ply values that nothing adds up live in `detail`, not in columns.
- Findability stores the score and the feature vector. Band, curve and alternate move are rebuilt on read (`reviews_api._findability_detail`), so the JSON stays the one source of the thresholds. A refit recomputes scores without an engine.
- `position_cache` is keyed by position, halfmove clock, available reversible moves, settings **and engine version** (`Engine.version`). An engine that does not say its version is not cached.
- `/analyze/*` (used without an account, and by the browser extension) streams and stores nothing. `server/reviews.py:analyze_and_store` is the stored path. **Both must be fed** when a review gains a field.
- A finished review is returned as it is. New stored fields do not appear on old rows until they are regraded or made again.
- `server/recovery.py` closes jobs that a restart cut off. `server/game_sync.py` brings in new games of linked accounts (`/api/sync`), at most every 3 hours, quick tier. The sync date moves on even when a game cannot be reviewed: that game waits in `sync_failures` and is tried in the next two syncs. A sync cut off by a restart is `interrupted`, so that the next one also makes the missing practice cards.

`opening_name` and `eco_code` (`server/reviews.py`) read what each site sends: Lichess has `[Opening]`; Chess.com has `[ECOUrl]`, and puts the opening's *address* in its API `eco` field, so the code must come from the PGN. `python -m scripts.backfill_openings` repairs old rows.

## The page (`frontend/vol/`)

`app.js` is the review, `board.js` the board and bars, `game.js` one shape for every game (stored, streamed or example), `shows.js` what a coach sentence can show, `editor.js`, `library.js`, `chart.js`, `arrows.js`, `explain.js`, `why.js`.

- An open game keeps its address: `/game-review?game=ID&ply=N` (1-based, as stored). Links from other pages use it, or `ChessMax.openReview`.
- A stored quick review is shown at once and replaced by the full one when it arrives. So `game` can change under a click handler: compare `gameId`, not the object.
- `shows.js` plays the moves behind a sentence on the large board, or offers two positions to choose between, in random order. **While `isShowing()`, nothing about the game's own position may be painted**; `select` brings the game back.
- `ChessMax.reviewPgn(pgn)` is the one PGN loader. It honours a `[FEN]` header.
- **The findability panel scores the best move, not the move played.** The panel names that move and the board draws it in the same colour. `#findModeSelect` decides when it shows.
- Findability is `null` when it does not apply (forced or decided positions, quick reviews, no human model). `0` means only an engine finds it.
- Arrows appear only from an inaccuracy on. The second one is the usual move at the player's level; its hover text is a probability, never a findability score. Colours are the CSS variables `--arrow-best` and `--arrow-usual` in `shared/core.css`, which has a second set for colour blindness.
- Retry accepts any move within the "good" limit, and a miss joins the practice queue.
- The two example files, `sample.json` and `famous.json`, are generated by `python -m scripts.generate_review_samples`. Do not edit them.
- Piece values are off by default and ask the engine per position; the newest request wins.

## Sharing

`POST /api/review/{id}/share` makes a read-only link, `DELETE` ends it, `GET /api/shared/{token}` needs no account. The link belongs to the **game** (`shared_games`), because a full review replaces the quick one, and deleting the review ends it. `SHARED_FIELDS` lists what a visitor receives; everything else stays private. `canKeep()` in `app.js` is false for shared games, so nothing is saved from them.

## Human Eval (`core/human_eval.py`)

The same candidate moves, weighted by how likely a player of the mover's own rating is to choose each: `human_wp = sum(p(m) * win_prob(m)) + tail * win_prob(worst known line)`, shown as centipawns.

- **Averaged over winning chances, not centipawns.** A mate is stored as about 2000, so averaging centipawns let a small chance of finding it outvote everything else.
- **The tail matters.** The engine lists a few moves; the rest of the probability sits on moves without a value. Spreading it over the listed ones would pretend players only choose good moves.
- One move deep, not a playout. No model, or too little coverage, gives `null`, and the bar hides.

## Steering advice (`core/vol_advice.py`)

Winning and sharp is bad for you; losing and quiet is bad for you. Read after the move, from the mover's side. It warns only when the move itself changed the sharpness by `swing_volatility`. It needs no human model.
