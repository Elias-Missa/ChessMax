# Daily check-in and mined repertoire

## Check-in (`server/daily.py`, `frontend/daily/`)

Tab `/daily`. Timed phases in a fixed order — **opening repertoire → puzzles →
forced lines → Endgame Arena → won endgames on the clock → hold a level position → puzzles from your games →
one loss, reviewed** — plus a monthly calendar and a streak. Forced lines,
the clock and holding a level position are not in the usual day (`Phase.usual`).

**It is a conductor, not another trainer.** The phases hand off to modes that
already exist; `server/daily.py` owns only what those modes cannot answer —
which phase you are on, how long you have been in it, and whether today counts.
Each `Phase` carries the route it hands off to and the study-plan block it is
the daily form of, so adding one is one entry in `PHASES` and a row that
`_ensure_phase_rows` backfills onto days that already exist.

**Following a study plan, a day is that plan's next session**
(`study_progress.next_session` → `daily.set_study`): its phases, minutes and
exact drills, stored on `daily_sessions.study`. Finishing the day ticks the
session off in the plan, and undoing a phase takes the tick back. When this
week's sessions are done the day is the usual one again. `PUT /api/daily/source`
switches between the plan and the player's own choice. The plan's rules for the
games themselves ("look at your clock at move 20: have 7:33 left") are on the
page too, the first of each block, under "When you play today"
(`study_progress.rules`).

**Otherwise the player picks the phases and the length** (10, 25 or 45 minutes;
`PUT /api/daily/plan`). Either way the choice is copied onto the day. A day may
still change until something is done in it (`daily.untouched`), and never after.

**The target is not a cap.** Nothing stops at it and nothing past it is
discarded. A phase ends when the player says so, but not before `MIN_SECONDS`
(60), and re-entering a finished phase keeps counting.

**The clock lives on `<body>`, not in `#daily-root`.** `frontend/daily/app.js`
appends `#daily-hud` to the document and runs its tick loop whether or not the
daily app is the active one — that is the only reason the timer survives
navigating to the tab a phase actually happens in. Consequences worth keeping:

- The HUD needs **its own `.hidden` rule** (`#daily-hud.hidden { display: none
  !important }`). A bare `.hidden { display: none }` loses to the `display:
  flex` on `#daily-hud`, the same specificity trap `style.css` documents.
- **Time is flushed, not inferred.** The client counts seconds and posts deltas
  (`/heartbeat`, every 15 s, plus `visibilitychange` and a `sendBeacon` on
  `pagehide`); the server never derives elapsed time from timestamps. So a
  closed laptop costs exactly the seconds it was closed.
- **Only a visible tab ticks**, and `daily.MAX_HEARTBEAT_SECONDS` (120) caps
  what one jump may add. Without both, "left the tab open overnight" becomes
  eight hours of practice.
- **One phase is active at a time.** `start_phase` drops any other active phase
  to pending — two running clocks would both take heartbeats and the day's
  total would be fiction.

**The day is the player's day.** Only the browser knows the timezone, so the
client sends its local `YYYY-MM-DD` and `daily.normalize_day` clamps it to ±1
day of UTC. These genuinely differ (the local date can be a day behind UTC), so
anything that touches a session — including test harnesses — must send the same
local day the page does or it will read a different session.

**A day counts when every phase in its plan is `done`.** `skipped` does not
count, and `reopen` undoes a verdict without discarding the time. A streak
forgives one missed day a week, and today is not missed until it is over.
Which phase is running is stored apart from the phase's verdict, so going back
to a finished one does not undo the day.

**The review phase's game is picked once** and stored on the phase row
(`daily_phase_runs.payload`), so re-entering the phase or reloading reopens the
same game rather than rolling again. `pick_loss` prefers a loss whose review
actually scored a move — the phase promises "opened at the move it turned", and
`_worst_miss` is what supplies the ply — and prefers a game not shown recently.
Both are **preferences, not filters** (the Endgame Arena rule): a player with
three reviewed losses must not be told there is nothing available. The hand-off
is the review address with its ply, as everywhere else.

State is in SQLite (`daily_sessions` + `daily_phase_runs` in `server/db.py`).
The rollups on the session row are denormalized on purpose: the calendar reads a
month of days at a time and re-counting five phase rows per cell is a join
nobody needs. Routes are built by `server/daily_api.py:build_daily_router` under
`/api/daily` and are `current_user`-gated: `today`, `phase/{key}/start|heartbeat
|finish|reopen`, `plan`, `calendar`. Engine-free tests in
`tests/puzzles/test_daily_checkin.py`.

The signed-in front page (`frontend/today/`) reads the same data.

## Reminders (`server/reminders.py`, `server/push.py`)

Web Push to each device that allowed it, on the profile page. Two kinds, both off until asked for: the check-in at a chosen time, and a look back 20 minutes to 6 hours after a game, at most twice a day and not between 22:00 and 8:00. The calendar file is still there for anyone without it.

- A thread started with the app asks `reminders.due` every minute, so **reminders need the server running**. For players who want the look back it also fetches new games every 30 minutes (`app.state.sync_user`).
- A reminder is written to `reminders_sent` before it is sent: lost is better than twice.
- **Browsers allow push only on an https address** (or localhost), and an iPhone only once the site is on the Home Screen (iOS 16.4). The page says which of these is missing.
- A device's address comes from the page, so only the browsers' own push services are called (`push.HOSTS`). The site's signing key is made once and kept in `site_keys`; losing it means every device has to allow reminders again.
- Tests put a fake in `push.POST`.

## Mined repertoire (`core/repertoire.py`, `server/repertoire.py`)

What the player's own games say about their openings. Phase one of the check-in
is practice in the Openings section ([`openings.md`](openings.md)); this feeds it:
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
`pro.openings.roi.rows` from the newest completed `insight_runs` — the same
ranking `insights_pro.compute_opening_roi` feeds the Insights "what to practise
next" card — so the daily drill and the dashboard can never recommend different
openings. With no insights run the lines fall back to frequency order.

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
`tests/core/test_repertoire.py` + `tests/puzzles/test_daily_checkin.py`.

Games are read through `server/replay.py`, which keeps each parsed PGN: a page over hundreds of games must not parse them again.
