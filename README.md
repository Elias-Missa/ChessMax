# ChessMax

A chess trainer that works from your own games. It runs on your computer or your
server, as one website.

- **Game Review**: every move graded and explained, with how sharp the position was and how hard the best move was to find. Try your mistakes again, share a review by link, export it as PGN.
- **Today**: one button. It picks the skill that costs you most, spends half of each session on it for two weeks, and starts with your last game. You take one rule into your next games, and it counts how often you kept it.
- **Progress**: a report over your Chess.com or Lichess games. It says what costs you points and how sure that is.
- **Puzzles and training**: tactical and quiet positions mixed without telling you which is which, plus the modes below.
- **Practice**: everything you missed comes back when it is due, a few new ones a day.
- **Openings**: the lines you really play, a builder for the ones you want to play, and what your next opponent usually plays.
- **Duels**: guess the rating or the evaluation, alone or against somebody.

## Start with one decision

From Today, paste a game and choose your side. Try a turning point before seeing your original move. Compare the reply to the recommended line, then record why you chose your move. Today also offers a four-position king safety lesson that works without Stockfish or a puzzle import.

See the [personal training roadmap](docs/personal-training.md) for the practice routine, how progress is measured and the next milestones.

## Training modes

| Mode | Goal |
|------|------|
| **Puzzles** | Tactical and quiet positions, rated separately |
| **Your Mistakes** | Positions from your own games, as puzzles |
| **Twins** | The same tempting move on two boards that differ by one move: on one it wins, on the other it loses. Say which, then prove it |
| **Show Your Thinking** | List the moves you consider, choose one, play the answer you expect, say how sure you are. It shows which step breaks |
| **Lessons** | Pawn structures for both sides, attacks on the king, tactics, endings, and what each opening leads to, first those that fit your openings. Each has a test before and after, and a drill |
| **Endgame Arena** | Convert a win, hold a draw or save a loss against a human-like opponent |
| **Forced Lines** | Enter the whole line, both sides, before anything is checked |
| **Eval Hold** | Play several moves without letting the position slip |
| **Defense Gym** | Start worse and hold |
| **Guess** | Estimate the evaluation and how sharp the position is |
| **Play Out** | Play any position to the end |

## Layout

| Path | What |
|------|------|
| `server/` | Web app, database, training modes, reviews, Insights |
| `core/` | Chess rules and maths shared by everything |
| `chess_vol/` | Volatility: how much hangs on finding the right move |
| `pipeline/` | Puzzle import and game download |
| `scripts/` | Generators and repair tools |
| `frontend/` | The website |
| `tests/` | Python and browser tests |
| `data/` | Your database, engines and weights (not in git) |

Working on the code? Start with [`CLAUDE.md`](CLAUDE.md) and [`docs/guide/`](docs/guide/).

## Setup

```powershell
pip install -r requirements.lock   # exact versions that were tested
npm install                        # board and rules for the browser
```

Stockfish is required for grading/analysis. Both backends resolve the binary
the same way: `STOCKFISH_PATH` env var, then PATH, then common install
locations (the trainer additionally accepts a binary dropped into `data/`).

Optional (human-like playouts): lc0 + Maia weights — see env vars below.

## Run

Seed a demo database (first time only):

```powershell
python -m pipeline.seed_demo
```

Check that everything works on this computer, engines and Maia included:

```powershell
python -m scripts.check_setup
```

Start the app (from the repo root):

```powershell
uvicorn server.main:app --host 0.0.0.0 --port 8000
```

Open http://localhost:8000 — the home page, example review and position editor work at once. **Create an account** (email + password) for the rest. Each account keeps its own puzzle rating, attempt history/stats, mined "Your Mistakes" puzzles, saved analyzed games, and openings.

## Accounts

Email + password, hashed with the standard library's `scrypt` (no extra dependencies); the session is an httpOnly cookie. There is no email verification — accounts work immediately (intended for a self-hosted app on a trusted LAN). The **first** account you create adopts any pre-existing history from the original single-user database (rating, attempts, saved games carry over); later signups start fresh. Saved analyzed games (the vol Library) live on the server per account; the first time you log in, games previously stored in your browser are uploaded automatically.

## Environment variables

| Variable | Default | Purpose |
|----------|---------|---------|
| `CHESS_TRAINER_DB` | `data/trainer.db` | Trainer SQLite path |
| `STOCKFISH_PATH` | auto-detect | Stockfish binary (trainer + vol analysis) |
| `CHESS_TRAINER_LC0` | `lc0` (or `data/lc0.exe`) | lc0 binary for Maia playouts |
| `CHESS_TRAINER_MAIA_WEIGHTS_DIR` | `data/maia_weights` | Maia weight files |
| `CHESS_TRAINER_MAIA_NODES` | `1` | Search nodes for Maia; it is meant to play at 1 |
| `CHESS_TRAINER_ENGINES` | half the cores, at most 3 | Stockfish processes for training |
| `CHESS_REVIEW_ENGINES` | half the cores, at most 6 | Stockfish processes for one review, and for the games of a report |

## Tests

```powershell
pytest                  # Python tests
npm run test:browser    # the real pages, in Chromium
```

Engine-dependent tests skip automatically when Stockfish is not installed.

Both run on GitHub for every push.

## Credits

The games in the lessons come from the Lichess broadcasts (CC BY-SA 4.0), and the attack and tactics boards from the Lichess puzzles (CC0). See [`docs/credits.md`](docs/credits.md).

## Not included

- Stockfish, lc0 and the Maia weights: install them yourself. `/api/health` lists what is missing, and the site says so where it matters. Without Maia, a weakened Stockfish plays the opponents, and human-likeness scores stay empty.
- Puzzles: `python -m pipeline.seed_demo` adds about 600 and a set of quiet positions, also to a database that is in use. More quiet positions: `pipeline/mine_quiet.py`. For the full Lichess set see `pipeline/download_data.py` and `pipeline/import_puzzles.py`.

## On a phone

The phone needs nothing installed for the chess: Stockfish and Maia run on the computer that runs the site. That computer has to be on.

- **Same Wi-Fi**: open `http://<the computer's address>:8000`. Installing the site and reminders need `https`, so they do not work this way.
- **Anywhere, private**: install [Tailscale](https://tailscale.com) on the computer and the phone, sign in to both, and run `tailscale serve --bg 8000` on the computer. It prints an `https` address that only your own devices can open. Then choose "Add to Home Screen" on the phone.

Do not open the port to the internet: see the open points under Accounts in [`docs/platform-review.md`](docs/platform-review.md).
