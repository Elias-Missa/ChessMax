# Insights and the study plan

Original specification: [`Insights.md`](../../Insights.md).

## A run

`POST /api/insights` stores an immutable report over a window of one player's games (`server/insights_run.py`); the last 10 are kept, and the numbers of older ones stay for the history view. New games get a quick review; flagged mistakes add up to 5 full reviews. One game that cannot be analysed is skipped and named. `rated_only` leaves unrated games out; it is stored with the run, and reports are only compared with others made the same way. `games_skipped` counts the games of the period that were left out, by reason (`pipeline/ingest.py`). `METRICS_VERSION` (`insights_metrics.py`): raise it when a metric changes, and old reports are measured again when opened, without an engine.

`metrics` is one blob, and every page reads it:

| Part | From | What |
|------|------|------|
| tiers 1-3 | `insights_metrics.py` | the catalogue |
| `pro` | `insights_pro.py` | headline, move quality, critical moments, openings, endings, clock |
| `pro.findings` | `findings.py` + `evidence.py` | what sets this player apart, and how sure that is |
| `narrative` | `insights_narrative.py` | verdict, why you lose, how you win |
| `study_plan` | `study_plan.py` | what to do about it |
| `game_explorer` | `insights_pro.build_game_facts` | one row per game |
| `games_view` | `insights_games.py` | plain facts: repeated positions, missed chances, where the free rating points went |
| `answers` | `insights_answers.py` | the player's questions, each with a straight answer |

## Findings: the one list of claims about the player

**Leaks, strengths, verdict, plan and film all read `pro.findings`.** Do not add a claim about the player anywhere else.

- **Compared with the opponents in the same games**, and scaled by how the rest of the play compares. Everybody is worse in the middlegame than in the opening; that is not a finding.
- **The game is the unit**, not the move: errors come from leaving out one game at a time. The number of checks is corrected for (Benjamini-Hochberg).
- Three levels: `clear`, `maybe`, `early`. Only `clear` is worded as a fact and earns study time. **A player with no habits gets none**: `tests/puzzles/test_findings_noise.py`.
- Trends (`insights_trend.py`) compare new games per game with the earlier ones, and say whether the change is more than normal variation. Whether *practice* reached the games is a different comparison, before and after the first drill: [`training.md`](training.md), "Does it show in your games?".

**Openings are ranked by what practising them returns, not by win rate** (`insights_pro.compute_opening_roi` → `pro.openings.roi`). Win rate alone gets the practice question wrong twice: it promotes a disaster you meet once a season over a line you meet weekly, and it treats 50% against equal opposition as a leak when it is par. So `points_per_100_games = exposure x deficit-below-par x 100 x confidence` — exposure is `n / games`, **par** is the mean Elo expectancy of the opponents actually faced in that line shifted by how the player does in their *other* games (**leave-one-out**, or a repertoire staple that is 60% of the window sets the baseline it is judged against and scores a flat zero), and confidence is `n/(n+4)` so rare lines are shrunk rather than hidden. `roi_score` — the ranking key, a priority and not a quantity — additionally multiplies by `attribution`, which is the opening-phase loss and the in-line accuracy measured against the player's own norms: **a line you score badly in but play accurately is not fixed by studying it**, you lost those games elsewhere.

**`metrics["game_explorer"]` is a contract, not a list view.** It is a per-game fact table (`insights_pro.build_game_facts`) carrying per-phase moves/loss/accuracy, classification counts, critical/quiet splits, scramble counts, castling, rating band and the biggest miss. The dashboard's colour/result/opponent filters **re-aggregate the whole page client-side from these rows** — `test_insights_pro.py::test_game_facts_reaggregate_to_the_server_totals` pins that summing the facts reproduces the server aggregates. Panels whose inputs only exist per move (loss taxonomy, scramble decay, session tilt, steering) carry an "All games" badge instead of silently ignoring the filter.

