# Puzzles, training modes, practice and duels

## Frontend (`frontend/trainer/`)

`core.js` owns the one board, promotion, typed moves and the calculate button. Each mode is a view with `position()` and `onMove(uci)`: `feed.js`, `practice.js`, `arena.js`, `hold.js`, `guess.js`, `forced.js`, `playout.js`, `safe.js`, `debrief.js`, `plans.js`, `stats.js`, `hub.js`. A new mode registers a view there, and adds an address to `shell.js` and `server/main.py`.

A mode with buttons passes them as `actions`: they stand directly under the board, in reach of a thumb. What it asks goes above the board (`#topbar-tagline`), because on a phone the panel is below the fold.

## Puzzles

- `GET /api/puzzle/next` and `/hint` have the same shape for tactical and quiet positions: **never tell the player which kind it is before the move**. `test_next_puzzle_hides_classification` guards it.
- Tactical: the move is checked against `solution_moves` on the server, step by step. A correct move never calls Stockfish. A different move is checked before it fails: any mate counts, and so does a move that wins just as clearly. Quiet moves use Stockfish and the review cutoffs in winning-chance points. The saved decision drives stats. Only legacy attempts use the previous centipawn threshold.
- `/attempt` answers `continue`, `solved`, `failed` or `graded`. Only the first try is rated.
- Ratings are Glicko-2 (`core/rating.py`), apart for tactics and quiet moves (`server/puzzle_rating.py`). `users.rating` is their certainty-weighted mean and is what the rest of the app reads.
- Mix (`server/selection.py`): half tactical, half quiet; with openings chosen 40/20/40. Each bucket uses its own rating. Prefer positions outside the last 50 attempts. An exhausted bank can offer the least recent eligible one again. The existing 90-day rating window still applies.
- **Part of the tactics follow what the player misses** (`server/focus.py`): at most half (`MOST`), less while little is known, and none without a miss. The rest stays random, so a fork is never a given and an idea nobody has tested still comes up. An idea weighs by its missed and allowed tactics from games plus its missed puzzles, each fading by half in 60 days, times how often it is missed on the first try. It counts puzzles answered without knowing the theme (`rated`), never filtered practice. The rating band is the same, and an idea without a fresh puzzle near the player's level gives a random one. On one real set of mistakes, pieces left to take went from 6% to 20% of the tactics. The three constants are PLACEHOLDERS.
- `/next` never says that a puzzle was chosen for an idea. The result names it (`idea`) and counts the player's mistakes that had it (`idea_in_games`): a count, not a finding.
- `python -m pipeline.seed_demo` adds the 594 bundled puzzles beside the demo positions, so a site without the full import has every idea. They keep their Lichess id and the import skips them.
- `server/position_bank.py` probes exact row IDs for dense selections. Rare filters read stretches of a large bank from random places, and all of it only when those hold too few matches. Small banks sample eligible IDs directly. Never sort the whole table, or read it on every click.

## Practice queue (`server/practice.py`, `core/schedule.py`)

One spaced-repetition queue for missed puzzles, mistakes from games, repertoire moves and flagged positions. A mode adds a card and reports the answer; it does not keep a schedule of its own. The schedule is FSRS-5 with its published weights, not fitted to chess; `practice_reviews` keeps every answer for a refit, and its `source` says where it was given: only `practice` counts as remembering. `muted` is a card the player removed from Practice, until a new miss or a new save; `retired` is a move no longer in the repertoire, and the Openings drill reads that alone. Cards export as text for Anki. "Your Mistakes" is the same queue limited to games.

**A card asks for the whole line that wins, and no more.** `ideas.lesson_line` cuts an engine line where the mate or the material is there and stays. A line that wins nothing asks for one move, because its later moves are rarely the only good ones. So does one that needs more than `MAX_MOVES` (4). In one real set of 123 mistakes, 31 cards got longer. Anything as good as the listed move still ends the card as solved.

## Your own tactics (`server/threats.py`)

Every mistake is in one set: `allowed` (the answer to it won material or mated), `missed` (the best move did) or `other`. The reading is the report's (`findings.tactic_of`), from stored engine lines; a mistake without a stored review is sorted by a short search when its set is opened. `/training/mistakes?tactics=allowed` opens one set.

