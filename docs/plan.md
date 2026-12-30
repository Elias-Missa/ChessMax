# The plan: from a set of tools to a coach

Written on 28 December 2026. It rests on the code and its guides, a tour of every section with an empty account and a full one, and measurements on 300 rapid games. Those games are from a public Lichess bot rated about 1580 and the people who played it, mostly rated 1460 to 1680. They are not your games, so take the numbers as a first reading and repeat them on your own.

"Points" always means points of winning chances, from 0 to 100.

## In short

ChessMax is good at finding what went wrong. It proves which tactic was missed, compares you with your opponents in the same games, and says how sure it is. The weak part is everything that should happen next:

- It explained only about a third of mistakes. Step 1, which is now built, makes that about half.
- It offers twelve exercises where you need one next step.
- It trains the answer, not the thinking that led to the mistake.
- It cannot yet show that practice worked.

So this plan adds few features. It makes every part of the site serve one loop: **play, look back at three moments, understand why, train that one thing, meet it again on a new board, and see whether it holds in your next games.**

Many apps already promise to analyse your games and build daily drills from them. I found none that looks at how you think before a move, or that shows whether its practice changed your later games. That is where ChessMax can be better than the rest. (I read their descriptions; I did not use them.)

## What a day should feel like

1. You open ChessMax and see one card with one button: "15 minutes. Focus: what your opponent threatens. It cost you 20 points a game last month."
2. Last night's game is already analysed. You replay its three costliest moments and try each one before you are told anything. Three are enough: they hold 53% of what a player loses in a game.
3. About half the time goes to the focus: positions from your own games, then the same idea on new boards, including some where it fails.
4. The rest is older material you are about to forget, and a few positions you have never seen. Those also measure you.
5. You leave with one rule for your next game. After that game, the site tells you whether you kept it.

## What holds it back today

| Problem | What I measured |
|---|---|
| Most mistakes get no reason | 64% of the 846 mistakes and blunders by the human players get only "X was better" |
| The reason often names the wrong pieces | 243 of 492 sentences (49%). Winning a knight for a pawn is called "two pawns" |
| There is no single next step | 7 of 12 exercises were recommended at once, with 120 cards waiting on the first day |
| Time is spread thin | The study plan gives openings 45 minutes a week and the middlegame 60, although it prices openings at 2.4 points a game and the middlegame at 9.6 |
| Nobody looks at the thinking | Players took about 1.5 times their usual time on mistakes and 1.7 times on blunders. Only one in nine was played in under half their usual time, so "slow down" is the wrong advice for most of them |
| Some praise does not hold up | Two of the eight findings marked "clear": "Good in time trouble" for a player with no move in time trouble, and "You spend your time where it matters" for 6 seconds on sharp moves and 6 on quiet ones |
| Progress cannot be seen | The skills page shows one number per skill and no line over time |

I measured this before step 1 was built. Step 1 deals with the first two rows and the sixth.

## The plan, in order

| Step | What you get | Size |
|---|---|---|
| 1. Reasons you can trust | **Built.** A true reason for about half of the mistakes, up from a third | Medium |
| 2. One button | **Built.** The site decides what you do next | Large |
| 3. Train the thinking | **Built.** It finds where your thinking breaks, if one step breaks clearly more often than the others | Medium |
| 4. Training games | **Begun.** The rule that is checked is built. Still open: an opponent that leads you to your weak spot | Medium |
| 5. Show that it works | An honest answer to "did it help?" | Medium |
| 6. Tidy up | A smaller site that others can use safely | Medium |

The sizes are my judgement from reading the code. Each step is useful on its own.

### 1. Reasons you can trust (built)

The practice cards, the puzzle feed and the tactics findings all build on the reason a mistake gets, so this came first. What you get:

- **Every mistake is looked at twice.** A second search plays both lines, the better move and the answer to yours, on to a quiet end. A reason appears only when both looks show it.
- **The sentence names what was won**, such as "a rook for a bishop", and a single pawn counts too.
- **"Show the moves"** plays the proof on the large board.
- **When there is no short reason, the site says so.** It shows you two positions, one after each move, and asks which one you would rather play.
- **The untrue statements are gone**: the two findings in the table above, and the one in "Is This Safe?".

| My target | Result on the same games |
|---|---|
| At least 60% of mistakes have a reason | **Missed.** 47%, up from 35% |
| Fewer than 10% of harmless moves would get one | 3%, down from 8% |
| No sentence names the wrong pieces | All 776 that name a gain match the board. Before, 97 of 128 did not |
| 19 of 20 reasons hold in a deeper search | **Just missed.** 93% of 191, up from 88% |

