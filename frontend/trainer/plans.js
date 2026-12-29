/* Middlegame plans: the pawn structures your games lead to, what to do in them,
 * and a master game of each to guess along with. */

import {
  api, chessAt, circle, el, escapeHtml, goTo, isShowing, lastOf, play, playLine, refresh, registerView, sound, uciOf,
} from "./core.js";

const s = {
  list: [], picked: null, game: null, number: 0, good: 0, chess: null, stage: "wait",
  lastMove: undefined, shapes: [], answer: null, color: "white", visit: 0,
};

el("view-plans").innerHTML = `
  <div class="card mode-header-card">
    <div class="mode-title-row"><h3 id="plans-name">Middlegame plans</h3><span class="streak-badge hidden" id="plans-count"></span></div>
    <p class="mode-desc" id="plans-label">The pawns tell you what to do. Learn it for the positions your own openings lead to.</p>
  </div>
  <div class="card">
    <p class="mode-status" id="plans-status" data-status aria-live="polite">Loading…</p>
    <div class="feedback hidden" id="plans-feedback"></div>
    <ol class="plan-list" id="plans-list"></ol>
    <div id="plans-own"></div>
  </div>
  <div class="card" id="plans-more"><h4>Choose a structure</h4><div class="plan-cards" id="plans-cards"></div></div>`;
const actions = document.createElement("div");
actions.className = "answer-row";
actions.innerHTML = `
  <button type="button" class="btn-primary" data-do="start">Guess a master’s moves</button>
  <button type="button" class="btn-primary" data-do="next">Next</button>
  <button type="button" class="btn-primary" data-do="again">Another game</button>
  <button type="button" class="btn-secondary" data-do="playout">Play it out</button>
  <button type="button" class="btn-secondary" data-do="stop">All structures</button>`;
const SHOWN = { pick: ["start"], guess: ["stop"], seen: ["next"], done: ["again", "playout", "stop"], wait: [] };
const status = el("plans-status");
const feedback = el("plans-feedback");

function say(text) {
  status.textContent = text;
  if (isShowing("plans")) el("topbar-tagline").textContent = text;
}

function stage(name) {
  s.stage = name;
  for (const button of actions.children) button.classList.toggle("hidden", !SHOWN[name].includes(button.dataset.do));
  el("plans-more").classList.toggle("hidden", name !== "pick");
  el("plans-own").classList.toggle("hidden", name !== "pick");
  refresh();
}

registerView("plans", {
  tagline: "",
  emptyNote: "",
  actions,
  position: () => s.chess && {
    chess: s.chess, orientation: s.color, lastMove: s.lastMove, shapes: s.shapes,
    movable: s.stage === "guess" ? s.color : null,
  },
  onMove: (uci) => guess(uci),
  enter: (query) => open(query.get("structure"), query.get("side")),
});

async function open(id, side) {
  s.visit += 1;
  const { visit } = s;
  stage("wait");
  say("Loading…");
  const { structures, looked_at: looked } = await api("/api/plans");
  if (visit !== s.visit) return;
  s.list = structures;
  const at = structures.findIndex((one) => one.id === id && (!side || one.side === side));
  const card = (one, i) => `<button type="button" class="plan-card" data-at="${i}">
    <strong>${escapeHtml(one.name)}</strong><span>${escapeHtml(one.label)}</span>
    <span class="hint">${one.own ? `${one.own.games} of your games` : "Not in your games yet"}${
      one.finished ? `, ${one.finished} of ${one.master_games} master games done` : ""}</span></button>`;
  el("plans-cards").innerHTML = structures.map(card).join("");
  pick(Math.max(0, at), looked);
}

function pick(at, looked) {
  const one = s.list[at];
  s.picked = one;
  feedback.className = "feedback hidden";
  el("plans-count").classList.add("hidden");
  if (!one) { say("No structures to show."); return; }
  describe(one);
  const { own } = one;
  const learn = `<p><a href="/training/lessons?lesson=plan-${one.id}-${one.side}">Take the lesson on this first</a></p>`;
  el("plans-own").innerHTML = learn + (own ? `<p class="hint">In your games: ${own.games}${looked ? ` of the last ${looked}` : ""}.
    ${own.won} won, ${own.drawn} drawn, ${own.lost} lost. ${own.examples.map((g) => (
    `<a href="/game-review?game=${encodeURIComponent(g.game_id)}&ply=${g.ply}">vs ${escapeHtml(g.opponent || "?")}</a>`)).join(", ")}</p>` : "");
  for (const card of el("plans-cards").children) {
    card.setAttribute("aria-current", card.dataset.at === String(at) ? "true" : "false");
  }
  Object.assign(s, {
    chess: chessAt(one.fen), color: one.color, lastMove: undefined,
    shapes: [...one.pawns.white, ...one.pawns.black].map((square) => circle(square, "green")),
  });
  say(`${one.name}: ${one.label}.`);
  stage("pick");
}