**An allowed tactic is asked in two steps**: play it for the opponent, then play a move that stops it. Both must be right for the card to count, and `practice_cards.step` is `ASKING` during the first.

- `threat`: it was threatened before the player moved, so the turn is passed over. A search of that position finds the same move. The move played in the game is not shown.
- `allows`: the player's own move made it possible, so that move is shown. This is the usual case: 118 of 175 in one real report, against 45 standing threats and 12 where the player was in check.

A report keeps up to 40 positions of each set (`PRACTICE_SET`).

**An even trade is not a tactic.** `core/coach.py` counts what the previous move took (`taken_by`), so taking back wins nothing. Before that, 18 of 173 "allowed tactics" in one real report were trades.

## Ideas, and a new position after a remembered mistake (`server/ideas.py`, `server/followups.py`)

- `ideas.idea_of` names what a line does (`IDEAS`: a fork, a piece left to take, mate on the back rank and so on). The line has to win material or mate, and the shape has to be on the board; otherwise the answer is `None` and the page names nothing. On 4,224 Lichess puzzles it named 3,686, and 86% of those names were among the puzzle's own themes. In one real set, 52 of 79 missed or allowed tactics got a name.
- `mistake_puzzles.idea` keeps it: the player's own idea in a `missed` tactic, the opponent's in an `allowed` one. `''` means there is none, null that nobody looked yet.
- **When a card from the player's games is answered right after at least 12 hours, a new position with the same idea follows**, at most one a day for each idea. It comes from the puzzle bank, else from `idea_positions.json` (40 for each idea). A Lichess theme only narrows the search: the line has to pass `idea_of`. Boards the player was already asked about are left out, whatever move order led to them.
- After an allowed tactic the new board is seen from the side it happens to (`against`).
- `idea_followups` keeps every one shown, with the result. It is never rated and does not count as remembering. A miss goes into Practice. No page says anything about these results yet; `pro.findings` would have to, with its level of certainty.
- `idea_positions.json` is generated: `python -m scripts.generate_idea_positions --cache some/folder`. Stockfish has to agree that each move asked for is the only good one.

## Does it show in your games? (`server/skills.py`, `/training/stats`)

Each skill in the player's reviewed games, before their first drill of it and since. Drills are counted by `study_progress.ACTIVITY`.

- **The position decides what counts, never the move played.** A tactic counts when the best line wins material or mates and the game was open without it: `_mattered` takes the gain away again and asks whether that costs a mistake's worth. In one real set of 165 games that kept 350 tactics, and 117 of the 121 that were missed. Counting only positions where the second and third move were much worse lost a quarter of the misses.
- **The game is the unit** (`evidence.compare_rates`), one spread is shared by both sides, and all skills of a report are judged together. Only `clear` reads "Improved" or "Got worse". The same 165 games shuffled and cut in two said so in 4% of 400 tries. Beside it stands the likely range, and the size of change that this many games would show at all.
- At least `MIN_GAMES` (10, PLACEHOLDER) games with the skill in them on each side, at most `WINDOW` (150), all of one speed. Fewer are counted and not judged. Single ideas are rare: 31 forks that mattered in those 165 games. They are shown as counts and judged among themselves.
- The opponents' numbers in the same games stand beside it. When both moved, something else did, such as stronger opposition or a deeper review.
- **It never says why a skill changed.** One picked because it looked bad looks better later by luck alone, and the page says that.
- `skill_facts` keeps the reading of each game, about 30 ms each, and `stamp` renews it after a new review. Raise `skills.VERSION` when a skill is read differently. A request reads `READ_AT_ONCE` games, and the page asks until none are left.
- A move whose loss is not known is left out, not counted as perfect.

## Is this safe? (`server/safe_moves.py`)

A move really played in the player's games, by either side: is it safe? `unsafe` is a mistake whose best answer won material or mated, and has to be proved by playing that answer; `safe` cost at most a good move's worth. Moves in between are never asked. Safe ones are chosen where something looks wrong, or the kind of move would give the answer away. Without games, an engine makes questions from the puzzle bank.

## Debrief (`server/debrief.py`)

