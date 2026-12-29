# CLAUDE.md

Guidance for working in this repository. This file holds what every change
needs. **Before changing an area, read its guide:**

| Area | Guide |
|------|-------|
| Game Review, stored reviews, sharing, Human Eval | [`docs/guide/review.md`](docs/guide/review.md) |
| Progress: Insights, findings, drills, the film | [`docs/guide/insights.md`](docs/guide/insights.md) |
| Puzzles, training modes, practice queue, debrief, lessons and drills, middlegame plans, Endgame Arena, duels | [`docs/guide/training.md`](docs/guide/training.md) |
| Today: the focus and the session; reminders, mined repertoire | [`docs/guide/daily.md`](docs/guide/daily.md) |
| Openings: repertoire, practice, import, opponent prep | [`docs/guide/openings.md`](docs/guide/openings.md) |
| Findability, volatility, piece values, Dev tab: what was measured | [`docs/guide/measurement.md`](docs/guide/measurement.md) |
| Home page | [`docs/guide/home.md`](docs/guide/home.md) |

Specifications: [`chess_trainer_spec.md`](chess_trainer_spec.md) (puzzles), [`docs/VOL_README.md`](docs/VOL_README.md) (volatility), [`game-review-2.0-spec.md`](game-review-2.0-spec.md), [`Insights.md`](Insights.md). Where a guide and a specification differ, the guide is newer.

## What this is

One FastAPI app and one page (`frontend/index.html`) that help a player learn from their own games: puzzles and training, game review with volatility and findability, Insights, one session a day with a focus, an opening repertoire, and guessing duels.

`server/main.py:create_app` wires everything: the routes under `/api/*`, the volatility package's router under `/analyze/*`, `frontend/` at `/static`, `node_modules/` at `/vendor`.

## Commands

```powershell
pip install -r requirements.lock          # exact versions; requirements.txt lists what is wanted
npm install                               # chessground + chess.js, served from /vendor

python -m pipeline.seed_demo              # first time: about 600 puzzles and the quiet positions in data/trainer.db
python -m scripts.check_setup             # what works on this computer and what is missing
uvicorn server.main:app --host 0.0.0.0 --port 8000

pytest                                    # everything
pytest tests/puzzles/test_api.py::test_x  # one test
pytest -m integration                     # tests that need Stockfish
npm run test:browser                      # real pages in Chromium
ruff check --select F .                   # what CI checks
```

- Engine tests **skip themselves without Stockfish**, so a green run may have tested no engine. CI installs it.
- After changing `requirements.txt`: `uv pip compile --universal --python-version 3.11 requirements.txt -o requirements.lock`.
- `.github/workflows/tests.yml` runs both suites on every push.
- There is no `pyproject.toml`, so the `chess-vol` command in `docs/VOL_README.md` is not installed. Its Typer app is `chess_vol/cli.py`.

## Rules that hold everywhere

- **Say whose side a score is from.** Engine scores are centipawns from the side to move unless the name says `white`. Change sides only with `core/evaluation.py:to_white` and `to_mover`.
- **Never compare centipawns.** Reason in winning chances (`win_prob_cp`). Losses are in points, 0-100, and the cut-offs live in `core/grading.py` alone.
- **Missing is `null`, never `0`.** No engine, no Maia, no data: say so, do not show a number.
- **A constant nobody measured is a PLACEHOLDER** and says so in the `_comment` beside it in `core/constants/*.json`. A measured one records the number that justifies it.
- **Generated data is regenerated, not edited**: `opera.js`, `sample.json`, `famous.json`, `eval_positions.json`, `structure_games.json`, `idea_positions.json`, `quiet_positions.json`, `elo_games.json`, `lesson_positions.json`, `plan_positions.json`, `attack_positions.json`, `twin_positions.json`, `thinking_positions.json`.
- `core/` has no FastAPI and no route imports. `core/volatility.py` is the implementation; `chess_vol/volatility.py` only re-exports it.
- **Whatever the page says about the player comes from `pro.findings`**, with its level of certainty. Whether a skill changed comes from `server/skills.py`, judged the same way.
- **Only Today says what to do next** (`server/chooser.py`). Other pages may offer an exercise, never a rival recommendation.
- Broad `except` blocks must log. A swallowed error once made the arena play the first legal move every time.

## Engines

