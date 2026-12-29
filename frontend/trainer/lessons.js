/* Endgame lessons: a short test, the idea, a tournament game, playing it out, the
 * test again on other boards. A session (session.js) opens one with ``item``, and
 * then it leads back into the session. The server keeps the step, so a lesson can
 * be left at any time. */

import {
  api, arrow, chessAt, circle, delay, el, escapeHtml, goTo, isShowing, lastOf, localDay, play, playLine,
  refresh, registerView, REPLY_DELAY_MS, sound, stopwatch, uciOf,
} from "./core.js";

const PARTS = [["before", "Test"], ["idea", "Idea"], ["game", "Game"], ["play", "Play"], ["after", "Test"]];
const SIDE = { white: "White", black: "Black" };
const GOAL = { win: ["wins", "throws the win away"], draw: ["holds the draw", "loses"] };
const watch = stopwatch("lessons");
const s = {
  list: [], run: null, item: null, visit: 0, chess: null, color: "white", lastMove: undefined, shapes: [],
  // What a move on the board means now, and what the main button does.
  move: null, next: null, at: 0, slips: 0, played: [],
};

el("view-lessons").innerHTML = `
  <div class="card mode-header-card">
    <div class="mode-title-row"><h3 id="lesson-name">Endgame lessons</h3><span class="streak-badge hidden" id="lesson-count"></span></div>
    <p class="mode-desc" id="lesson-goal"></p>
    <ol class="lesson-parts hidden" id="lesson-parts">${PARTS.map(([key, name]) => `<li data-part="${key}">${name}</li>`).join("")}</ol>
  </div>
  <div class="card" id="lesson-body">
    <p class="mode-status lesson-text" id="lesson-text" data-status aria-live="polite">Loading…</p>
    <div class="feedback hidden" id="lesson-feedback"></div>
    <div id="lesson-more"></div>
  </div>
  <div class="card hidden" id="lesson-list"><div class="plan-cards" id="lesson-cards"></div></div>`;
const actions = document.createElement("div");
actions.className = "answer-row";
actions.innerHTML = `
  <button type="button" class="btn-primary" data-do="next">Next</button>
  <button type="button" class="btn-secondary" data-do="again">Replay</button>
  <button type="button" class="btn-ghost" data-do="leave">Not now</button>`;
const button = (what) => actions.querySelector(`[data-do=${what}]`);
const text = el("lesson-text");
const feedback = el("lesson-feedback");
const more = el("lesson-more");

function say(words) {
  text.textContent = words;
  if (isShowing("lessons")) el("topbar-tagline").textContent = words;
}

function tell(good, html) {
  feedback.className = html ? `feedback ${good ? "pass" : "fail"}` : "feedback hidden";
  feedback.innerHTML = html || "";
}

/** `next`: [label, what it does] for the main button; `again`: replays the moves. */
function offer(next, again = null) {
  s.next = next && next[1];
  button("next").classList.toggle("hidden", !next);
  if (next) button("next").textContent = next[0];
  s.again = again;
  button("again").classList.toggle("hidden", !again);
  button("leave").classList.toggle("hidden", !s.run || s.run.step === "done");
}

function board(fen, { move = null, shapes = [], lastMove } = {}) {
  Object.assign(s, { chess: chessAt(fen), move, shapes, lastMove });
  refresh();
}

function count(words) {
  el("lesson-count").textContent = words || "";
  el("lesson-count").classList.toggle("hidden", !words);
}

registerView("lessons", {
  tagline: "",
  emptyNote: "",
  actions,
  leave: () => watch.pause(),
  position: () => s.chess && {
    chess: s.chess, orientation: s.color, lastMove: s.lastMove, shapes: s.shapes, movable: s.move ? s.color : null,
  },
  async onMove(uci) {
    const { move } = s;
    if (!move) { refresh(); return; }
    await move(uci);
  },
  async enter(query) {
    s.visit += 1;
    const { visit } = s;
    const key = query.get("lesson");
    s.item = query.get("item");
    s.run = null;
    watch.restart();
    offer(null);
    tell(true, "");
    more.innerHTML = "";
    say("Loading…");
    if (key) {
      const state = await api(`/api/lessons/${encodeURIComponent(key)}/open`, { method: "POST" });
      if (visit === s.visit) show(state);
      return;
    }
    const { lessons } = await api("/api/lessons");
    if (visit === s.visit) choose(lessons);
  },
});

