/* Lessons: a short test, the idea, a game, playing it out, the test again on other
 * boards; and drills, one board after another. A session (session.js) opens a lesson
 * with ``item``, and then it leads back into the session. The server keeps the step, so
 * a lesson can be left at any time. */

import {
  api, arrow, chessAt, circle, delay, el, escapeHtml, goTo, isShowing, lastOf, localDay, play, playLine,
  refresh, registerView, REPLY_DELAY_MS, sound, stopwatch, uciOf,
} from "./core.js";

const PARTS = [["before", "Test"], ["idea", "Idea"], ["game", "Game"], ["play", "Play"], ["after", "Test"]];
/** The sections of the list: kind, tab, what it is about. */
const KINDS = [
  ["mine", "For you", "Lessons that fit the openings you play and the pawns you get."],
  ["structure", "Pawn structures", "What to do with the pawns on the board, for both sides. Tournament games show each plan, and Stockfish has checked every board."],
  ["attack", "Attacks", "Ten ways to break open a king, from real games."],
  ["opening", "Openings", "What each opening leads to: its pawns, its attacks, and boards from it to practise."],
  ["theme", "Tactics", "Eleven ideas that win material or save you."],
  ["ending", "Endgames", "Ten endings that decide real games, checked against the exact tables."],
];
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
    <div class="mode-title-row"><h3 id="lesson-name">Lessons</h3><span class="streak-badge hidden" id="lesson-count"></span></div>
    <p class="mode-desc" id="lesson-goal"></p>
    <ol class="lesson-parts hidden" id="lesson-parts">${PARTS.map(([key, name]) => `<li data-part="${key}">${name}</li>`).join("")}</ol>
  </div>
  <div class="card" id="lesson-body">
    <p class="mode-status lesson-text" id="lesson-text" data-status aria-live="polite">Loading…</p>
    <div class="feedback hidden" id="lesson-feedback"></div>
    <div id="lesson-more"></div>
  </div>
  <div class="card hidden" id="lesson-list">
    <div class="lesson-kinds" id="lesson-kinds" role="group" aria-label="Kind of lesson">${KINDS.map(([key, name]) => `<button type="button" class="btn-ghost" data-kind="${key}">${name}</button>`).join("")}</div>
    <p class="hint" id="lesson-about"></p>
    <label class="hidden" id="lesson-search">Find an opening <input type="text" autocomplete="off" placeholder="Caro-Kann"></label>
    <div class="plan-cards" id="lesson-cards"></div>
  </div>`;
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
  button("again").textContent = "Replay";
  button("leave").classList.toggle("hidden", !s.drill && (!s.run || s.run.step === "done"));
  button("leave").textContent = s.drill ? "Stop" : "Not now";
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
  leave: () => { watch.pause(); choosing(false); },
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
    s.drill = null;
    choosing(false);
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
    if (query.get("drill")) {
      await drillNext(query.get("drill"));
      return;
    }
    const list = await api("/api/lessons");
    if (visit === s.visit) choose(list, query.get("kind"));
  },
});

// ── Choosing ─────────────────────────────────────────────────────────────

const score = ({ asked, right }) => `${right} of ${asked}`;

/** Why a lesson is among the player's. */
function reason({ why, kind }) {
  if (!why) return "";
  if (why.games) return `Came up in ${why.games} of your games`;
  if (kind === "opening") return "In your repertoire";
  if (why.times) return `${why.times} times as often in the ${escapeHtml(why.opening)}`;
  return `Your ${escapeHtml(why.opening)} often leads here`;
}

function card(one) {
  const { later, drilled } = one;
  const how = [
    one.begun ? "Begun" : one.done
      ? `${one.after.asked ? `${score(one.before)} before, ${score(one.after)} after` : "Done"}${later.asked ? `, ${score(later)} since` : ""}`
      : "",
    drilled.asked ? `Drill: ${score(drilled)}` : "", one.done ? "" : reason(one),
  ].filter(Boolean);
  const name = one.kind === "opening" ? `${one.name}, as ${SIDE[one.color]}` : one.name;
  return `<a class="plan-card" href="/training/lessons?lesson=${encodeURIComponent(one.key)}" ${one.done ? "data-done" : ""}>
    <strong>${escapeHtml(name)}</strong>${one.kind === "opening" ? "" : `<span>${escapeHtml(one.goal)}</span>`}
    ${how.map((line) => `<span class="hint">${line}</span>`).join("")}</a>`;
}

/** On a phone the list stands alone: a board above it would only be in the way. */
function choosing(yes) {
  el("lesson-list").classList.toggle("hidden", !yes);
  el("puzzles-root").classList.toggle("lesson-choosing", yes);
}

function choose({ lessons, mine }, wanted) {
  s.list = lessons;
  s.mine = mine;
  el("lesson-name").textContent = "Lessons";
  el("lesson-goal").textContent = "Each one takes five to ten minutes, and tests you before and after on boards you have not seen.";
  el("lesson-parts").classList.add("hidden");
  el("lesson-body").classList.add("hidden");
  choosing(true);
  el("lesson-search").querySelector("input").value = "";
  count(`${lessons.filter((one) => one.done).length} of ${lessons.length}`);
  section(KINDS.some(([key]) => key === wanted) ? wanted : mine.length ? "mine" : "structure");
  offer(null);
}

/** Show one section of the list. The board shows its first lesson. */
function section(kind) {
  s.kind = kind;
  const [, name, about] = KINDS.find(([key]) => key === kind);
  for (const one of el("lesson-kinds").children) one.setAttribute("aria-pressed", String(one.dataset.kind === kind));
  el("lesson-about").textContent = about;
  el("lesson-search").classList.toggle("hidden", kind !== "opening");
  say(kind === "mine" ? "Lessons for your openings." : `${name}. Choose a lesson.`);
  cards();
}

function cards() {
  const { kind, list, mine } = s;
  const words = el("lesson-search").querySelector("input").value.trim().toLowerCase();
  const of = (key) => list.find((one) => one.key === key);
  let some = kind === "mine" ? mine.map(of) : list.filter((one) => one.kind === kind);
  if (kind === "opening") {
    some = some.filter((one) => one.name.toLowerCase().includes(words))
      .sort((a, b) => mine.includes(b.key) - mine.includes(a.key));
  }
  const drill = kind === "mine" && some.length ? `<a class="plan-card lesson-drill" href="/training/lessons?drill=mine">
    <strong>Drill my openings</strong><span>Boards from all of these, mixed, for as long as you like.</span></a>` : "";
  el("lesson-cards").innerHTML = some.length ? drill + some.map(card).join("") : `<p class="hint">${kind === "mine"
    ? 'Nothing here yet. It fills up with <a href="/openings/build">your repertoire</a> and with the games you import. Until then, choose from the other lists.'
    : "No opening with this name."}</p>`;
  const first = some.find((one) => !one.done) || some[0] || list[0];
  s.color = first.color;
  board(first.fen);
}
el("lesson-kinds").addEventListener("click", ({ target }) => {
  if (target.dataset.kind) section(target.dataset.kind);
});
el("lesson-search").querySelector("input").addEventListener("input", cards);

// ── The steps ────────────────────────────────────────────────────────────

function show(run) {
  const { step, lesson } = run;
  s.drill = null;
  Object.assign(s, { run, color: run.color, at: 0, slips: 0, played: [] });
  choosing(false);
  el("lesson-body").classList.remove("hidden");
  el("lesson-name").textContent = lesson.kind === "opening" ? `${lesson.name}, as ${SIDE[lesson.color]}` : lesson.name;
  el("lesson-goal").textContent = lesson.goal;
  el("lesson-parts").classList.remove("hidden");
  const now = PARTS.findIndex(([key]) => key === step);
  [...el("lesson-parts").children].forEach((li, i) => {
    li.classList.toggle("hidden", !lesson.parts.includes(li.dataset.part));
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

// ── Questions ────────────────────────────────────────────────────────────

/** Ask one board. `post(move, soFar)` judges, and `then(result)` goes on. A board can
 * ask for a whole line: then the reply is played and the next move is asked. */
function ask(fen, post, then) {
  // From real games, where either side can have the task.
  s.color = chessAt(fen).turn() === "w" ? "white" : "black";
  say(`You are ${SIDE[s.color]}. What do you play?`);
  tell(true, "");
  offer(null);
  const soFar = [];
  const attempt = async (uci) => {
    const { visit } = s;
    const before = s.chess.fen();
    const played = play(s.chess, uci);
    if (!played) { refresh(); return; }
    sound(played);
    Object.assign(s, { move: null, lastMove: lastOf(uci), shapes: [] });
    refresh();
    let r;
    try {
      r = await post(uci, soFar);
    } catch (error) {
      if (visit !== s.visit) return;
      say(error.message);
      board(before, { move: attempt });
      return;
    }
    if (visit !== s.visit) return;
    if (r.status === "continue") {
      soFar.push(uci, r.reply_uci);
      say(`${r.played_san}, ${r.reply_san}. Go on.`);
      await delay(REPLY_DELAY_MS);
      if (visit !== s.visit) return;
      const reply = play(s.chess, r.reply_uci);
      if (reply) sound(reply);
      Object.assign(s, { lastMove: lastOf(r.reply_uci), move: attempt });
      refresh();
      return;
    }
    more.innerHTML = "";
    verdict(r, uci, before);
    then(r);
  };
  board(fen, { move: attempt });
}

/** Say what a judged move was worth, in the words of its kind of question. */
function verdict(r, uci, fen) {
  const others = (does, none) => (r.others ? `<p>${r.others === 1 ? "One other move" : `${r.others} other moves`} ${does}.</p>` : none);
  const show = () => board(fen, { shapes: [arrow(r.best_uci, "green"), arrow(uci, "red")] });
  if (r.rest) {
    if (r.correct) {
      say(`${r.played_san}. That is it.`);
    } else {
      say(`Not ${r.played_san}. ${r.best_san} (green) was the move.`);
      show();
      tell(false, r.rest.length > 1 ? `<p>The whole line: ${escapeHtml(r.rest.join(" "))}</p>` : "");
    }
  } else if (r.plan) {
    if (r.correct) {
      say(`${r.played_san} is a good move here.`);
    } else {
      say(`${r.played_san} costs ${r.loss} points${r.reply_san ? `, because of ${r.reply_san}` : ""}. ${r.best_san} (green) is right.`);
      show();
    }
    tell(r.correct, `<p>${r.correct ? r.played_san === r.best_san ? "The plan" : `The plan behind ${r.best_san}, which was played` : "The plan"}: ${escapeHtml(r.plan)}</p>${others("would be good too", "")}`);
  } else {
    const [does, fails] = GOAL[r.result];
    if (r.correct) {
      say(`${r.played_san} ${does}.`);
      tell(true, others(r.others === 1 ? "does it too" : "do it too", "<p>It is the only move.</p>"));
    } else {
      say(`${r.played_san} ${fails}${r.stalemate ? ": it is stalemate" : r.reply_san ? `, because of ${r.reply_san}` : ""}. ${r.best_san} (green) ${does}.`);
      show();
      tell(false, others("would do it too", "<p>Nothing else does.</p>"));
    }
  }
}

function test() {
  const { run } = s;
  const { question, step } = run;
  count(`${question.number} of ${question.of}`);
  more.innerHTML = question.number === 1 ? `<p class="hint">${step === "before"
    ? "Three boards before the lesson, to see what you know already. Do not worry if you miss them."
    : "Three new boards with the same task."}</p>` : "";
  ask(question.fen, (move, soFar) => (
    api(`/api/lessons/runs/${run.run}/answer`, { method: "POST", body: { move, so_far: soFar } })
  ), (r) => offer([r.state.step === step ? "Next board" : "Go on", () => show(r.state)]));
}

// ── Drills ───────────────────────────────────────────────────────────────

async function drillNext(key) {
  const { visit } = s;
  const url = `/api/lessons/${encodeURIComponent(key)}/drill`;
  const { board: next, name } = await api(url);
  if (visit !== s.visit) return;
  if (!s.drill) s.drill = { asked: 0, right: 0 };
  choosing(false);
  el("lesson-body").classList.remove("hidden");
  el("lesson-parts").classList.add("hidden");
  el("lesson-name").textContent = `Drill: ${name}`;
  el("lesson-goal").textContent = "One board after another. What you miss comes back after a few others.";
  more.innerHTML = "";
  if (!next) {
    say("There is no board for this drill yet. Add openings to your repertoire, or import games.");
    board("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1");
    offer(["All lessons", () => goTo("/training/lessons")]);
    return;
  }
  count(s.drill.asked ? `${s.drill.right} of ${s.drill.asked}` : "");
  ask(next.fen, (move, soFar) => api(url, { method: "POST", body: { fen: next.fen, move, so_far: soFar } }), (r) => {
    s.drill.asked += 1;
    s.drill.right += r.correct ? 1 : 0;
    count(`${s.drill.right} of ${s.drill.asked}`);
    more.innerHTML = `<p class="hint">${r.correct ? "" : `${escapeHtml(r.lesson.rule)} `}<a href="/training/lessons?lesson=${encodeURIComponent(r.lesson.key)}">${escapeHtml(r.lesson.name)}</a></p>`;
    offer(["Next board", () => drillNext(key)]);
  });
}

// ── The idea ─────────────────────────────────────────────────────────────

/** How often it comes up: who threw an ending away, or which openings lead here. */
function howOften(often) {
  if (!often) return "";
  if (often.openings) {
    return often.openings.length ? `Comes up more often than elsewhere in: ${often.openings.map(([name, color, times]) => (
      `${escapeHtml(name)} as ${SIDE[color]} (${times} times)`)).join(", ")}.` : "";
  }
  if (often.from) {
    return `In ${often.games.toLocaleString()} of ${often.of.toLocaleString()} tournament games. Most of them began as: ${
      often.from.slice(0, 3).map(([name, share]) => `${escapeHtml(name)} (${Math.round(100 * share)}%)`).join(", ")}.`;
  }
  const { games, spoiled, side } = often;
  if (!games || !spoiled) return "";
  const every = Math.round(games / spoiled);
  return `In ${games.toLocaleString()} tournament games a player had to ${side === "strong" ? "win" : "hold"} an ending like this. ${
    every <= 60 ? `One in ${every} threw it away.` : `${spoiled} threw it away.`}`;
}

const HINT = {
  structure: "You had these pawns", ending: "Endings of this kind",
};

/** Who played the game on the board. */
const fromGame = (one) => (one ? `<a href="${escapeHtml(one.url)}" target="_blank" rel="noopener">${escapeHtml(one.white)} against ${escapeHtml(one.black)}</a>, ${escapeHtml(one.date.slice(0, 4))}` : "");

function read() {
  const { reading, own, often } = s.run;
  s.color = s.run.color;
  const step = reading.steps[s.at];
  const last = s.at === reading.steps.length - 1;
  count(`${s.at + 1} of ${reading.steps.length}`);
  say(step.text);
  tell(true, "");
  const about = [];
  if (s.at === 0) {
    about.push(howOften(often));
    if (own.length) {
      about.push(`${HINT[s.run.lesson.kind]} in your games: ${own.map((g) => (
        `<a href="/game-review?game=${encodeURIComponent(g.game_id)}&ply=${g.ply}">against ${escapeHtml(g.opponent || "?")}</a>${g.score ? ` (${g.score})` : ""}`)).join(", ")}.`);
    }
  }
  if (step.source) about.push(`From ${fromGame(step.source)}. <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener">CC BY-SA 4.0</a>, Lichess broadcasts.`);
  if (step.puzzle) about.push(`From a <a href="https://lichess.org/training/${step.puzzle}" target="_blank" rel="noopener">Lichess puzzle</a>, free to use (CC0).`);
  if (step.link) about.unshift(`The whole lesson: <a href="/training/lessons?lesson=${encodeURIComponent(step.link.lesson)}">${escapeHtml(step.link.name)}</a>.`);
  more.innerHTML = about.filter(Boolean).map((line) => `<p class="hint">${line}</p>`).join("");
  const go = [last ? "Go on" : "Next", last ? closeStep("idea") : () => { s.at += 1; read(); }];
  const marks = step.marks.map((square) => circle(square, "blue"));
  const rule = () => {
    if (!last) return;
    more.innerHTML += `<p class="session-rule"><span>The rule</span>${escapeHtml(s.run.lesson.rule)}</p>${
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
          const { visit } = s;
          Object.assign(s, { move: null, lastMove: lastOf(uci), shapes: [] });
          refresh();
          say(`${played.san}. ${step.after}`); // above the board, where a phone shows it
          rule();
          offer(go);
          // The rest of the line, when the idea takes more than one move.
          if (step.moves.length > 1) {
            await playLine(s.chess, step.moves.slice(1), {
              still: () => visit === s.visit && s.run.step === "idea" && s.run.reading.steps[s.at] === step,
              onStep: (move) => { s.lastMove = lastOf(uciOf(move)); },
            });
          }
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
  const plan = s.run.lesson.kind === "structure";
  s.color = game.color;
  s.good = 0;
  more.innerHTML = `<p class="hint">${escapeHtml(game.white)}${rated(game.white_elo)} against ${escapeHtml(game.black)}${rated(game.black_elo)}, ${game.date.slice(0, 4)}. ${escapeHtml(game.event)}.
    ${game.url ? `<a href="${escapeHtml(game.url)}" target="_blank" rel="noopener">See the game</a>` : ""}</p>
    <p class="hint">${game.source === "masters" ? "Game from the Lichess masters database." : 'Game from the Lichess broadcasts, <a href="https://creativecommons.org/licenses/by-sa/4.0/" target="_blank" rel="noopener">CC BY-SA 4.0</a>.'}</p>`;
  say(game.note);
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
          : `${tried.san} ${plan ? "is worse here" : "would have thrown it away"}. ${hero} played ${real.san}.`);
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
  const counted = drill.goal === "hold" || drill.goal === "plan";
  more.innerHTML = `<p class="hint">${drill.goal === "plan"
    ? "Any sound move counts. One that costs more than 10 points is taken back, so you can try again."
    : "A move that throws the result away is taken back, so you can try again."}</p>`;
  const begin = () => {
    s.played = [];
    say(drill.text);
    tell(true, "");
    count(counted ? `0 of ${drill.moves} moves` : "");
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
    const judged = r.source === "engine" && drill.goal !== "plan" ? '<p class="hint">Judged by Stockfish, because the exact tables could not be reached.</p>' : "";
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
      say(`${r.played_san} ${r.now === "worse" ? `costs ${r.loss} points` : r.now === "draw" ? "lets the win go" : "loses"}${r.reply_san ? `, because of ${r.reply_san}` : ""}.`);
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
    if (counted) count(`${Math.min(r.moves, drill.moves)} of ${drill.moves} moves`);
    if (r.status === "drawn") {
      s.slips += 1;
      say("The same position three times, or fifty moves without a pawn move or a capture: a draw. Start again, and look for a way to make progress.");
      offer(null, begin);
      return;
    }
    if (r.status === "done") {
      say({ hold: "The draw is yours.", plan: "Well played." }[drill.goal] || "That is won.");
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
    <p><a class="btn-secondary" href="/training/lessons?drill=${encodeURIComponent(lesson.key)}">Drill more of these</a></p>
    ${weak ? `<button type="button" class="btn-secondary" data-retake>Take it again</button>` : ""}`;
  const retake = more.querySelector("[data-retake]");
  if (retake) retake.addEventListener("click", act(async () => show(await api(`/api/lessons/${lesson.key}/open`, { method: "POST" }))));
  if (s.item) {
    // Closed now, so that a reload does not begin the lesson again.
    const closed = closeItem();
    offer(["Go on with your session", async () => { await closed; goTo("/session"); }]);
  } else {
    offer(["All lessons", () => goTo(`/training/lessons?kind=${s.run.lesson.kind}`)]);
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