`build_game_facts` turns `sparkline` to White's side before sampling, because `review_moves.win_prob` belongs to the mover. The browser test compares the page's totals with the server's.

## The questions (`insights_answers.py`, `frontend/insights/answers.js`)

The first page of a report answers twelve questions: what makes me lose, opening or middlegame or endgame, certain openings, tactics, endgames, positions I keep losing, Black or White, sharp or quiet, time, won games, their mistakes, tilt.

- **It measures nothing.** Each answer reads the findings that can settle it and the facts in `games_view`, so it cannot disagree with the pages below it. A new question needs a finding first.
- **Every question is always answered**, also with "not settled yet" or "not enough games". A question left out would read as "no problem there".
- "No" needs the same bar as the story's ruled-out list: the most it could plausibly cost is under `RULED_OUT_COST`, or it is a clear strength. Nothing found is not a "no".
- `worth` is a finding's cost through `rating_difference`, never above the whole. Answers overlap, so worths do not add up, and `note` says so on the page.
- **Clock or chess?** Won games and endgames are split by whether the player got short of time after that point (`findings._clock_split`). When the games with enough time are at par, the finding is `clock_only`: the answer says "when short of time" and the study time goes to the clock block, not to endgames. In one real 165-game report winning positions scored 28% short of time (50 games) and 86% otherwise (66).
- **An opening is judged whole and by line** (`opening_family`, `opening_name`). Chess.com's names have no colon, so the family is read up to "Defense", "Game", "Gambit" and the like. The games outside a family's big lines are called "…, other lines", so a part is never shown as the whole.
- **Did the opening go well?** `after_opening` is the player's chance of winning at the first middlegame move, compared with what the colour starts with (`opening_par`). When it is fine (`opening_fine`), the finding goes to the middlegame block: more opening moves would not help.
- **What does add up is `games_view.free_points`**: the headline's `elo_left_on_board`, shared out over the moves that lost it and cut four ways (part of the game, what went wrong, how you stood, colour). A move is in one part of each cut. "What went wrong" takes the first that fits: short of time, moved too fast, missed a tactic, then the kind of position. These are facts about these games, so they need no level.
- `recurring` lists positions met in three or more games that went badly; of a chain met in the same games only the deepest. Each links to its place in the Openings builder, at the player's last own choice (`choose`), and `study_plan.line_drills` puts the worst two first among the opening drills.
- Short of time means one thing everywhere: under a tenth of the starting time (`core/clocks.low_clock_seconds`).
- **A tactic is read from the stored engine lines, not from its name** (`findings.tactics_of`): a mistake `missed` one when the best line won material or mated, and `allowed` one when the answer did. What the review's second look proved is stored with the move; an older review has only its short first lines. The named tags (fork, pin ...) fire only when beyond doubt, on about 3% of mistakes in one real 165-game report, so they can say which kind but never "no".
- `clock_race` compares both clocks at the same move of the same games. Losses on time come from the game's `Termination`; how many were lost anyway is judged on the final position.
- "Too fast" is under half the player's usual time **in that game** (`findings.is_rushed`), so bullet and rapid can be mixed.

## Words

**A title says what was measured.** Checks on the cost per game (`MoveCheck.rate` is false) also count how often something happens, so doing well there reads "Time trouble costs you less than expected", never "good in time trouble": a player without one move in time trouble is not good at it. Time use is praised only from `SLOWS_DOWN` times as long over sharp moves as over quiet ones.

Verdict, Why, How and the plan may not use the terms in `BANNED_JARGON`; tests check every string. Times of day use the player's time zone (`server/when.py`), and a date without a time has no hour.

## Study plan

Pure over the blob (`server/study_plan.py`); saving and ticking off live in `study_progress.py` (`/api/study-plan`).

