# ChessMax platform review

Read of the repository at `main`, `e48573b`. What to change so the app improves a player’s next game, and can show that it did.

| | |
|---|---|
| Training modes already | 12 |
| Stored on a mistake card | 1 move |
| Findability holdout \|r\| | 0.38 |
| `/analyze` without an account | Open |

Source: ChessMax repository, commit `e48573b`. The running app, the puzzle database, and engine timings were not available on this machine.

## Verdict

**What would make this the best platform.** Not more modes. ChessMax already has review, Insights, openings, practice, and a dozen drills. The gap to “greatest” is whether a player’s next real game is better, and whether the app can show that with evidence. Today the loop finds a mistake and asks the same board again. It rarely gives a new position with the same idea, and it rarely checks later games.

### What is already ahead of most trainers

The product is built from the player’s own games, not a generic course. Moves are graded in winning-chance points, not centipawns. A missed move can be judged by whether a human at that rating would find it. Insights only states a habit when a game-level test survives a false-discovery correction, and a player with no habit is supposed to get none. Quiet positions and tactics look the same before the move. Debrief hides the game move until the player has tried, then asks why. Missing values are mostly shown as missing. That honesty is the advantage. Do not trade it for a louder coach.

### The five gaps that matter most

| Gap | What the code does now | Why it blocks the goal |
|---|---|---|
| Practice repeats the board | A game mistake becomes a card with `line = [best_move]` only (`server/practice.py:558`). | Remembering one position is not the same as seeing the idea in the next game. |
| The feed ignores the report | `GET /api/puzzle/next` selects by rating and openings. `selection.py` never reads a theme. | Insights can name a miss. The next rated puzzle is still a random mix. |
| Improvement is barely measured | King safety compares up to 10 games each side and reports counts. Study targets need 5 new games and compare points, with no interval. | A platform that cannot say whether training helped cannot get better itself. |
| The first session is a wall | Puzzles need an account. A new account gets three starts, a default rating of 1500, and empty game-based modes. | Most players never reach the loop the product is built around. |
| This build cannot be opened to the internet | `/analyze/fen` and `/analyze/pgn` need no account and accept depth 40. One account can overwrite another’s stored PGN. | “The world” starts with a host that strangers cannot exhaust or corrupt. |

### How to read the rest

Source was read at commit `e48573b` on `main`. The app was not run: Python, Node, and Stockfish are not installed on this machine, and `data/trainer.db` is not in the repo. Line counts are from tracked files. Claims below were checked against the files named.

## Learning loop

### The loop today

A reviewed game yields mistakes. Each mistake is saved as the same position and the first best move. Practice returns that card on an FSRS-5 schedule whose weights are the published flashcard defaults, graded only as remembered or missed. Debrief asks up to three moments from the last seven days, then maps the player’s reason to one habit and one existing mode. “I didn’t see it” and “I moved too fast” both go to Is this safe?

### Changes that would change learning

| Change | Done when | Already specified? |
|---|---|---|
| After a delayed success, serve a different position with the same idea. Exclude the original, transpositions, and positions already answered. | A card’s next review is not always the identical FEN. | Yes — personal-training roadmap, item 1. |
| Keep the full solution line on a mistake card, and ask for the opponent’s reply before showing it. | A multi-move miss is practised as a line, not one move. | Partly. Forced Lines exists; mistake cards do not use the stored line. |
| Bias the rated feed toward themes the player actually misses, and keep some unlabelled mixed puzzles. | A clear finding about forks changes what `/api/puzzle/next` deals. | No. Theme practice is a separate, unrated, tactical-only set. |
| Use the debrief reason, and the clock when the PGN has one, to choose the next exercise. | Rushing and not seeing do not get the same next card. | No. Reasons pick a habit and a route, not the next item. |
| Record time, hints, and a four-way grade. Cap new cards. Pull a card that keeps failing into a different exercise. | A slow correct answer and a hinted answer are not the same memory. | No. `practice.record` takes remembered, move, and source. |
| One recommended next exercise on Today, Daily, and Training, in 5, 15, or 30 minutes, with a labelled fallback when games or engines are missing. | A player with five minutes is not sent into a menu of twelve modes. | Yes — roadmap items 4 and 9. Daily today offers 10, 25, or 45 minutes. |
| After every training miss, show the same coach sentence and punishing reply that Debrief already shows. | Feedback says what the move allowed, not only the better move. | Partly. `core/coach.py` already writes the sentence for reviews. |

