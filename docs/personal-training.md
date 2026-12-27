# ChessMax personal training roadmap

The goal is to play a better move the next time the same idea comes up in a real game. Start with one decision, revisit it after a delay, then look for the idea in a different position. Keep the full game, explanation and practice history within reach.

## A routine to try this week

1. **After a game, spend five minutes on one decision.** From Today, paste a PGN and choose your side, or use a recently synced game. Think of two candidate moves and your opponent’s strongest reply before playing. Compare the lines in Debrief. Pick the reason you played the original move.
2. **On the next day, review due cards.** Give each move a fair attempt before asking for the line. In a longer session, follow the current study block in Daily. Finish with one position that has no theme label.
3. **Before playing again, read one cue.** If you rushed, pause after choosing your move and look at the whole board. If you missed a tactic, name the opponent’s checks and captures. Keep the cue short enough to use at the board.
4. **Once a week, check the evidence.** Run Insights with the same account, time class, rated filter and window. Inspect one success and one failure. Pick a single goal for the next week. Stay with a goal when too few comparable games have appeared.

## What this branch changes

| Area | Available now | How to check it |
|---|---|---|
| Today | Resume a started day, retry a recent game, practise due cards or start a plan. A new library offers PGN, account linking and a sample. | On a phone, the three ways to start fit on the first screen. |
| Game lessons | Choose a side, request a quick review and go straight to Debrief. Up to three turning points hide the game move and evaluation during the retry. Show the better line and the opponent’s possible reply when stored. | Answer a move, replay the lines, give a reason and open Practice. The original game stays in the library. |
| King safety | Four sample decisions use two pairs of similar positions. First answers persist. The results page finds immediate mating threats in your own reviewed games. | Compare the bishop on c4 with the bishop still on f1. Check what changes when a back-rank king has a flight square. |
| Memory | Today separates debrief first tries from Practice answers after at least seven days apart. It shows the most recent reason you gave and one corresponding habit. | Retry a missed decision. A later correct answer leaves the first try unchanged. |
| Same idea, new position | A mistake is asked to the end of the line that wins. Remember one after a night and a board you have not seen follows, with the same idea. | Answer a due mistake right. The new board is neither the original nor one you were asked before; miss it and it is in Practice. |
| Engine and review | Search keys include the halfmove clock and available reversible history. Missing human-model scores stay unknown in new summaries. The explainer distinguishes the scoring range from the model range. | A drawn rook ending at halfmove 99 keeps the same evaluation with a cold or warm cache. |
| Game library | Provider IDs remain primary. New pasted records preserve headers and clocks and use a player-specific ID. Known individual game links and exact previous imports can reuse stored games. | Import two games with the same moves and different player names. Both remain in the library. |
| Import | Expand a capped provider response. Save the sync date after review and practice creation. Retry a game that could not be reviewed in the next two syncs, then leave it out. After a restart, make the practice cards that are missing. | A 75-game response takes two fetches. One unreadable game does not hold back the sync date. |
| Grading | Quiet puzzles use the review scale, including the five-point threshold for a good move. Stats read the recorded decision. Tactical puzzles still have explicit solution and mate rules. | With the same engine scores, a move from +8.00 to +6.50 passes and a move from 0.00 to −0.90 fails. |
| Puzzle choice | Use the separate tactical and quiet ratings. Sample matching positions without weighting the gaps between IDs. Skip excludes the current ID. Thin banks offer replays. | Solve all eight demo puzzles. The next one is playable and a recent repeat is unrated. |
| Puzzles follow your mistakes | Up to half of the tactics are chosen by the ideas you missed or allowed in games and in earlier puzzles. The rest stays random. The idea is named after your move, never before. | Miss a few forks, then solve on: forks come up more often, and still among everything else. |
| Does it show in your games? | Stats compares each skill in your reviewed games before your first drill and since, with the number of games, the likely range and your opponents in the same games. It says "Improved" only when luck is an unlikely explanation. | Practise tactics, play at least ten more games with a tactic in them, then open Stats. |
| Practice and openings | Keep removed cards out of Practice across sync, bring them back after a new miss, keep removed repertoire moves in the Openings drill, undo the latest removal, refresh notes without changing recall history and lock keyboard entry during automatic replies. | Edit a note, remove the card, reload and sync. Check the card stays removed. |
| Daily and plans | Preserve started days, refresh untouched drills after a focus edit and retain the source report of an active plan. Check targets only against newly played games. | A repeated report with no new games leaves targets waiting. Changing the routine after completing a day leaves the streak intact. |
| Loading and tests | Load section styles as needed, respect reduced motion on the visitor page and limit optional SciPy skips to the optimizer. | Load Today before Insights. Its styles load when Insights opens. Run calibration tests without SciPy and check that the non-optimizer tests run. |

