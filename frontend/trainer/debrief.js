/* Two minutes on a game just played. For each moment that mattered: find the
 * better move, see what the game move cost, and say why it was played. A session
 * begins with it (``item``), and then it leads back into the session. */

import {
  api, arrow, chessAt, sanLine, sanText, el, escapeHtml, goTo, isShowing, lastOf, localDay, play, playLine, refresh,
  registerView, sound, stopwatch, uciOf,
} from "./core.js";

const s = { game: null, moments: [], at: 0, chess: null, stage: "wait", lastMove: undefined, shapes: [], reasons: {}, visit: 0, item: null };
const watch = stopwatch("debrief");

el("view-debrief").innerHTML = `
  <div class="card mode-header-card">
    <div class="mode-title-row"><h3>Debrief</h3><span class="streak-badge hidden" id="debrief-count"></span></div>
    <p class="mode-desc" id="debrief-game">The moves that mattered in your last game, and why you played them.</p>
  </div>
  <div class="card">
    <p class="mode-status" id="debrief-status" data-status aria-live="polite">Loading…</p>
    <div class="feedback hidden" id="debrief-feedback"></div>
  </div>
  <button type="button" class="btn-ghost btn-wide hidden" id="debrief-on">Go on without looking back</button>
  <div id="debrief-end"></div>`;
const actions = document.createElement("div");
actions.innerHTML = `<div class="answer-row"><button type="button" class="btn-secondary">Show me</button></div>
  <div class="answer-row reasons" role="group" aria-label="What happened?"></div>`;
const [showRow, reasons] = actions.children;
const status = el("debrief-status");
const feedback = el("debrief-feedback");
const end = el("debrief-end");
const on = el("debrief-on");

function say(text) {
  status.textContent = text;
  if (isShowing("debrief")) el("topbar-tagline").textContent = text;
}

function stage(name) {
  s.stage = name;
  showRow.classList.toggle("hidden", name !== "find");
  reasons.classList.toggle("hidden", name !== "why");
  refresh();
}

registerView("debrief", {
  tagline: "",
  emptyNote: "No game to look back on.",
  actions,
  position: () => s.chess && {
    chess: s.chess, orientation: s.game.user_color, lastMove: s.lastMove, shapes: s.shapes,
    movable: s.stage === "find" ? s.game.user_color : null,
  },
  onMove: (uci) => tryMove(uci),
  enter(query) {
    s.item = query.get("item");
    watch.restart();
    on.classList.toggle("hidden", !s.item);
    return open(query.get("game"));
  },
  leave: () => watch.pause(),
});

const moment = () => s.moments[s.at];
const ended = { won: "You won", lost: "You lost", drew: "You drew" };
const about = (game) => `${ended[game.outcome] || "You played"} against ${game.opponent || "an opponent"}`;

async function open(id) {
  s.visit += 1;
  const { visit } = s;
  Object.assign(s, { chess: null, moments: [], game: null });
  feedback.className = "feedback hidden";
  end.innerHTML = "";
  el("debrief-count").classList.add("hidden");
  stage("wait");
  say("Loading…");
  const { waiting, reasons: names, tally } = await api("/api/debrief");
  if (visit !== s.visit) return;
  s.reasons = names;
  reasons.innerHTML = Object.entries(names).map(([key, label]) => (
    `<button type="button" class="btn-secondary" data-reason="${key}">${escapeHtml(label)}</button>`)).join("");
  const game = id || waiting[0]?.game_id;
  if (!game) {
    say("Nothing to look back on. Games from the last week show up here once they are reviewed.");
    end.innerHTML = '<a class="btn-primary" href="/?lesson=sample">Try a sample lesson</a>' + tallyHtml(tally);
    return;
  }
  const data = await api(`/api/debrief/game?game=${encodeURIComponent(game)}`);
  if (visit !== s.visit) return;
  Object.assign(s, { game: data.game, moments: data.moments, at: data.moments.findIndex((m) => !m.reason) });
  el("debrief-game").innerHTML = `${escapeHtml(about(data.game))}.
    <a href="/game-review?game=${encodeURIComponent(data.game.game_id)}">Open the whole game</a>`;
  if (data.ending) { finish(data.ending); return; }
  ask();
}

function ask() {
  const m = moment();
  feedback.className = "feedback hidden";
  el("debrief-count").textContent = `${s.at + 1} of ${s.moments.length}`;
  el("debrief-count").classList.remove("hidden");
  reset(m);
  if (m.answer) { explain(m, m.answer); return; }
  say(`Move ${m.number} · ${s.game.user_color === "white" ? "White" : "Black"} to play. What would you choose?`);
  stage("find");
}

const pace = (m) => (m.seconds == null ? ""
  : ` after ${m.seconds < 90 ? `${m.seconds} second${m.seconds === 1 ? "" : "s"}` : `${Math.round(m.seconds / 60)} minutes`}`);

async function tryMove(uci) {
  const { visit } = s;
  const m = moment();
  if (s.stage !== "find") { refresh(); return; }
  const played = uci && play(s.chess, uci);
  if (uci && !played) { refresh(); return; }
  if (played) { sound(played); s.lastMove = lastOf(uci); s.shapes = []; }
  stage("wait");
  let r;
  try {
    r = await api(`/api/debrief/${m.id}/move`, { method: "POST", body: uci ? { move: uci } : {} });
  } catch (error) {
    if (visit === s.visit) { reset(m); say(error.message); stage("find"); }
    return;
  }
  if (visit !== s.visit) return;
  if (!r.answer) {
    reset(m);
    say(`Not ${played.san}. Try once more, or ask to be shown.`);
    stage("find");
    return;
  }
  m.answer = r.answer;
  reset(m);
  await explain(m, r.answer, r.right ? `Yes, ${played.san}.` : "");
}