### Skills with no mode

Calculation currently moves the pieces: Forced Lines and the Calculate button both play the line on the board. There is no drill that asks for a line without moving. Opening practice asks for the saved move, not the reason. Clock practice is endgames in the arena, not a middlegame position rebuilt from the PGN clock. Endgame content is six named studies, not a course. A pre-move habit is a sentence after debrief, not an exercise.

### What a new account can do

With the demo seed and Stockfish: the four-position king-safety lesson, middlegame plans from bundled master games, six classic endings, Guess the Eval, and eight demo puzzles. Debrief, Your Mistakes, game-based safety questions, and a study plan stay empty until games are reviewed. A study plan needs at least six analysed games. Without Stockfish, quiet puzzles, reviews, and several modes stop.

## Numbers

**Several player-facing numbers are conventions, not measurements.** The study-plan effort model is marked PLACEHOLDER in `server/study_plan.py`. The film still prints the uncapped pool as “+N rating you left behind”. Findability’s recorded holdout correlation with puzzle rating is 0.38 in `findability.json` and 0.39 in the measurement guide, against a spec bar of 0.7, and it has not been checked on this app’s own game moves.

| Number | Status | What to do before a player acts on it |
|---|---|---|
| Win chance | One logistic, constant `0.00368208`, same for every rating and time control. The live review does not request Stockfish WDL. | Fit or check the curve on stored results by rating and time control, or say it is an engine curve. |
| Grade cut-offs and accuracy | 5 / 10 / 20 win-chance points, and a CAPS2 formula copied from a clone spec. No fit is recorded. | Keep one table, and mark the cuts unvalidated until real games say otherwise. Repeat the quick-versus-full check on stored games, not only generated ones. |
| Findability | Fitted on Lichess puzzles. The review says “At your rating, you'd find this move N% of the time.” Chess.com ratings are passed to Maia-3, which is documented as a Lichess scale. | Run the existing own-games check, word the panel as a model estimate until it passes, and map the rating before asking Maia. |
| Rating left on the board | Most Insights games are quick reviews, so findability is missing and the pool falls back to blunders. The film does not show that basis. | Show the basis, a range, and the assumption next to every rating-point figure. |
| Findings | Game as the unit, jackknife or two-group test, Benjamini–Hochberg, three certainty levels. A missing `delta_w` is read as 0. A report can mix time controls. | Skip null losses and count the skips. Do not run findings on a mixed time-control window. Leave games with no rating out of result checks. |
| Transfer | King safety and study targets compare small samples with no uncertainty. | Show games, opportunities, and an interval. Do not call a target reached from five games. |

### Data already stored and not used to fit anything

`practice_reviews` keeps every answer so the schedule can be refit. `endgame_results` is what the arena constants say would eventually fit them. `dev_labels` records findability verdicts, and the label fitter reads volatility labels only. None of those fits exist yet.

## Product and shipping

### First session

A visitor can solve Morphy’s finish and open an example review. “Train on puzzles” leads to a sign-in wall. After register there is no question about rating, time available, or linking Chess.com or Lichess. Today then offers paste, link, or a sample lesson. The home page still says “Six drills”; Training lists twelve modes.

### Shipping this to other people