## How to interpret the numbers

- **First tries** count completed debrief decisions with a recorded attempt over the last 30 days. Showing the solution counts as a miss. Earlier debriefs may have displayed the original move.
- **Delayed recall** counts Practice answers in the last 30 days with at least seven days since the previous answer to that card. This includes all card types, but not puzzles missed in the feed or moves played in games. Answers from before migration 24 count only where their origin is certain. A player can remember an answer without understanding a similar position.
- **King safety in real games** looks at up to ten recent reviewed games before and ten after the first completed set. A position qualifies when passing the turn would allow mate in one and a legal defense exists. Positions in check, invalid boards and games without an exact play time are excluded. A move counts as a success if the opponent has no mate in one after it. Even a successful move can lose material. Open the linked examples to inspect them.
- **Study targets** require at least five reviewed games played after the plan started, outside the baseline, in the latest matching report. Five games are a minimum for displaying a comparison. They give limited evidence, especially for rare skills. A change in opponent strength or time control can change results. A projected rating gain is an estimate.
- **No opportunity** means keep collecting examples. The lesson shows observations and makes no claim that training caused a change.

## What to build next, in order

| Priority | Improvement | Definition of done |
|---|---|---|
| 1 | **Add positions where the same idea fails.** A fresh one where it works already follows a remembered mistake, and the ideas you miss come up more often among the puzzles. | The player cannot tell from the setting whether the idea works. A legal line verifies every explanation. |
| 2 | **Make calculation visible.** Let the player enter a candidate, expected reply and confidence before revealing the line. | Distinguish choosing the wrong plan, missing a reply and misjudging the final position. Offer a shorter line or a harder follow-up based on the answer. |
| 3 | **Check close calls.** Revisit borderline quick-review grades at greater depth. | Mark provisional decisions, explain changed verdicts and update future practice without erasing past answers. Record the analysis version with the decision. |
| 4 | **Tune the routine to the available time.** Add 5, 15 and 30 minute choices for a personal session and a shared recommendation across Today, Daily and Training. | Resume the same next exercise from all three screens. No phase depends on missing games, missing weights or an empty puzzle bank. |
| 5 | **Make openings practical.** Use the first decision after leaving the repertoire and a common response from actual opponents. | Train both the book move and the reason for it. A legal transposition can satisfy the exercise. Test recall at the first later opportunity in a game. |
| 6 | **Train conversions and defense.** Turn missed rook endings and pawn races into playable drills from both sides. | Verify eligible endings with tablebase results and the draw clock. Show the plan and a counterexample. Preserve the original game link. |
| 7 | **Add time-management practice.** Recreate critical positions using the clock and increment from the PGN. | Compare similar decisions within a time control. Leave timing unknown when clock information is missing. Track move quality alongside time saved. |
| 8 | **Expand the real-game scorecard.** Stats has eight skills and tactics by idea. Add standing threats that were stopped, and the openings one by one. | The position decides what counts as a chance, never the move played. Shuffled games claim a change in at most one report in twenty. |
| 9 | **Improve personal-library tools.** Add a removed-card manager, import history, explicit partial retry, lesson notes and a compact weekly export. | Resume an interrupted import without duplication. Restore an older removed card and retain its schedule. Record which games have complete analysis. |
| 10 | **Validate against a larger library.** Benchmark rare position filters, long histories, repeated imports and cold starts. | Record median and slow-case times on the actual device. Verify phone keyboard entry, landscape mode, reduced motion, assistive technology and unreliable connectivity. |

## Existing data

Migration 23 adds fields for attempt results and deliberate card removals. Old attempts retain the historical grading rule. The new lesson history starts empty. Engine keys are versioned, so the first search may take longer. Saved analyses are not automatically rerun. A missing game header or a deleted report can only be recovered from another copy. Sync starts with a 30-day lookback and stops expanding a single request at 1,600 games. If that limit is reached it says so and moves on; run Insights over a longer window for older games. Migration 24 records where each practice answer came from.
