# Today, reminders and mined repertoire

## Today (`server/chooser.py`, `server/today.py`, `frontend/today/`)

The signed-in front page is the only place that says what to do next. It has one card and one button. The exercises stay reachable under "Choose yourself" (`/training`), and nothing there recommends one. The report under Progress still offers an exercise beside an answer, as something to look at, and sends the player to Today for the rest.

### The focus

One skill for two weeks (`chooser.LASTS`). There are five, and every mistake counts for exactly one: `allowed` and `found` (tactics), then `opening`, `quiet` and `endgame` for the mistakes without one.

- **Cost**: points of winning chances lost a game to each, over the last `GAMES` (60) reviewed games. Fewer than `ENOUGH_GAMES` (10) decide nothing; then it is the player's answer to "what do you want to get better at", or `DEFAULT`.
- **Within reach**: how much more often the model of human play finds the player's missed moves 200 points higher (`measure_reach`, in the background, stored on `mistake_puzzles`). It multiplies the cost. Without the model, or with fewer than `ENOUGH_REACH` positions in a skill, `reach_known` is false, only cost counts, and the page says so. **Never tried with the real Maia-3 weights**, only with a made-up model in the tests.
- **About to forget** does not choose the focus. Cards that are due come before new ones in the session.
- The lead over the second skill gets a level from `server/evidence.py`, and the page says "too close to call" when it is.
- A focus nobody has practised for yet is chosen again on every visit, so the two weeks begin with the first answer. The player can change it at any time.

### The session

`today.next_item` decides one question at a time: the last game first (`look`), then focus and mixed so that each gets half of the time. A mixed question never says what it is about.

- **The look back** is the latest waiting game. For somebody who has never practised here it is the last one they lost, however old, and the first sync reviews that game before the others.
- **A lesson** (`lesson`) opens the focus half when there is one for the focus (`lessons.OF_FOCUS`: endgames, quiet positions, openings, own chances): one a day, and every other day in a session shorter than `SHORT` minutes. Like the look back it has its own page (`/session/lesson`) and is closed by going on from it. "Not now" puts it off to the next day.
- **New boards** (`followups.for_skill`) come from the puzzle bank or, for a small one, from the bundled set. Quiet ones need Stockfish.
- **Twins and shown thinking** (`TWIN`, `THINK`; [`training.md`](training.md)) are new boards too, with pages of their own (`/session/twin`, `/session/think`). They take turns with positions to solve in the mixed part (`TURNS`), counted over all days, because a session of 10 minutes has only two questions in that part. In the focus half every other new tactic is a twin. Once `thinking.habit` is clear, new boards come more often and more of them train the step that breaks.
- **New cards** are limited to one a day for every `practice.MINUTES_A_NEW_CARD` minutes, in Practice too. The order is what there is to gain. "Practise ahead" goes past the limit.
- **Time is counted on the page and capped on the server**: `stopwatch` runs only while the view is visible, and one question adds at most `MOST_SECONDS` (180), a look back or a lesson `MOST_LOOK_SECONDS`. Reading the answer counts with its question.
- A day counts when its minutes are full and something was answered. "Five more minutes" adds to the day; it never takes the day back.
- `first_tries` keeps the first answer to every board, from the session and the exercises, with its skill. Nothing reads it yet; it is the "before" for showing later whether practice helped. `pro.findings` or `server/skills.py` would have to judge it.
- Tables: `daily_sessions` (one row a day), `session_items`, `focuses`, `first_tries`. `daily_phase_runs` holds days from before and is not written.

**The day is the player's day.** Only the browser knows the date there, so it sends `YYYY-MM-DD` (`ChessMax.localDay`) and `daily.normalize_day` clamps it to one day around UTC. A test harness must send the same day as the page. `server/daily.py` also has the month and the streak, which forgives one missed day a week; today is not missed until it is over.

Tests: `tests/puzzles/test_today.py`, `test_days_and_repertoire.py`, `tests/browser/today.spec.js`.

### The rule for the next games (`core/rules.py`, `server/rules.py`, `/api/rule`)

One if-then rule at a time. It stays for `LASTS` (20) games, is counted in each, and then gets a result. It is the same one at the end of a session, after a game (Debrief) and on Today (`frontend/today/rule.js`). With fewer than `ENOUGH` (10) dated games there is nothing to compare with; then the advice of the focus, or of the last look back, stands as before.

- **A moment is a fact about the board** (`core.rules.moments`), never about the move played. Otherwise someone who looks first and leaves the bad capture alone gets no credit.
- **There are four rules**, because four moments held up. Mistakes of the matching kind pile up there for both sides of the 300 test games (numbers in `core/rules.py`). A king still in the middle, a quiet position, an even trade and being ahead did not pass. So the focus on openings, quiet positions or endings has no rule of its own and gets the next of the four.
- **Two things are compared with up to `BEFORE` (60) games before the rule**, of one speed, and judged together:
  - *Took their time*: at least the median time of the other moves in that game. Moves short of time and moves without a clock are left out. Of 300 test games, 60 and 20 were drawn and changed on purpose: a player who does it 30 percentage points more often is seen in 77 to 100% of the cases, 20 points in 34 to 85%, depending on the rule. When nothing changed, one of the four possible claims is made in about 5%.
  - *Mistakes there*: a third fewer is seen in only 4 to 18% of the cases after 20 games. About 100 are needed. The page says so.