const reset = (m) => Object.assign(s, {
  chess: chessAt(m.fen), lastMove: lastOf(m.before_uci), shapes: [],
});

async function explain(m, answer, praise = "") {
  const line = (moves) => escapeHtml(sanText(sanLine(chessAt(m.fen), moves)));
  feedback.className = "feedback";
  feedback.innerHTML = `<p>${escapeHtml([praise, answer.says].filter(Boolean).join(" "))}</p>
    <p class="hint">You played ${escapeHtml(m.played_san)}${pace(m)}.${m.usual_seconds == null ? ""
    : ` Your usual move took ${m.usual_seconds} s.`}</p>
    ${answer.punish_uci.length ? `<p>Possible reply · ${line(answer.punish_uci)}</p>
      <button class="btn-secondary" data-line="punish_uci">Play the reply</button>` : ""}
    <p>Better line · ${line(answer.line_uci)}</p>
    <button class="btn-secondary" data-line="line_uci">Play the better line</button>`;
  s.shapes = [arrow(m.played_uci, "red"), arrow(answer.best_uci, "green")];
  say(`${praise || `${answer.best_san} was better.`} Why did you play ${m.played_san}?`);
  stage("why");
  await replay(answer.line_uci);
}

feedback.addEventListener("click", (event) => {
  if (s.stage === "why" && event.target.dataset.line) {
    reset(moment());
    refresh();
    void replay(moment().answer[event.target.dataset.line]);
  }
});

async function replay(line) {
  const { visit, chess } = s;
  await playLine(chess, line, {
    still: () => visit === s.visit && chess === s.chess && s.stage === "why" && isShowing("debrief"),
    onStep: (move) => { s.lastMove = lastOf(uciOf(move)); s.shapes = []; },
  });
}

async function giveReason(reason) {
  const { visit } = s;
  const m = moment();
  stage("wait");
  let r;
  try {
    r = await api(`/api/debrief/${m.id}/reason`, { method: "POST", body: { reason } });
  } catch (error) {
    if (visit === s.visit) { say(error.message); stage("why"); }
    return;
  }
  if (visit !== s.visit) return;
  m.reason = reason;
  s.at = s.moments.findIndex((one) => !one.reason);
  if (s.at < 0 && r.ending) finish(r.ending); else ask();
}

/** The rule these games are counted for (server/rules.py), and how it went in this one. */
function kept({ game }) {
  if (!game) return "";
  if (!game.times) return '<p class="hint debrief-rule">Your rule did not come up in this game.</p>';
  const often = (n) => (n === 1 ? "once" : `${n} times`);
  return `<p class="hint debrief-rule">Your rule came up ${often(game.times)} in this game. ${
    game.right === game.times ? "You made no mistake there" : `${often(game.times - game.right)[0].toUpperCase()}${often(game.times - game.right).slice(1)} you made a mistake there`}${
    game.timed ? `, and you took your time for ${game.slow} of ${game.timed}` : ""}.</p>`;
}

function finish({ advice, rule, tally, next }) {
  feedback.className = "feedback hidden";
  el("debrief-count").classList.add("hidden");
  s.shapes = [];
  on.classList.add("hidden");
  if (!s.chess && s.moments.length) reset(s.moments[0]); // opened again: all is said, but there is a board
  stage("done");
  say(!s.moments.length ? "This review found no clear turning point to retry. Open the full game or try an exercise below."
    : rule || advice ? `For your next game: ${rule ? rule.text : advice.habit}` : "Done. These positions come back in Practice.");
  if (s.item) {
    end.innerHTML = `${rule ? kept(rule) : ""}<button type="button" class="btn-primary btn-wide" data-on>Go on with your session</button>`;
    return;
  }
  end.innerHTML = `
    ${rule ? kept(rule) : ""}
    ${advice ? `<div class="card debrief-take">
      <p class="hint">Because you said: ${escapeHtml(s.reasons[advice.reason])}.</p>
      <a class="btn-primary" href="${escapeHtml(advice.route)}">${escapeHtml(advice.drill)}</a></div>` : ""}
    ${next ? `<div class="card"><p>${escapeHtml(about(next))}.</p>
      <button type="button" class="btn-secondary" data-next="${escapeHtml(next.game_id)}">Look back on this one too</button></div>` : ""}
    <div class="card"><h4>Next exercise</h4>
      <a class="btn-secondary" href="/?lesson=sample">Check for mate in one</a>
      <a class="btn-secondary" href="/training/practice">Review saved positions</a></div>
    ${tallyHtml(tally)}`;
}

function tallyHtml({ total, reasons: said }) {
  if (total < 2) return "";
  return `<div class="card"><h4>What you said lately</h4><ul class="debrief-tally">${said.map((r) => (
    `<li><span>${escapeHtml(r.label)}</span><i style="--share:${r.n / total}"></i><b>${r.n}</b></li>`)).join("")}</ul>
    <p class="hint">Your own answers over ${total} moves in the last two months.</p></div>`;
}

showRow.firstElementChild.addEventListener("click", () => void tryMove(null));
reasons.addEventListener("click", (event) => {
  const { reason } = event.target.dataset;
  if (reason) void giveReason(reason);
});
/** Close this part of the session and go to the next. */
async function goOn() {
  try {
    await api("/api/today/next", {
      method: "POST", body: { day: localDay(), after: Number(s.item), seconds: watch.seconds() },
    });
    goTo("/session");
  } catch (error) { say(error.message); }
}
on.addEventListener("click", () => void goOn());
end.addEventListener("click", (event) => {
  if ("on" in event.target.dataset) { void goOn(); return; }
  const { next } = event.target.dataset;
  if (next) goTo(`/training/debrief?game=${encodeURIComponent(next)}`);
});