// ── Choosing ─────────────────────────────────────────────────────────────

const score = ({ asked, right }) => `${right} of ${asked}`;

function choose(list) {
  say("Choose a lesson.");
  el("lesson-name").textContent = "Endgame lessons";
  el("lesson-goal").textContent = "Ten endings that decide real games. Each takes about ten minutes, and tests you before and after on boards you have not seen.";
  el("lesson-parts").classList.add("hidden");
  el("lesson-body").classList.add("hidden");
  el("lesson-list").classList.remove("hidden");
  count(`${list.filter((one) => one.done).length} of ${list.length}`);
  el("lesson-cards").innerHTML = list.map((one) => {
    const { later } = one;
    const how = one.begun ? "Begun" : one.done
      ? `${one.after.asked ? `${score(one.before)} before, ${score(one.after)} after` : "Done"}${later.asked ? `, ${score(later)} since` : ""}`
      : one.own ? `Came up in ${one.own} of your games` : "";
    return `<a class="plan-card" href="/training/lessons?lesson=${one.key}" ${one.done ? "data-done" : ""}>
      <strong>${escapeHtml(one.name)}</strong><span>${escapeHtml(one.goal)}</span>
      ${how ? `<span class="hint">${how}</span>` : ""}</a>`;
  }).join("");
  const first = list.find((one) => !one.done) || list[0];
  s.color = first.color;
  board(first.fen);
  offer(null);
}

// ── The steps ────────────────────────────────────────────────────────────

function show(run) {
  const { step, lesson } = run;
  Object.assign(s, { run, color: run.color, at: 0, slips: 0, played: [] });
  el("lesson-list").classList.add("hidden");
  el("lesson-body").classList.remove("hidden");
  el("lesson-name").textContent = lesson.name;
  el("lesson-goal").textContent = lesson.goal;
  el("lesson-parts").classList.remove("hidden");
  const now = PARTS.findIndex(([key]) => key === step);
  [...el("lesson-parts").children].forEach((li, i) => {
    li.classList.toggle("is-done", now < 0 || i < now);
    if (i === now) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
  });
  tell(true, "");
  more.innerHTML = "";
  count("");
  ({ before: test, after: test, idea: read, game: watchGame, play: exercise, done: finish })[step]();
}

const closeStep = (done, slips) => async () => {
  const { visit } = s;
  const state = await api(`/api/lessons/runs/${s.run.run}/step`, { method: "POST", body: { done, slips } });
  if (visit === s.visit) show(state);
};

// ── The two tests ────────────────────────────────────────────────────────

function test() {
  const { question, step } = s.run;
  // From real games, where either side can have the task.
  s.color = chessAt(question.fen).turn() === "w" ? "white" : "black";
  count(`${question.number} of ${question.of}`);
  say(`You are ${SIDE[s.color]}. What do you play?`);
  more.innerHTML = question.number === 1 ? `<p class="hint">${step === "before"
    ? "Three boards before the lesson, to see what you know already. Do not worry if you miss them."
    : "Three new boards with the same task."}</p>` : "";
  board(question.fen, { move: judge });
  offer(null);
}

async function judge(uci) {
  const { visit, run } = s;
  const { fen } = run.question;
  const played = play(s.chess, uci);
  if (!played) { refresh(); return; }
  sound(played);
  Object.assign(s, { move: null, lastMove: lastOf(uci) });
  refresh();
  let r;
  try {
    r = await api(`/api/lessons/runs/${run.run}/answer`, { method: "POST", body: { move: uci } });
  } catch (error) {
    if (visit !== s.visit) return;
    say(error.message);
    board(fen, { move: judge });
    return;
  }
  if (visit !== s.visit) return;
  const [does, fails] = GOAL[r.result];
  if (r.correct) {
    say(`${r.played_san} ${does}.`);
    tell(true, `<p>${r.others ? `${r.others === 1 ? "One other move does" : `${r.others} other moves do`} it too.` : "It is the only move."}</p>`);
  } else {
    say(`${r.played_san} ${fails}${r.stalemate ? ": it is stalemate" : r.reply_san ? `, because of ${r.reply_san}` : ""}. ${r.best_san} (green) ${does}.`);
    board(fen, { shapes: [arrow(r.best_uci, "green"), arrow(uci, "red")] });
    tell(false, `<p>${r.others ? `${r.others === 1 ? "One other move" : `${r.others} other moves`} would do it too.` : "Nothing else does."}</p>`);
  }
  more.innerHTML = "";
  offer([r.state.step === run.step ? "Next board" : "Go on", () => show(r.state)]);
}