- **Three kinds of block.** Facts (your mistakes, your lost games) need no evidence level. Findings need a `clear` one. A `maybe` goes to `watching` with the number of games that would settle it. The **base** (`BASE`: openings, puzzles, endgames) is in every plan with at least `BASE_SHARE` of the week; without a finding it makes no claim about the player and says only what happened.
- **`program` names the exact drill** for every part of every session of every week, taking turns through a block's drills. Openings, puzzles and own mistakes are cut small and spread over the week; endgames and calculation get longer sittings (`CHUNK_MINUTES`).
- **The daily check-in hands the sessions out** (`study_progress.next_session`, [`daily.md`](daily.md)). Finishing the day ticks the session off.
- Hours are a budget: blocks share them by cost, and what does not fit is dropped. **The player has the last word** (`FOCUS`, `users.study_focus`, `PUT /api/study-plan/focus`): each part is off, less, normal or more. It is applied after the split, so a step always changes the hours, and it rebuilds the plan being followed in place, ticks kept. Drills on the clock are off until asked for (`DEFAULT_FOCUS`): their hours go to tactics, the clock rules stay, and no gain is counted for them.

Habits cost no study time. The clock is a study block when the finding is about running short, with endgames played on a clock of about a fifth of the usual starting time (`drill_clock`); moving too fast stays a habit.
- **The gain is a range.** The low end counts only clear findings at their smallest likely cost. Every block names the number it should move, so the next report can check it.
- How much an hour of study returns is an assumption, and the payload says so.
- The active plan keeps its source report through retention. Drills are counted from the records of the training modes. Target checks rebuild metrics from at least five newly played games in a later matching report, excluding games in the original window. Five games are a look, not a proof, so the page says "at the target so far" and sends the question of luck to Stats.
- **The projection is capped twice, and the second cap is the important one.**
  `pro.headline.elo_left_on_board` is the measured pool, converted through
  `insights_pro.rating_difference` (the one FIDE curve in the codebase). But on a
  bad window that pool is enormous — a seeded 24-game window with a blunder in
  most games measured **~200 points** — and no four-week plan delivers that.
  `_pace_ceiling` is a second
  bound: rating points per week a player plausibly absorbs, decaying with rating
  and scaling with committed hours. `limited_by` reports which cap bound, and the
  UI shows the larger pool separately as "on the table long-term". Without it the
  headline number was that full pool in four weeks, which would have discredited
  the whole feature. Per-block gains are the capped total split proportionally, never a sum
  of independently-converted leaks.

**Two new per-game facts feed it** (`server/game_shape.py`, added to
`build_game_facts`): `centre` (`closed`/`semi_open`/`open`, from blocked pawn
pairs on the c–f files at the first middlegame ply) and `endgame_type`
(`pawn`/`minor`/`rook`/`rook_minor`/`queen`/`heavy`, from material at the first
endgame ply). Both replay the stored PGN, both are **heuristics with the rule
written beside them**, and both are `None` — never a guessed default — when the
game never reached that phase or the PGN will not parse. They exist so the plan
can say "you score 30% in rook endings" instead of "work on endgames"; that is
the whole reason they were added.

## Pages (`frontend/insights/`)

The tab opens on one summary with a first action (`app.js`), then the rating left on the board and the questions (`answers.js`). From there: the story (`postmortem.js`), the plan (`studyplan.js`), the film (`cinema.js`, `cinema-film.js`) and the Deep Dive. Each full-screen page returns falsy for an address that is not its own, and closes the others before it locks scrolling. `#insights-root > *` sets `position: relative` with ID weight, so each overlay needs its own `position: fixed` rule with that weight. A run in progress is picked up again after a reload.

- **The Forge** (`#insights-forge`) is what a run looks like *while it computes*: a
  determinate ring, a stage line, a step rail, and a card per analyzed game. It narrates
  **real server phases**, not a fake timeline — `insights_run._set_stage` writes
  `insight_runs.stage` / `stage_detail` / `games_total` at each phase (`fetching` →
  `analyzing` → `measuring` → `practice` → `story` → `complete`) and the GET returns them.
  `progress` alone cannot tell "fetching games" from "computing metrics after the last
  game landed"; both sit at a number the client cannot interpret. Pinned by
  `test_insights_run_records_its_stage`.