Up to three moments of a game from the last seven days: find the better move, then say why the other one was played. The reasons are the player's own words, so they are shown as "you said" and never as a finding. Each named reason leads to one habit and one exercise (`ADVICE`), and no two share an exercise. "I didn't see it" leads to the player's own positions of the kind missed there, allowed or missed (`_unseen`), or to the puzzles while there are none. Before an answer, hide the original move and arrows. Afterwards, `punish_uci` shows the game move followed by a legal engine reply where available.

The king safety exercise is in `server/king_safety.py` and `frontend/today/lesson.js`. Keep example IDs stable because first answers are keyed to them. See [the personal training roadmap](../personal-training.md) for the measurement rules.

## Middlegame plans (`core/structures.py`, `server/plans.py`)

- `core/constants/structures.json` has the pawn structures, written for the owner playing White; `{b5}` in a text is turned round when Black owns it. The first match counts, so the list goes from special to general. The plans are general teaching, not measured.
- A game's structure is the one that stood longest in plies 16 to 64, kept in `game_structures`. Raise `plans.VERSION` when the file changes.
- `structure_games.json` is generated (`python -m scripts.generate_structure_games --cache some/folder`): master games won by the side that is learned, with the cost of every legal move at each question. So a guess is judged without an engine.

## Hold modes, Guess, Forced Lines (`server/modes.py`)

Eval Hold and Defense Gym are one state machine. They judge by winning chances (`STRICTNESS`: 15, 10 or 5 points), not centipawns. Forced Lines accepts any line within tolerance. Guess asks for evaluation and sharpness.

## Opponents

`server/opponent.py` is the only place that asks for an opponent's move and unpacks `(move, engine name)`. The arena once treated that pair as a move and played the first legal one on the list. Maia runs at one node and samples its own probabilities (`server/maia.py`). Opponents 1100-1900 are the Maia-1 nets through lc0; 2000-2600 (`MAIA3_RATINGS`) are Maia-3 asked at that Elo, sampled with the same floor. The pages offer 2000 and up only where Maia-3 is installed (`offered_ratings`), because a stand-in there plays less like a person than the 1900 net. Where a model is missing or fails, a weakened Stockfish stands in, and the page says so. The Endgame Arena ladder still uses the Maia-1 nets only.

## Endgame Arena (`core/endgame.py`, `server/endgame.py`)

**The Maia ladder is the whole idea.** The position is bucketed from the *user's* point of view at the start (`core/endgame.py:bucket_for_eval`), and the bucket picks the opponent's strength (`maia_rating_for`): drawn → your own level, **winning → one level up**, **losing → one level down**. Converting a won endgame against someone better is the skill worth drilling; holding a lost one is only a lesson if the draw is actually reachable. Steps are in Maia nets (1100/1300/1500/1700/1900, so one step is 200 Elo) and the ladder **clamps at the ends rather than wrapping** — a 1900 player with a winning position still gets 1900.

**On the clock** (`clock`: 30, 60, 120 or 180 seconds) the player has that time for the whole ending and the opponent has none, as at the end of a real game. The server keeps the time (`clock_left` at `clock_since`) and it runs only while the player is to move; the page shows it, sets it again from every answer, and at zero asks `{id}/flag`, where the server decides. Running out loses, or draws when the opponent could not mate. No takebacks and no best-move arrows then. The record keeps these games apart as well (`summary.clock`).

**The dead zone is discarded, not assigned.** `drawn_cp` (60) and `decided_cp` (200) leave a gap, and `bucket_for_eval` returns `None` inside it. A +90cp endgame is neither a holdable draw nor a conversion exercise, and calling it either teaches the wrong lesson. `max_decided_cp` (900) throws out the trivially won ones at the other end.