- **Never say that taking time makes the moves better.** In the test games the hurried moves were not the worse ones. It shows that the rule is used, no more.
- **Judged once**, at the end and not after each game: looking again and again finds a change by chance. "Keep it" adds 20 games.
- `rule_facts` keeps the reading of each game, about 20 ms each, renewed by `stamp` after a new review. Raise `rules.VERSION` when a moment is found differently. `/api/today` only asks for the text, so the main card does not wait for the counting.
- A rule nobody played a game with leaves no trace in `rules`.

Tests: `tests/core/test_rule_moments.py`, `tests/puzzles/test_rules.py`, `tests/browser/today.spec.js`.

## Reminders (`server/reminders.py`, `server/push.py`)

Web Push to each device that allowed it, on the profile page. Two kinds, both off until asked for: the day's session at a chosen time, and a look back 20 minutes to 6 hours after a game, at most twice a day and not between 22:00 and 8:00. The calendar file is still there for anyone without it.

- A thread started with the app asks `reminders.due` every minute, so **reminders need the server running**. For players who want the look back it also fetches new games every 30 minutes (`app.state.sync_user`).
- A reminder is written to `reminders_sent` before it is sent: lost is better than twice.
- **Browsers allow push only on an https address** (or localhost), and an iPhone only once the site is on the Home Screen (iOS 16.4). The page says which of these is missing.
- A device's address comes from the page, so only the browsers' own push services are called (`push.HOSTS`). The site's signing key is made once and kept in `site_keys`; losing it means every device has to allow reminders again.
- Tests put a fake in `push.POST`.

## Mined repertoire (`core/repertoire.py`, `server/repertoire.py`)

What the player's own games say about their openings. It feeds the Openings
section ([`openings.md`](openings.md)):
habits that cost points are listed under Openings → Your games, and its cards are
in the shared practice queue.

**It is mined, not authored.**
Every line is a path the player has actually walked at least `min_node_games`
times, built by replaying the PGNs of their own reviewed games into a move tree;
every recommendation comes from either their own results or an engine move a
stored review already found. No engine runs, and no network.

**Three verdicts for mined moves** (moves saved in the builder have a fourth, `book`) (`classify_move`):

- `fix` — the reviews measured this habit costing ≥ `fix_delta_w` win% a visit
  and the engine's move differs. Play that instead.
- `gap` — the player's most-played move here is under `consistent_share` of
  their games from this position. They have not decided what they play; the
  drill is to pick one. The recommendation is the best *shrunk* score among
  moves that themselves clear `min_node_games` — telling someone to settle on a
  move they played once is another experiment, not a decision.
- `keep` — their move, nothing argues with it, drill it so it is fast.

Order matters: **a measured `fix` beats a `gap`**, because being consistent
about a move that costs you is worse, not better.

**Evidence is optional and arrives as data.** `core/repertoire.py` is pure and
takes a `fen -> PositionEvidence` mapping; `server/repertoire.py:load_evidence`
assembles it from `review_moves` (`detail.fen_before`, `detail.move_uci`,
`detail.top_lines[0]`, and `delta_w` averaged per move). With no reviews every
node is `keep` or `gap` — the correct degradation, not a guess. Positions are
keyed by `fen_key` (board/side/castling/ep, **no clocks**) so a transposition
lands on one node instead of two.

**The branch caps must never hide a measured leak.** `extract_lines` keeps the
tree small (`max_branches`, `min_branch_share`), but `paths_to_fixes` marks
every node on a route to a habit the reviews already priced and follows those
too. Marking the *whole route* is the part that matters — following the costly
move itself achieves nothing when the branch three plies above it was already
pruned, which is what the first version did. Measured on a real 252-game
account: 0 fixes surfaced while 8 repeated habits costing ≥4 win% a visit sat in
the database; path-aware widening surfaces 6 of them as drill cards (e.g. "Bf4
has cost you 12 win% a game across 6 reviewed games"). Widening uses a stricter
bar than the verdict does — `min_node_games` *reviewed* visits, not merely games
played — so one bad game cannot add a branch. That account also places
`fix_delta_w`: across its 85 repeated opening habits the median cost is 0.55
win% and p90 is 3.92, so 4.0 flags the top ~9%.

**Lines are ordered by opening ROI, not frequency.** `load_roi` reads
`pro.openings.roi.rows` from the newest completed `insight_runs`
(`insights_pro.compute_opening_roi`), so the drill and the report agree on which
openings cost most. With no insights run the lines fall back to frequency order.

**The queue is what you get wrong, in the lines that cost most** (`order_cards`):
verdict weight, then whether the card was last answered wrong / never seen /
correct-and-fresh, then ROI, then frequency. Cards are deduplicated by position,
so two lines sharing a prefix drill it once. Every attempt is written to
`repertoire_attempts` (not just the latest) because that history is what a real
spaced-repetition schedule would have to be fitted on.

Every constant in `core/constants/repertoire.json` is a **PLACEHOLDER** chosen
from chess reasoning, not measured, and each carries a `_comment` saying so —
the same convention as `endgame.json`. Routes:
`server/repertoire_api.py:build_repertoire_router` under `/api/repertoire`
(`""`, `/drill`, `/attempt`), all `current_user`-gated. Engine-free tests in
`tests/core/test_repertoire.py` + `tests/puzzles/test_days_and_repertoire.py`.

Games are read through `server/replay.py`, which keeps each parsed PGN: a page over hundreds of games must not parse them again.