I chose the rule on these games, which can flatter it. So I also tried it on 60 games it had never seen, from other players and a year older. It did as well there: 50% of 311 mistakes got a reason, 95% of 161 reasons held, and 5% of 199 harmless moves would get one. With Stockfish 17.1 instead of 16, the same games gave 47%, 91% of 173 and 5%.

The 60% was a bad target. Half of the unexplained mistakes lost material once I finished their lines, so I expected two thirds. But many of those lines were not forced. Even a deep search finds lost material or a mate for only about six mistakes in ten, and a rule wide enough for all of them would also "explain" 14% of the harmless moves. I chose fewer reasons that are true.

Of the positional reasons I tried, only one passed the test: losing the right to castle. A weak king, the bishop pair, weak pawns and passive pieces turn up too often on harmless moves as well.

### 2. One button (built)

The home page, the daily check-in, the study plan, the training overview and the puzzle feed each suggested something. Now one card on Today does. What you get:

- **One focus for two weeks.** Your last 60 games decide it: what each of five kinds of mistake costs you a game. The page tells you why, says when it is too close to call, and lets you change it.
- **One session.** It begins with the moves that mattered in your last game. After that, half of the time goes to the focus. The rest is mixed on purpose and never says what it is about.
- **A daily limit for new cards**, one for every five minutes. In a simulation, one new card a day had grown to about six answers a day after two months.
- **Four sections**: Today, Games, Openings, Progress. The exercises, puzzles and duels are under "More".
- **A new account** answers three questions and starts with its own last lost game, which is analysed before the others.
- **Every first try at a new position is stored** with its skill, so that step 5 has a "before".

| My target | Result |
|---|---|
| The first move is two taps from opening the app | Yes: Start, then the piece. A browser test checks it |
| Half of the practice time goes to the focus | 49% over 14 simulated days on the test games, between 46% and 53% each day |
| Only one place says what to do next | Yes. The report still offers an exercise beside some answers |

Three things to know:

- **"Within reach" has not been tried with the real Maia-3**, because I could not download it here. It works with a made-up model in the tests. Until the model has looked at your games, only cost counts, and the page says so.
- On the 300 test games the focus is always what the opponent threatens. For the last 60 games that is clear; in the four sets of 60 before them the lead was too small to be sure.
- The timed check-in and the study-plan schedule are gone from the site. Their stored data is kept, and so is your streak.

### 3. Train the thinking (built)

On some positions you show your thinking before you move. You mark the moves you are considering, play the reply you expect, and say how sure you are. The result shows which part failed. The games alone cannot tell you that:

| What happened | What it means | What you train next |
|---|---|---|
| The best move was not on your list | You did not see it | Finding candidate moves |
| It was on your list and you rejected it | You misjudged it | Calculating one move further |
| You missed the reply | You looked only at your own plan | The opponent's best answer |
| You were sure, and wrong | You stopped too early | A last check before moving |

**Twin positions.** Puzzles teach you that there is always something to find. A twin is almost the same board, after a different last move by the opponent, where the same tempting move fails. One pair from the test games:

- Black has just taken a pawn on e4, with the king on d8. `Nxf7+` forks king and rook and wins.
- Black moved the king to e8 instead. `Nxf7` only loses the knight.

You see one of the two, say whether the move works, and then prove it on the board. "Is This Safe?" already has that screen. I tried this on 345 tactics from the test games: 124 (36%) had such a twin, made from another sensible move the opponent had, and in the middle case falling for it cost 45 points.

*Done when* about 100 of these positions are enough to name your most common failure, and you get more twins right at the first try than when you started.

**Built.** Two exercises, **Twins** and **Show Your Thinking**, both under "More" and both part of the daily session.

- **360 twin pairs** come with the site, made from Lichess puzzles. When Stockfish is there, pairs from your own games come first.
- **390 thinking boards**: a third has a tactic, a third a tempting move that fails, a third neither. You learn which only afterwards. Every move on them is judged beforehand, so this works without an engine.
- **One cause for each mistake**, the first step that broke: the right move was not on your list; you did not expect the answer; you had the right move and chose another. "Sure, and wrong" is shown beside it, because it can happen with each of the three.
- **Once one cause is clear, the session follows it**: more of these boards, more of the kind that trains it, and its rule at the end of the day, until you have enough games for a counted rule (step 4).