// ── The idea ─────────────────────────────────────────────────────────────

/** "1 in 10 threw it away", from real tournament games. */
function howOften({ games, spoiled, side }) {
  if (!games || !spoiled) return "";
  const every = Math.round(games / spoiled);
  return `In ${games.toLocaleString()} tournament games a player had to ${side === "strong" ? "win" : "hold"} an ending like this. ${
    every <= 60 ? `One in ${every} threw it away.` : `${spoiled} threw it away.`}`;
}

function read() {
  const { reading, own, seen } = s.run;
  s.color = s.run.color;
  const step = reading.steps[s.at];
  const last = s.at === reading.steps.length - 1;
  count(`${s.at + 1} of ${reading.steps.length}`);
  say(step.text);
  tell(true, "");
  const about = [];
  if (s.at === 0) {
    about.push(howOften(seen));
    if (own.length) {
      about.push(`Endings of this kind in your games: ${own.map((g) => (
        `<a href="/game-review?game=${encodeURIComponent(g.game_id)}&ply=${g.ply}">against ${escapeHtml(g.opponent || "?")}</a>${g.score ? ` (${g.score})` : ""}`)).join(", ")}.`);
    }
  }
  more.innerHTML = about.filter(Boolean).map((line) => `<p class="hint">${line}</p>`).join("");
  const go = [last ? "Go on" : "Next", last ? closeStep("idea") : () => { s.at += 1; read(); }];
  const marks = step.marks.map((square) => circle(square, "blue"));
  const rule = () => {
    if (!last) return;
    more.innerHTML = `<p class="session-rule"><span>The rule</span>${escapeHtml(s.run.lesson.rule)}</p>${
      reading.quote ? `<blockquote class="lesson-quote">${escapeHtml(reading.quote)}<cite>J. R. Capablanca, Chess Fundamentals, 1921</cite></blockquote>` : ""}`;
  };
  if (step.ask) {
    let missed = 0;
    offer(null);
    board(step.fen, {
      shapes: marks,
      move: async (uci) => {
        const played = play(s.chess, uci);
        if (!played) { refresh(); return; }
        sound(played);
        if (step.keeps.includes(uci)) {
          Object.assign(s, { move: null, lastMove: lastOf(uci), shapes: [] });
          refresh();
          say(`${played.san}. ${step.after}`); // above the board, where a phone shows it
          rule();
          offer(go);
          return;
        }
        missed += 1;
        say(`Not ${played.san}. ${missed > 1 ? "The green move does it. Play it." : "Try again."}`);
        const { move } = s;
        board(step.fen, { move, shapes: [...marks, arrow(uci, "red"), ...(missed > 1 ? [arrow(step.best, "green")] : [])] });
      },
    });
    return;
  }
  rule();
  const run = async () => {
    const { visit, at } = s;
    const still = () => visit === s.visit && s.at === at && s.run.step === "idea" && isShowing("lessons");
    board(step.fen, { shapes: marks });
    await delay(REPLY_DELAY_MS);
    if (!still()) return;
    await playLine(s.chess, step.moves, { still, onStep: (move) => { s.lastMove = lastOf(uciOf(move)); } });
  };
  offer(go, step.moves.length ? run : null);
  void run();
}

// ── The tournament game ──────────────────────────────────────────────────

const surname = (name) => String(name).split(",")[0];