function describe({ name, label, plans }, now = null) {
  el("plans-name").textContent = name;
  el("plans-label").textContent = `You are ${label}.`;
  el("plans-list").innerHTML = plans.map((text, i) => (
    `<li class="${i === now ? "is-now" : ""}">${escapeHtml(text)}</li>`)).join("");
}

async function start() {
  const { visit } = s;
  const { id, side, color } = s.picked;
  stage("wait");
  let game;
  try {
    game = await api(`/api/plans/next?structure=${id}&side=${side}&color=${color}`);
  } catch (error) { say(error.message); stage("pick"); return; }
  if (visit !== s.visit) return;
  Object.assign(s, {
    game, number: 0, good: 0, answer: null, chess: chessAt(game.fen), color: game.color, lastMove: undefined, shapes: [],
  });
  describe(game.structure);
  feedback.className = "feedback hidden";
  say(`${game.white} against ${game.black}${game.year ? `, ${game.year}` : ""}.`);
  refresh();
  await run(game.moves);
}

/** Play the moves up to the next decision, then ask for it. */
async function run(moves) {
  const { game, visit } = s;
  const arrived = await playLine(s.chess, moves, {
    still: () => visit === s.visit && s.game === game && isShowing("plans"),
    onStep: (move) => { s.lastMove = lastOf(uciOf(move)); },
  });
  if (!arrived || visit !== s.visit || s.game !== game) return;
  el("plans-count").textContent = `${s.number + 1} of ${game.questions}`;
  el("plans-count").classList.remove("hidden");
  const mover = game.color === "white" ? game.white : game.black;
  say(`You are ${game.color === "white" ? "White" : "Black"}. What did ${mover} play?`);
  stage("guess");
}

const VERDICT = {
  same: (r, who) => `${r.tried_san} is what ${who} played.`,
  good: (r, who) => `${r.tried_san} is good too. ${who} played ${r.played_san}.`,
  slack: (r, who) => `${r.tried_san} is a little loose. ${who} played ${r.played_san}.`,
  bad: (r, who) => `${r.tried_san} gives away ${r.loss} points of winning chances. ${who} played ${r.played_san}.`,
};

async function guess(uci) {
  const { game, number, visit } = s;
  if (s.stage !== "guess") { refresh(); return; }
  const before = s.chess.fen();
  const tried = play(s.chess, uci);
  if (!tried) { refresh(); return; }
  sound(tried);
  s.lastMove = lastOf(uci);
  stage("wait");
  let r;
  try {
    r = await api(`/api/plans/${game.game_id}/${number}`, { method: "POST", body: { move: uci } });
  } catch (error) {
    if (visit !== s.visit) return;
    s.chess = chessAt(before);
    say(error.message);
    stage("guess");
    return;
  }
  if (visit !== s.visit) return;
  const good = r.verdict === "same" || r.verdict === "good";
  s.good += good ? 1 : 0;
  s.answer = r;
  s.chess = chessAt(before);
  play(s.chess, r.played_uci);
  s.lastMove = lastOf(r.played_uci);
  const who = game.color === "white" ? game.white : game.black;
  const verdict = (VERDICT[r.verdict] || ((x) => `${who} played ${x.played_san}.`))(r, who);
  say(verdict);
  describe(game.structure, r.plan);
  feedback.className = `feedback ${good ? "pass" : "fail"}`;
  feedback.innerHTML = `<p>${escapeHtml(verdict)}</p>${r.says
    ? `<p>${r.same_plan ? "Same plan, other move" : "The plan"}: ${escapeHtml(r.says)}</p>` : ""}`;
  stage("seen");
}

async function next() {
  const r = s.answer;
  if (r.result) { finish(r.result); return; }
  s.number += 1;
  feedback.className = "feedback hidden";
  describe(s.game.structure);
  stage("wait");
  await run(r.moves);
}

function finish(result) {
  el("plans-count").classList.add("hidden");
  say(`${s.good} of ${result.asked} good moves, ${result.same} the same as the master’s. ${result.winner} went on to win.`);
  feedback.className = "feedback hidden";
  stage("done");
}

actions.addEventListener("click", (event) => {
  const what = event.target.dataset.do;
  if (what === "start" || what === "again") void start();
  if (what === "next") void next();
  if (what === "stop") void open(s.game.structure.id, s.game.structure.side);
  if (what === "playout") goTo(`/training/playout?fen=${encodeURIComponent(s.answer.result.fen)}`);
});
el("plans-cards").addEventListener("click", (event) => {
  const card = event.target.closest("[data-at]");
  if (!card) return;
  const { id, side } = s.list[Number(card.dataset.at)];
  goTo(`/training/plans?structure=${id}&side=${side}`);
  window.scrollTo({ top: 0 });
});
stage("wait");