- `server/engine.py` is the trainer's Stockfish: a small shared pool. `chess_vol/engine.py` is the review's: always a context manager, one engine reused through a search, and every search starts from a cleared table so a position always scores the same. They resolve paths differently; do not merge them blindly.
- `server/maia.py` runs Maia through lc0 for opponents. `core/human.py` holds the Maia models behind findability and Human Eval (Maia-3, then Maia-2). All are optional.
- **Routes reach engines through `app.state`** (`analyze_fn`, `playout_move_fn`, `reply_fn`, `guess_actuals_fn`, `maia_topk_fn`, `tablebase_fn`) or a module factory (`chess_vol.server.ENGINE_FACTORY`, `POLICY_FACTORY`, `server.piecevalues_api.ENGINE_FACTORY`, `server.opening_cache.FETCH_JSON`, `server.tablebase.FETCH_JSON`). Never call an import directly from a route, or it cannot be tested.
- **Stockfish crashes on an illegal position**, on every retry. Both engines refuse one through `core/positions.py:check_searchable`; a route that takes a FEN calls it too, so the player gets words instead of an error.
- Tests put fakes there. `tests/conftest.py` checks that every fake fits the real function's signature and answer.

## Database

SQLite. `server/db.py:APP_SCHEMA` is what a new database gets; `positions` comes from `pipeline/import_puzzles.py`. **A change to an existing table is also a numbered step at the end of `server/migrations.py`**; never edit an old step. Steps must be harmless on a new database.

- `server/when.py` stores times as UTC text; hours are worked out in the player's time zone when read.
- `server/recovery.py` closes jobs that a restart interrupted.

## Accounts

Email and password (`server/auth.py`), a session cookie, and `server/deps.py:current_user` on every `/api/*` user route. Always filter by that user. Open to everyone: `/analyze/*`, `/api/health`, `/api/shared/{token}`. The first account takes over the old single-user row. `get_singleton_user` is for tests only.

## Frontend

Plain JavaScript, no build step.

- `shell.js` holds the addresses (`ROUTES`) and what each section loads on first visit (`APPS`). **A new address must also be in `server/main.py:spa_routes`**, or a reload gives 404.
- `shared/core.js` publishes `window.ChessMax`: `api`, `escapeHtml`, promotion, typed moves (`moveBox`), notation, preferences, `openReview`, `reviewPgn`. Use it before writing a helper.
- Every page must work at 390 px without sideways scrolling, and every board by keyboard. `tests/browser/everyday.spec.js` checks the width.
- **Every page must work on a phone, upright and on its side**: fields with letters of at least 16 px (Safari zooms in otherwise), nothing to tap under 32 px, a board that fits the screen. `shared/touch.css` does this for all sections, and `tests/browser/phone.spec.js` checks every page; add a new page to its list.
- **Borrowed games and texts are named in `docs/credits.md`** and on the page that shows them.
- `app/sw.js` makes the app installable. It asks the network first and keeps a copy for when there is none; answers from `/api` are never kept. It also shows the reminders.

Styling traps, each paid for once:

- **ID selectors win.** Sections are scoped by ID (`#puzzles-root`, `#insights-root`, `#today-root`), so `#puzzles-root button` beats `.my-button`. Scope the override the same way.
- **`.hidden` loses to a later `display`.** Scope it by ID too, or the element shows on every page.
- A `<button>` cannot contain a `<button>`.
- `fill: none` receives no pointer events; `fill: transparent` does.

## Files

| Path | What |
|------|------|
| `core/` | Rules and maths without a server: evaluation, grading, phases, clocks, coach, findability, Human Eval, volatility, schedule, rating, openings |
| `server/` | Routes (`*_api.py`) and the logic behind them, same name without `_api` |
| `chess_vol/` | Volatility: analysis, engine, command line, the `/analyze` router, calibration drivers |
| `pipeline/` | Puzzle import, quiet-position mining, Chess.com and Lichess download, opening explorer |
| `scripts/` | Generators for bundled data, repair and calibration tools |
| `frontend/` | `shared/`, `trainer/`, `vol/` (Game Review), `insights/`, `today/`, `openings/`, `profile/`, `duels/`, `home/`, `dev/`, `app/` (install), `vendor/` |
| `tests/` | `core/`, `puzzles/` (server), `vol/`, `browser/` (`serve.py` runs the app with a fake explorer and a fake Chess.com) |
| `data/` | Not in git: database, engines, Maia weights |

## Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `CHESS_TRAINER_DB` | `data/trainer.db` | SQLite file |
| `STOCKFISH_PATH` | found automatically | Stockfish binary |
| `CHESS_TRAINER_ENGINES` | half the cores, at most 3 | Stockfish processes for the trainer |
| `CHESS_REVIEW_ENGINES` | half the cores, at most 6 | Stockfish processes for one review, and for the games of a report |
| `LICHESS_API_TOKEN` | none | Sent to the Lichess opening explorer when it asks for one |
| `CHESS_TRAINER_LC0` | `lc0` (or `data/lc0.exe`) | lc0 binary for Maia |
| `CHESS_TRAINER_MAIA_WEIGHTS_DIR` | `data/maia_weights` | Maia weights |
| `CHESS_TRAINER_MAIA_NODES` | `1` | Search nodes; Maia is meant to play at 1 |

## Not included

Stockfish, lc0 and Maia weights are installed by the user; `/api/health` lists what is missing. Sounds are Lichess's `sfx` set; Chess.com's are proprietary and must not be added.