function watchGame() {
  const { game } = s.run;
  const hero = surname(game.color === "white" ? game.white : game.black);
  const rated = (elo) => (elo ? ` (${elo})` : "");
  s.color = game.color;
  s.good = 0;
  more.innerHTML = `<p class="hint">${escapeHtml(game.white)}${rated(game.white_elo)} against ${escapeHtml(game.black)}${rated(game.black_elo)}, ${game.date.slice(0, 4)}. ${escapeHtml(game.event)}.
    <a href="${escapeHtml(game.url)}" target="_blank" rel="noopener">See the game</a></p>
    <p class="hint">Game from the Lichess broadcasts, <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener">CC BY-SA 4.0</a>.</p>`;
  say(s.run.lesson.key ? game.note : "");
  board(game.fen);
  offer(["Guess the moves", () => void until(0, 0)]);

  /** Play on to decision `n`, from move `from`. */
  async function until(n, from) {
    const { visit } = s;
    const still = () => visit === s.visit && s.run.game === game && isShowing("lessons");
    const ask = game.asks[n];
    offer(null);
    tell(true, "");
    const arrived = await playLine(s.chess, game.moves.slice(from, ask ? ask.at : undefined), {
      still, onStep: (move) => { s.lastMove = lastOf(uciOf(move)); },
    });
    if (!arrived || !still()) return;
    if (!ask) {
      count("");
      say(`${s.good} of ${game.asks.length} moves right. The game ended ${
        { "1-0": "in a win for White", "0-1": "in a win for Black" }[game.result] || "in a draw"}.`);
      offer(["Now you", closeStep("game")]);
      return;
    }
    count(`${n + 1} of ${game.asks.length}`);
    say(`You are ${SIDE[game.color]}. What did ${hero} play?`);
    const fen = s.chess.fen();
    const theirs = game.moves[ask.at];
    s.move = (uci) => {
      const tried = play(s.chess, uci);
      if (!tried) { refresh(); return; }
      sound(tried);
      const good = ask.keeps.includes(uci);
      s.good += good ? 1 : 0;
      board(fen);
      const real = play(s.chess, theirs);
      Object.assign(s, { lastMove: lastOf(theirs), shapes: good ? [] : [arrow(uci, "red")] });
      refresh();
      say(uci === theirs ? `${tried.san} is what ${hero} played.`
        : good ? `${tried.san} is just as good. ${hero} played ${real.san}.`
          : `${tried.san} would have thrown it away. ${hero} played ${real.san}.`);
      tell(good, ask.keeps.length === 1 ? "<p>It was the only move.</p>" : "");
      offer(["Go on", () => void until(n + 1, ask.at + 1)]);
    };
    refresh();
  }
}

// ── Playing it out ───────────────────────────────────────────────────────

