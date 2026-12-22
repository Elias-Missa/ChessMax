# Insights and the study plan

Original specification: [`Insights.md`](../../Insights.md).

## A run

`POST /api/insights` stores an immutable report over a window of one player's games (`server/insights_run.py`); the last 10 are kept, and the numbers of older ones stay for the history view. New games get a quick review; flagged mistakes add up to 5 full reviews. One game that cannot be analysed is skipped and named. `METRICS_VERSION` (`insights_metrics.py`): raise it when a metric changes, and old reports are measured again when opened, without an engine.

`metrics` is one blob, and every page reads it:

| Part | From | What |
|------|------|------|
| tiers 1-3 | `insights_metrics.py` | the catalogue |
| `pro` | `insights_pro.py` | headline, move quality, critical moments, openings, endings, clock |
| `pro.findings` | `findings.py` + `evidence.py` | what sets this player apart, and how sure that is |
| `narrative` | `insights_narrative.py` | verdict, why you lose, how you win |
| `study_plan` | `study_plan.py` | what to do about it |
| `game_explorer` | `insights_pro.build_game_facts` | one row per game |
| games view | `insights_games.py` | plain facts: repeated positions, missed chances |

## Findings: the one list of claims about the player

**Leaks, strengths, verdict, plan and film all read `pro.findings`.** Do not add a claim about the player anywhere else.

- **Compared with the opponents in the same games**, and scaled by how the rest of the play compares. Everybody is worse in the middlegame than in the opening; that is not a finding.
- **The game is the unit**, not the move: errors come from leaving out one game at a time. The number of checks is corrected for (Benjamini-Hochberg).
- Three levels: `clear`, `maybe`, `early`. Only `clear` is worded as a fact and earns study time. **A player with no habits gets none**: `tests/puzzles/test_findings_noise.py`.
- Trends (`insights_trend.py`) compare new games per game with the earlier ones, and say whether the change is more than normal variation.

**Openings are ranked by what practising them returns, not by win rate** (`insights_pro.compute_opening_roi` → `pro.openings.roi`). Win rate alone gets the practice question wrong twice: it promotes a disaster you meet once a season over a line you meet weekly, and it treats 50% against equal opposition as a leak when it is par. So `points_per_100_games = exposure x deficit-below-par x 100 x confidence` — exposure is `n / games`, **par** is the mean Elo expectancy of the opponents actually faced in that line shifted by how the player does in their *other* games (**leave-one-out**, or a repertoire staple that is 60% of the window sets the baseline it is judged against and scores a flat zero), and confidence is `n/(n+4)` so rare lines are shrunk rather than hidden. `roi_score` — the ranking key, a priority and not a quantity — additionally multiplies by `attribution`, which is the opening-phase loss and the in-line accuracy measured against the player's own norms: **a line you score badly in but play accurately is not fixed by studying it**, you lost those games elsewhere.

**`metrics["game_explorer"]` is a contract, not a list view.** It is a per-game fact table (`insights_pro.build_game_facts`) carrying per-phase moves/loss/accuracy, classification counts, critical/quiet splits, scramble counts, castling, rating band and the biggest miss. The dashboard's colour/result/opponent filters **re-aggregate the whole page client-side from these rows** — `test_insights_pro.py::test_game_facts_reaggregate_to_the_server_totals` pins that summing the facts reproduces the server aggregates. Panels whose inputs only exist per move (loss taxonomy, scramble decay, session tilt, steering) carry an "All games" badge instead of silently ignoring the filter.

`build_game_facts` turns `sparkline` to White's side before sampling, because `review_moves.win_prob` belongs to the mover. The browser test compares the page's totals with the server's.

## Words

Verdict, Why, How and the plan may not use the terms in `BANNED_JARGON`; tests check every string. Times of day use the player's time zone (`server/when.py`), and a date without a time has no hour.

## Study plan

Pure over the blob (`server/study_plan.py`); saving and ticking off live in `study_progress.py` (`/api/study-plan`).

- **Two kinds of block.** Facts (your mistakes, your lost games) need no evidence level. Everything else needs a `clear` finding. A `maybe` goes to `watching` with the number of games that would settle it.
- Hours are a budget: blocks share them by cost, and what does not fit is dropped. Habits cost no study time.
- **The gain is a range.** The low end counts only clear findings at their smallest likely cost. Every block names the number it should move, so the next report can check it.
- How much an hour of study returns is an assumption, and the payload says so.
- A followed plan is stored as it was shown. Drills are counted from what the training modes record.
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

The tab opens on one summary with a first action (`app.js`). From there: the story (`postmortem.js`), the plan (`studyplan.js`), the film (`cinema.js`, `cinema-film.js`) and the Deep Dive. Each full-screen page returns falsy for an address that is not its own, and closes the others before it locks scrolling. `#insights-root > *` sets `position: relative` with ID weight, so each overlay needs its own `position: fixed` rule with that weight. A run in progress is picked up again after a reload.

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