- **The film** (`frontend/insights/cinema-film.js`) is a **horizontal strip, not a deck**.
  All panels sit side by side in one flex track that is translated on X, and every
  transform, blur, bar and counter on them is *scrubbed* — written each frame as a
  function of `d`, the panel's signed distance from the frame centre in viewport widths.
  Wheel, trackpad, touch and drag all feed one `target`; `pos` chases it with a
  frame-rate-normalized lerp; autoplay is just a constant velocity added to that same
  `target`, which is why taking the wheel mid-cruise blends instead of cutting.
  `buildPanels()` returns `{ id, chapter, html, hasBoard }` and **every panel guards its
  own inputs** — a 5-game run plays a handful rather than a full film of dashes. It ends on
  the **Atlas**: the practice set as a board gallery, a chapter-replay grid, and the
  hand-offs into the story / Deep Dive / trainers.
- **`cinema-film.js` loads after `cinema.js`** (the `insights` entry of `APPS` in
  `frontend/shell.js`). The film reads `window.__insightsCinemaInternals` when it
  loads. If it is missing nothing fails loudly: play and replay just do nothing.
- **Four numbers decide the feel**, all in `FEEL` at the top of `cinema-film.js`.
  `buildWindow` is the load-bearing one: a panel must be *half* built when it is half a
  screen out, or the midpoint of every transition is two invisible panels and a black
  frame — which is exactly what a slide deck looks like. `lerp` is the smoothness,
  `cruiseSecPerScreen` the pace, `depthFade`/`depthBlur` how much a neighbour recedes.
- **A real scroller (Lenis / ScrollTrigger) was tried and rejected.** Autoplay has to
  blend with user input rather than fight it, and ScrollTrigger's play/reverse semantics
  are the slide-deck behaviour being removed. GSAP is still used for everything else:
  `gsap` + `Observer` (input normalization) + `SplitText` (headline chars) + `DrawSVGPlugin`
  (charts and gauges), vendored under `frontend/vendor/js/gsap/` — all free under GSAP's
  standard licence since 3.13. `cinema-film.js` degrades to a static, readable strip if
  any of them fail to load.
- **`measure()` reads `offsetLeft`/`offsetWidth`, never `vw * width`.** `.pnl` carries
  horizontal padding, so without `box-sizing: border-box` (set explicitly — there is no
  reset on this subtree) each panel is 128px wider than the model thinks, and the strip
  drifts a whole screen out of register by panel ten while still *looking* plausible.
- It reads only `metrics.pro`, `metrics.narrative` and `metrics.game_explorer` — the same
  contract the dashboard and post-mortem read, so the film can never disagree with the
  tables behind it. Route `/insights/:runId/cinema`; the post-mortem's `parsePath` returns
  null for it and closes itself, which is the hand-off.
- `build_game_facts` **normalizes `sparkline` to White** before sampling.
  `review_moves.win_prob` is *mover-relative*, so walking every ply straight out of the
  table alternates perspective and averages to a flat line at 0.5 — which is what the eval
  spine and the trajectory overlay were drawing. `_user_curve` flips the whole curve for a
  Black player and must not be double-corrected.
- **Colour is a verdict, so magnitude bars default to neutral.** `.bar-col i` and
  `.row-fill` are slate unless the panel classes them `is-good`/`is-warn`/`is-bad`. On
  "blunder rate by move number" or "win% given away per move", a taller *green* bar means
  a worse result — five green bars there read as five good ones.
- Three rendering traps worth keeping: a gradient `background-clip: text` on an inline
  `<em>` paints across the *whole headline's* box, so a two-word `<em>` renders half white
  and half green (solid ink + glow instead); `preserveAspectRatio="none"` on a chart SVG
  squashes every `<text>` node into unreadable condensed type; and a CSS `transition` on
  any property the frame loop also writes makes the strip judder, because the two fight.