**Maia accepts a draw only when it is not winning** (`draw_offer_verdict`, evaluated from *Maia's* side against `draw_accept_max_cp`). That is the rule the mode hangs on: a genuinely held position ends when you claim it, and a position you blundered does not — offering a draw cannot rescue what you threw away, so Maia plays on. `min_plies_before_offer` (6) stops a drawn start being claimed on move one without playing it. The verdict is one of `too_early` / `still_winning` / `held`, each with its own message.

**Positions come about half and half from two corpora, as a target and not a quota** (`server/endgame.py:pick_position`): `candidates_from_own_games` walks `review_moves.detail` from the account's own completed reviews, and `candidates_from_puzzles` filters the imported Lichess set by endgame themes. Whichever side can fill the gap does — a cold account has no reviewed games and gets puzzles; a DB with no puzzle import gets its own games. **Recently-played FENs are a preference, not a filter**: a hard exclusion over the last 40 sessions exhausts a small corpus and answers "No endgame positions available yet", which is what the first version did (`tests/puzzles/test_endgame_arena.py` pins the fallback).

**Two eval conventions meet here and both have to be normalized.** `review_moves.detail` stores the evaluation from the *side to move*, so `candidates_from_own_games` turns it to White and then to the user (`core/evaluation.py:to_white`, `to_mover`). Imported puzzles store **no** evaluation (`best_eval` is 0.0), so `server/position_bank.py:position_eval` measures them before they are dealt. Getting either wrong silently inverts the bucket, which laddered the opponent the wrong way.

`is_endgame` counts pieces (`max_pieces`, both kings included) rather than material alone — a queen still on the board carries middlegame character however few pawns remain, so a queen disqualifies unless almost nothing else is left (`allow_queens_below_pieces`).

**Session state is in SQLite, not memory** (`endgame_sessions` + `endgame_results` in `server/db.py`), stored as an initial FEN plus a UCI move list that is replayed (`_rebuild`) on every request — so a takeback is just truncating the list. Takebacks are **free and unlimited** (it is a learning mode) but are counted and shown on the result, so a game full of them reads honestly; a takeback undoes both the user's move and Maia's reply, walking back to the user's turn.

Engine access goes through `app.state` like the rest of the trainer: `playout_move_fn` (Maia's reply, shared with Play Out), `analyze_fn` (Stockfish, for the draw verdict and the hint), `maia_topk_fn` (the pink "strong at your level" arrow). Routes are built by `server/endgame_api.py:build_endgame_router` under `/api/endgame` and are `current_user`-gated: `start`, `active`, `{id}/move`, `{id}/takeback`, `{id}/draw`, `{id}/resign`, `{id}/flag`, `hint`, `summary`, `{id}/pgn`. Engine-free tests in `tests/core/test_endgame.py` + `tests/puzzles/test_endgame_arena.py`.

**Live analysis reuses the review's two-arrow vocabulary but not its colours.** The `#eg-analysis` toggle (persisted to `localStorage`) draws the Stockfish best move in **green** and Maia's favourite in **pink** — the review's purple means "the move the findability panel scored", and reusing it here would claim a score the arena never computes. When Maia is absent the pink arrow simply never appears, which is the correct degradation rather than an error.

**The post-game hand-off runs through the review tab's own loader.** `{id}/pgn` builds the game with a `[FEN]`/`[SetUp]` header and the arena calls `ChessMax.reviewPgn(pgn)`, the same path as the review button.

Every constant in `core/constants/endgame.json` is a **PLACEHOLDER** chosen from chess reasoning, not measured — the arena's own `endgame_results` table is what would eventually fit them. Each carries a `_comment` saying so, per repo convention.

Named studies (Lucena, opposition and others) are in `core/constants/endgame_studies.json` and can be opened directly.

## Duels (`server/duels.py`, `frontend/duels/duels.js`)

Guess the Elo and Guess the Eval are one module with two configurations (`server/guess_elo.py`, `server/guess_eval.py`): scoring, waiting room, deadlines, solo rounds, daily challenge and record are shared.

- The answer is never sent before the guess. The waiting room is a table, so it survives a restart. After 6 seconds a bot steps in, and those games are counted apart.
- Evaluations are centipawns **from White's side**. The bundled positions are generated by `python -m scripts.generate_eval_positions`, never typed in.
- Games for the Elo duel are Maia self-play: `python -m scripts.generate_elo_games --per-elo 5`.
- `#elo-root` and `#eval-root` are two mounts under the one Duels tab. `/guess-the-elo` and `/guess-the-eval` still work.

## Layout of the feed

`.board` is sized from the window height, so whatever stands above it is measured: `trainer/core.js` publishes `--puzzle-hero-h`.