function exercise() {
  const { drill } = s.run;
  s.color = s.run.color;
  more.innerHTML = '<p class="hint">A move that throws the result away is taken back, so you can try again.</p>';
  const begin = () => {
    s.played = [];
    say(drill.text);
    tell(true, "");
    count(drill.goal === "hold" ? `0 of ${drill.moves} moves` : "");
    board(drill.fen, { move: attempt });
  };
  const skip = document.createElement("button");
  skip.type = "button";
  skip.className = "btn-ghost";
  skip.textContent = "Skip this part";
  skip.addEventListener("click", act(closeStep("play", null)));
  more.append(skip);
  offer(null, begin);
  button("again").textContent = "Start again";
  begin();

  async function attempt(uci) {
    const { visit } = s;
    const before = s.chess.fen();
    const last = s.lastMove;
    const played = play(s.chess, uci);
    if (!played) { refresh(); return; }
    sound(played);
    Object.assign(s, { move: null, lastMove: lastOf(uci), shapes: [] });
    refresh();
    const moves = [...s.played, uci];
    let r;
    try {
      r = await api(`/api/lessons/runs/${s.run.run}/play`, { method: "POST", body: { moves } });
    } catch (error) {
      if (visit !== s.visit) return;
      tell(false, `<p>${escapeHtml(error.message)}</p>`);
      board(before, { move: attempt, lastMove: last });
      return;
    }
    if (visit !== s.visit) return;
    const judged = r.source === "engine" ? '<p class="hint">Judged by Stockfish, because the exact tables could not be reached.</p>' : "";
    if (r.reply_uci) {
      await delay(REPLY_DELAY_MS);
      if (visit !== s.visit) return;
      const reply = play(s.chess, r.reply_uci);
      if (reply) sound(reply);
      s.lastMove = lastOf(r.reply_uci);
      refresh();
    }
    if (r.status === "slip") {
      s.slips += 1;
      say(`${r.played_san} ${r.now === "draw" ? "lets the win go" : "loses"}${r.reply_san ? `, because of ${r.reply_san}` : ""}.`);
      tell(true, judged);
      offer(["Take it back", () => {
        say(drill.text);
        tell(true, "");
        offer(null, begin);
        board(before, { move: attempt, lastMove: last, shapes: s.slips > 2 ? [arrow(r.best_uci, "green")] : [arrow(uci, "red")] });
      }], begin);
      return;
    }
    s.played = r.reply_uci ? [...moves, r.reply_uci] : moves;
    if (drill.goal === "hold") count(`${Math.min(r.moves, drill.moves)} of ${drill.moves} moves`);
    if (r.status === "drawn") {
      s.slips += 1;
      say("The same position three times, or fifty moves without a pawn move or a capture: a draw. Start again, and look for a way to make progress.");
      offer(null, begin);
      return;
    }
    if (r.status === "done") {
      say(drill.goal === "hold" ? "The draw is yours." : "That is won.");
      tell(true, `<p>${s.slips ? `${s.slips} ${s.slips === 1 ? "move" : "moves"} taken back.` : "Not one slip."}</p>${judged}`);
      more.innerHTML = "";
      offer(["Test yourself again", closeStep("play", s.slips)]);
      return;
    }
    tell(true, judged);
    s.move = attempt;
    refresh();
  }
}

// ── The end ──────────────────────────────────────────────────────────────

function finish() {
  const { before, after, later, lesson } = s.run;
  const weak = after.asked && after.right * 2 < after.asked;
  board(s.chess ? s.chess.fen() : "8/8/8/8/8/8/8/8 w - - 0 1");
  say(!after.asked ? "Lesson done." : after.right > before.right ? "Better than before."
    : after.right === after.asked ? "All right again." : weak ? "Not there yet." : "Lesson done.");
  more.innerHTML = `
    ${after.asked ? `<dl class="lesson-score"><div><dt>Before</dt><dd>${score(before)}</dd></div>
      <div><dt>After</dt><dd>${score(after)}</dd></div>${later.asked ? `<div><dt>Since</dt><dd>${score(later)}</dd></div>` : ""}</dl>` : ""}
    <p class="session-rule"><span>The rule</span>${escapeHtml(lesson.rule)}</p>
    <p class="hint">Three boards say only a little. More of this kind turn up in later sessions, without a word about it, and the result is added here.</p>
    ${weak ? `<button type="button" class="btn-secondary" data-retake>Take it again</button>` : ""}`;
  const retake = more.querySelector("[data-retake]");
  if (retake) retake.addEventListener("click", act(async () => show(await api(`/api/lessons/${lesson.key}/open`, { method: "POST" }))));
  if (s.item) {
    // Closed now, so that a reload does not begin the lesson again.
    const closed = closeItem();
    offer(["Go on with your session", async () => { await closed; goTo("/session"); }]);
  } else {
    offer(["All lessons", () => goTo("/training/lessons")]);
  }
}

/** Tell the session that its lesson is over, or put off, and how long it took. */
async function closeItem() {
  const { item } = s;
  s.item = null;
  history.replaceState({}, "", "/session");
  await api("/api/today/next", {
    method: "POST", body: { day: localDay(), after: Number(item), seconds: watch.seconds() },
  });
}

const act = (work) => async () => {
  try { await work(); } catch (error) { tell(false, `<p>${escapeHtml(error.message)}</p>`); }
};
actions.addEventListener("click", ({ target }) => {
  const { do: what } = target.dataset;
  if (what === "next" && s.next) void act(async () => s.next())();
  if (what === "again" && s.again) void act(async () => s.again())();
  if (what === "leave") {
    void act(async () => {
      if (s.item) { await closeItem(); goTo("/session"); } else goTo("/training/lessons");
    })();
  }
});