| Issue | Evidence | Before a public host |
|---|---|---|
| Open engine work | `/analyze/fen` and `/analyze/pgn` have no account. Depth may be 40, MultiPV 12. `POST /api/vol/play/maia-move` is also open. | Require an account or a short-lived token. Cap size and depth. Put searches on one bounded pool. |
| Stored games are global | `games.game_id` is the primary key. `upsert_game` updates `pgn` on conflict. A caller who does not already own that game can replace the PGN. | Key a game by user, or refuse the update unless the caller already has a review of it. |
| Accounts | Passwords need 6 characters. Login has no rate limit. The cookie is HttpOnly and SameSite=Lax, not Secure. No reset, verification, or account deletion. | Do not open registration until those exist. Stop the first public signup from claiming the old default row. |
| Jobs | Each review starts a thread and up to 6 Stockfish processes. Insights walks up to 300 games on one engine. Nothing caps jobs across users. | One machine-wide engine budget, a queue, a timeout on each search, and a cancel. |
| Health and errors | `/api/health` returns 503 without Stockfish. Game Review calls it through `api()`, which throws on non-OK, then swallows the error. | Show the engine note. Surface the server’s reason when an unsigned review cannot start. |
| Licence | No LICENSE file. Merida pieces are GPLv2+. chessground is GPL-3.0-or-later in the lock file. | Add a project licence and a third-party notice before distributing the app. |

### Boards and phones

Puzzles and openings accept a typed move. The review board does not, except during retry. Chessground has no keyboard square movement. Dialogs do not trap focus. The installed-app start URL is `/daily`, which needs an account. Phone tests cover width, tap size, and landscape, and skip several training routes.

### What not to build first

Do not add another training mode, a chatbot that invents chess explanations, or a rewrite of the frontend. The coach sentences already refuse to guess: they only name what the stored line wins or allows. A language model is useful later only if every sentence is checked against that line. Do not promise a rating gain from the unfitted study model. Do not chase Chess.com’s lesson library before the loop from a player’s own game is proven.

## Build order

Each step is finished only when the check in the last column is true. Later steps depend on the earlier ones.

| Step | Work | Finished when |
|---|---|---|
| 1 | Close the public holes if anyone but you will use the server: auth on `/analyze`, PGN caps, per-user game rows, login limits, Secure cookies behind HTTPS. | A stranger cannot start unbounded engine work or rewrite another account’s PGN. |
| 2 | One engine budget, a job queue, a search timeout, and a visible missing-engine message. | Two reviews and an Insights run cannot open an unbounded number of Stockfish processes. |
| 3 | First session: rating or “I don’t know”, link or paste one game, one next action, a demo set a visitor can play. | A new player reaches one decision from their own game, or a labelled sample, without a menu. |
| 4 | Mistake cards keep the full line. After delayed recall, the next item is a different position with the same idea. | A successful review of a mistake is followed by a position the player has not seen. |
| 5 | The rated feed uses measured misses. Debrief reasons choose the next exercise. | A clear finding changes the next puzzle, and “moved too fast” does not get the same drill as “didn’t see it”. |
| 6 | Transfer checks show opportunities, games, and uncertainty. Null move losses are skipped, not counted as perfect. | The page never says a skill improved from a point estimate on five games. |
| 7 | Validate findability on stored moves. Map Chess.com ratings before Maia. Show the basis of every rating-point claim. | The review no longer states a find-rate as a fact the app has not checked. |
| 8 | Calculation without moving the pieces, the reason for an opening move, and a clock drill from the player’s own middlegame. | Each of those skills has one mode that works from the player’s games or a labelled fallback. |
| 9 | Fit the schedule on `practice_reviews`, the arena on `endgame_results`, and volatility thresholds on real labels. Archive docs that describe the old leak board. | A constant that changes training is either measured or still labelled a placeholder on the page. |
| 10 | Keyboard play on every board, focus in dialogs, a licence, CI on the lock file’s Python, and a type check starting in `core/`. | A keyboard player can finish a review retry and a puzzle, and the repo can be distributed. |

### The test of the platform

Pick one skill, such as mate threats. After a miss, the player gets a new position, not the same board. Two weeks later the app counts how often that threat appeared in real games and how often the player stopped it, with the number of games shown. If that sentence cannot be written, more features will not make this the best improvement platform. If it can, the rest of the plan is how to do the same thing for every skill the report can measure.