| My target | Result |
|---|---|
| About 100 boards name your most common failure | Only for a strong habit. In simulations with 40 to 55 mistakes in 100 boards, a cause behind 60% of them was called clear in 70 to 86% of the cases, one behind 50% in 21 to 31%. With three equal causes the site wrongly called one clear in 1% |
| More twins right at the first try than at the start | Not known yet: only your answers can show it. The page compares your first 30 new pairs with your last 30 and claims a change only when it is clear |
| Twins from your own games | 64 from the 300 test games, about half a second each to find |

Three things to know:

- **From sessions alone, 100 boards take long**: about three months with 25 minutes a day, five weeks with 45. The exercise by itself is quicker.
- What it finds holds for these boards. Whether the same step breaks in your real games has not been tested.
- How often these boards come, and which kind trains which step, are my choices, not measured.

### 4. Training games that aim at your weak spot

- **A full game with a clock** against Maia at your level, starting from your own openings. Today you can play out a position, without a clock.
- **An opponent that knows what you find hard.** It chooses only among moves that players of its level really play, and prefers the ones after which players at your rating most often go wrong in your focus area. Most of the parts exist (`core/human.py`, `core/human_eval.py`, `server/playout.py`). The choosing is new and untested.
- **A pause at a real decision**, where you say what you are considering. The test games had about two such moments each, and players got 28% of them wrong.
- **The three moments**, straight after the game.
- **A rule that is checked (built).** The debrief already gave you a habit for the next game, but nothing looked at it again. Make it a plain if-then rule, such as "When I can capture, I look at the reply first", and count: "It came up 7 times. You got 5 right. Before, it was 3 of 7."

*Done when* your weak kind of position comes up at least twice as often as in your normal games, and every rule gets a result.

**The rule check is built.** You keep one rule for 20 games. Today, the end of a session and the look back after a game all show the same one, with its count so far. After 20 games it gets a result, and you keep it or take the next.

| Rule | How often it came up in the test games |
|---|---|
| When something of yours can be won, ask what they take after your move | 9 times a game |
| When they have a check, look at what comes after it before you move | 6 to 7 |
| When you have a check, look at what comes after it before you choose | 6 to 7 |
| When something of theirs looks free, work out the whole exchange before anything else | 4 |

Three things to know:

- **There are only four rules.** At these moments the matching mistakes really pile up. Others that sounded good did not pass, such as castling in time or a rule for quiet positions.
- **20 games show whether you use the rule, not yet whether it saves points.** Use is seen in your thinking time: if you take your time 30 percentage points more often, the check notices it in 77 to 100% of the cases, depending on the rule. A third fewer mistakes needs about 100 games. The page says which of the two it knows.
- Taking more time is not better in itself. In the test games, quick moves were not the worse ones.

### 5. Show that it works

No single measure is both quick and close to real play, so the site needs three:

| Measure | What it tells you | How much shows a real change (before and after, each) |
|---|---|---|
| First tries at positions you have never seen | Whether the skill grew | 150 tries for 60% to 75% right; 80 for 60% to 80% |
| Points lost in your real games | Whether you play better | 55 games for a third less; 95 for a quarter less |
| One skill in your real games | Whether that skill carried over | About 300 games for a third fewer points lost to tactics you allowed; about 800 for tactics you missed |

With these amounts, a real change shows four times out of five. So first tries give quick feedback, total loss gives the monthly answer, and single skills say "too early" for a long time instead of guessing.

**A fair test on yourself.** Of your three costliest weaknesses, train two and leave the third alone for a month. If only the trained two improve, the training is the likely cause.

*Done when* the site answers "did it help?" for your focus with yes, no or too early, and shows why.

### 6. Tidy up, then let others in

- Merge and remove what the next table lists.
- Give each section its own page file. All of them share one `frontend/index.html` of 2,834 lines now.
- Move the old specifications out of the top folder.
- Before anyone else can sign up, fix these: the analysis addresses work without an account and have no limit; one account can overwrite another's stored copy of the same game; passwords may have six characters; sign-in attempts are not limited; there is no password reset, no way to delete an account, and no licence file.

## What happens to each part

