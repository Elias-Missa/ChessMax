/* Is this safe? A move is shown on the board; say whether it loses something,
 * and if it does, play the answer that proves it. */

import {
  api, arrow, chessAt, colorName, el, escapeHtml, lastOf, isShowing, play, playLine, refresh,
  registerView, sound, uciOf,
} from "./core.js";

const s = { q: null, chess: null, stage: "wait", lastMove: undefined, shapes: [], since: 0 };

el("view-safe").innerHTML = `
  <div class="card mode-header-card">
    <div class="mode-title-row"><h3>Is this safe?</h3><span class="streak-badge" id="safe-streak"></span></div>
    <p class="mode-desc">The arrow is the move about to be played. Does it lose material or allow mate?
      Look at every capture, check and threat the other side has after it. The moves come from your own games,
      by either side, and from puzzle positions when there are none left.</p>
  </div>
  <div class="card">
    <p class="mode-status" id="safe-status" data-status aria-live="polite">Loading…</p>
    <div class="feedback hidden" id="safe-feedback"></div>
  </div>
  <div class="card stats-grid" id="safe-stats">
    <div><span class="label">Bad moves you caught</span><strong id="safe-caught">—</strong></div>
    <div><span class="label">Good moves you trusted</span><strong id="safe-trusted">—</strong></div>
  </div>`;
const actions = document.createElement("div");
actions.className = "answer-row";
actions.innerHTML = `
  <button type="button" class="answer-yes" data-do="safe">Safe</button>
  <button type="button" class="answer-no" data-do="unsafe">Not safe</button>
  <button type="button" class="btn-secondary" data-do="show">Show me</button>
  <button type="button" class="btn-primary" data-do="next">Next</button>`;
const status = el("safe-status");
const feedback = el("safe-feedback");

function say(text) {
  status.textContent = text;
  if (isShowing("safe")) el("topbar-tagline").textContent = text;
}

function stage(name) {
  s.stage = name;
  const shown = { ask: ["safe", "unsafe"], prove: ["show"], done: ["next"], wait: [] }[name];
  for (const button of actions.children) button.classList.toggle("hidden", !shown.includes(button.dataset.do));
  refresh();
}

registerView("safe", {
  tagline: "Does this move lose something?",
  emptyNote: "No question loaded.",
  actions,
  position: () => s.chess && {
    chess: s.chess, orientation: colorName(s.q.side_to_move), lastMove: s.lastMove, shapes: s.shapes,
    movable: s.stage === "prove" ? colorName(s.chess.turn()) : null,
  },
  onMove: (uci) => prove(uci),
  async enter() {
    if (!s.q || s.stage === "done") await next(); else say(status.textContent);
  },
});

function counts({ unsafe, safe, streak }) {
  el("safe-caught").textContent = unsafe.asked ? `${unsafe.right} of ${unsafe.asked}` : "—";
  el("safe-trusted").textContent = safe.asked ? `${safe.right} of ${safe.asked}` : "—";
  el("safe-streak").textContent = `streak ${streak}`;
}

async function next() {
  stage("wait");
  feedback.className = "feedback hidden";
  let data;
  try {
    data = await api("/api/safe/next");
  } catch (error) {
    say(error.message);
    stage(s.q ? "done" : "wait");
    return;
  }
  counts(data.summary);
  s.q = data.question;
  if (!s.q) {
    s.chess = null;
    say("No moves to ask about yet. Link your Chess.com or Lichess name in your profile and your games fill this up.");
    refresh();
    return;
  }
  Object.assign(s, {
    chess: chessAt(s.q.fen), lastMove: undefined, shapes: [arrow(s.q.move_uci, "blue")], since: Date.now(),
  });
  say(`${s.q.side_to_move === "w" ? "White" : "Black"} wants to play ${s.q.move_san}. Is it safe?`);
  stage("ask");
}

async function answer(safe) {
  const { q } = s;
  stage("wait");
  let r;
  try {
    r = await api(`/api/safe/${q.id}`, {
      method: "POST", body: { safe, seconds: Math.min(3600, (Date.now() - s.since) / 1000) },
    });
  } catch (error) { say(error.message); stage("ask"); return; }
  counts(r.summary);
  Object.assign(s, { chess: chessAt(q.fen), shapes: [], game: r.game });
  const move = play(s.chess, q.move_uci);
  if (move) sound(move);
  s.lastMove = lastOf(q.move_uci);
  if (r.prove) {
    say(`Right, ${q.move_san} is not safe. Play ${s.chess.turn() === "w" ? "White" : "Black"}'s answer.`);
    stage("prove");
    return;
  }
  await finish(r.correct, r.correct ? `Right, ${q.move_san} is safe.`
    : r.safe ? `${q.move_san} is safe.` : `${q.move_san} is not safe.`, r);
}

async function prove(uci) {
  const { q } = s;
  if (s.stage !== "prove") { refresh(); return; }
  const played = play(s.chess, uci);
  if (!played) { refresh(); return; }
  sound(played);
  s.lastMove = lastOf(uci);
  stage("wait");
  let r;
  try {
    r = await api(`/api/safe/${q.id}/prove`, { method: "POST", body: { move: uci } });
  } catch (error) {
    s.chess.undo();
    say(error.message);
    stage("prove");
    return;
  }
  counts(r.summary);
  await finish(r.right, r.same ? "That is it." : r.right ? `${played.san} works too.` : `${played.san} is not the reason.`, r);
}

async function giveUp() {
  const { q } = s;
  stage("wait");
  try {
    const r = await api(`/api/safe/${q.id}/prove`, { method: "POST", body: {} });
    await finish(false, "Here is why.", r);
  } catch (error) { say(error.message); stage("prove"); }
}

async function finish(good, text, r) {
  const { q, game } = s;
  say(`${text} ${r.says}`);
  feedback.className = `feedback ${good ? "pass" : "fail"}`;
  feedback.innerHTML = `<p>${escapeHtml(r.says)}</p>${game
    ? `<p class="hint">${game.mine ? "You" : escapeHtml(game.opponent || "Your opponent")} played ${escapeHtml(q.move_san)}${
      game.mine ? ` against ${escapeHtml(game.opponent || "an opponent")}` : " against you"}.
      <a href="/game-review?game=${encodeURIComponent(game.game_id)}&ply=${game.ply}">Open the game</a></p>`
    : '<p class="hint">From a puzzle position, not from your games.</p>'}`;
  s.chess = chessAt(q.fen);
  play(s.chess, q.move_uci);
  s.lastMove = lastOf(q.move_uci);
  stage("done");
  await playLine(s.chess, r.line_uci, {
    still: () => s.q === q && s.stage === "done" && isShowing("safe"),
    onStep: (move) => { s.lastMove = lastOf(uciOf(move)); },
  });
}

actions.addEventListener("click", (event) => {
  const what = event.target.dataset.do;
  if (what === "safe" || what === "unsafe") void answer(what === "safe");
  if (what === "show") void giveUp();
  if (what === "next") void next();
});
stage("wait");