| Today | What it does | Becomes |
|---|---|---|
| Home, Daily, study plan, training overview | Each says what to do next | **Today**, with one session |
| Practice, Your Mistakes, What Are They Threatening? | Three doors to the same positions | One queue inside the session |
| Debrief | The moves that decided your last game, and why you played them | The start of a session |
| Is This Safe? | Judge a move before it is played | Kept. The twins became an exercise of their own (step 3) |
| Forced Lines | Enter a whole line before moving | Kept under "More"; step 3 went another way |
| Eval Hold, Defense Gym, Play Out | Play on from a position | One "Play it out", from positions in your own games |
| Endgame Arena, Middlegame Plans | Practise endings and typical plans | Kept, used when they are the focus. Short lessons (built after step 2) now cover endings, pawn structures, attacks, tactics and the player’s openings |
| Guess Eval | Judge who is better | Dropped from training; the Eval duel does the same |
| Puzzles | Rated positions, aimed at ideas you miss | Kept as the source of new boards |
| Openings | Build, practise and check a repertoire | Kept; each line leads on to the plan for its pawn structure and to a training game |
| Game Review | Every move graded, with sharpness and difficulty | **Games**, opening on the three moments, with all moves one tap away |
| Insights, Stats | A report over many games; skills before and after | **Progress**: the focus, skills over time, then the full report |
| Duels, the film | Guessing games; a story of your report | Under "More" |
| London and Caro-Kann boxes in Puzzles | An old opening filter | Removed |

## What I would not build

- **More exercise types**, beyond the two of step 3. Twelve was already more than a session can use.
- **A chatbot that explains on its own.** In a [recent test](https://arxiv.org/abs/2608.04240), even a leading language model got 22% of its statements about positions wrong when it had no tools. A language model may put into words what the engine has proved, and nothing more.
- **A rewrite of the pages.** They are fast: with 300 games loaded, the data for each page arrived within about half a second.
- **Reasons based on threats or piece values.** I tried both. "The better move makes a threat" fits 8% of the unexplained mistakes and 7% of harmless moves, so it explains nothing. The piece values from the Dev tab gave reasons too noisy to read.

## Later, once the loop works

- **Ask with a move.** You answer "why not this?" by playing it on the board. The site plays the refutation and gives the reason.
- **You then and you now.** A position you failed three months ago comes back unannounced, and your two answers appear side by side.
- **One page a month.** What changed, what did not, and what comes next.

## How sure I am

- The numbers come from one set of rapid games in the quick analysis that reports use. Only those of step 1 were checked on a second set. Your own will differ.
- The targets after "Done when" are my choice. Nobody has measured them.
- Nobody can promise a rate of improvement. The best support I found for this kind of practice is a [study of 44,213 Chess.com players](https://www.psychologicalscience.org/journals/psychological-science/09567976261452568/): over six months, an hour of review, lessons or puzzles went with 3.6 times the rating gain of an hour of play. It observed players and did not assign them, so it shows a link and not a cause.
- I read summaries of the studies, not the full papers.
- Maia-3 could not be loaded where I worked, so "within reach" in step 2 and the opponent in step 4 are untested ideas.
- With step 1 built, all 70 browser tests pass, and so do the Python tests (1,371 passed, 4 skipped).

## Sources

**How people improve**

- Practice compared with play: [Southwick and others 2026](https://www.psychologicalscience.org/journals/psychological-science/09567976261452568/), [summary by the British Psychological Society](https://www.bps.org.uk/research-digest/what-kind-practice-makes-perfect)
- Thinking time in chess: [Russek and others 2025](https://pmc.ncbi.nlm.nih.gov/articles/PMC12553403), [longer thinks go with worse moves](https://www.lmu.de/en/newsroom/news-overview/news/complex-decisions-the-faster-the-better-0a3aafcb.html)
- Mixing kinds of problem: [Brunmair and Richter 2019](https://pubmed.ncbi.nlm.nih.gov/31556629/)
- Recalling instead of rereading, and how far it carries over: [Pan and Rickard 2018](https://sc-pan.github.io/pdf/PR_2018.pdf)
- Explaining to yourself: [Bisra and others 2018](https://doi.org/10.1007/s10648-018-9434-x)
- If-then rules: [Gollwitzer and Sheeran 2006](https://cancercontrol.cancer.gov/brp/research/constructs/goal_intent_attain.pdf); [a later review of a related method](https://pmc.ncbi.nlm.nih.gov/articles/PMC8149892) found a smaller effect

**Other tools**

- [Knightly Chess](https://apps.apple.com/us/app/knightly-chess/id6752311282), [Noctie](https://apps.apple.com/app/id6444289077), [Maia Chess](https://maiachess.com/blog/platform-v1), [DecodeChess](https://decodechess.com/?p=3595), [a comparison by Chessiverse](https://chessiverse.com/compare/best-chess-training-app), [Chess.com's game review](https://www.chess.com/announcements/view/update-game-reviews-coach-now-with-more-in-depth-line-explanation)
