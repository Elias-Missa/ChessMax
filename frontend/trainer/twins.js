/* Twins: one tempting move on two boards that differ by the other side's last move.
 * Say whether it works on this one, prove it, then look at both. */

import {
  api, arrow, chessAt, colorName, el, escapeHtml, isShowing, lastOf, play, playLine, refresh, registerView,
  sound, stopwatch, uciOf,
} from "./core.js";
import { backToSession, buttonRow } from "./part.js";

const watch = stopwatch("twins");
const s = { q: null, chess: null, item: null, stage: "wait", lastMove: undefined, shapes: [], both: null, side: null, visit: 0 };

el("view-twins").innerHTML = `
  <div class="card mode-header-card">
    <h3>Twins</h3>
    <p class="mode-desc">A move looks tempting. On one board it wins, on its twin it loses, and only the last move
      was different. Say which one you have, then prove it.</p>
  </div>
  <div class="card">
    <p class="mode-status" id="twins-status" data-status aria-live="polite">Loading…</p>
    <div class="feedback hidden" id="twins-feedback"></div>
  </div>
  <div class="card stats-grid" id="twins-stats">
    <div><span class="label">Right when it worked</span><strong id="twins-works">—</strong></div>
    <div><span class="label">Right when it failed</span><strong id="twins-fails">—</strong></div>
  </div>
  <p class="hint" id="twins-progress"></p>`;
const status = el("twins-status");
const feedback = el("twins-feedback");
const buttons = buttonRow({
  works: ["answer-yes", "It works"], fails: ["answer-no", "It fails"], show: ["btn-secondary", "Show me"],
  twin: ["btn-secondary", "See the twin"], next: ["btn-primary", "Next"], leave: ["btn-secondary", "Not now"],
}, act, say);

function say(text) {
  status.textContent = text;
  if (isShowing("twins")) el("topbar-tagline").textContent = text;
}

function stage(name) {
  s.stage = name;
  el("view-twins").classList.toggle("is-answered", name === "done");
  buttons.show(...{
    ask: ["works", "fails", ...(s.item ? ["leave"] : [])], prove: ["show"], done: ["twin", "next"], wait: [], over: [],
  }[name]);
  refresh();
}

registerView("twins", {
  tagline: "Does this move work here?",
  emptyNote: "No board loaded.",
  actions: buttons.row,
  position: () => s.chess && {
    chess: s.chess, orientation: colorName(s.q.side_to_move), lastMove: s.lastMove, shapes: s.shapes,
    movable: s.stage === "prove" ? colorName(s.chess.turn()) : null,
  },
  onMove: (uci) => prove(uci),
  leave: () => watch.pause(),
  async enter(query) {
    s.item = query.get("item");
    buttons.label("next", s.item ? "Go on" : "Next");
    await load(query.get("twin"));
  },
});

function counts({ works, fails, progress }) {
  el("twins-works").textContent = works.asked ? `${works.right} of ${works.asked}` : "—";
  el("twins-fails").textContent = fails.asked ? `${fails.right} of ${fails.asked}` : "—";
  const { level, tries, needed, each, then, now } = progress;
  el("twins-progress").textContent = level === null
    ? `${tries} of ${needed} new pairs until your first ones can be compared with your latest.`
    : `New pairs at the first try: ${then} of your first ${each}, ${now} of your last ${each}. ${
      level === "clear" ? (now > then ? "You got better at this." : "You got worse at this.") : "Too close to say that you changed."}`;
}

async function load(id) {
  s.visit += 1;
  const { visit } = s;
  s.chess = null;
  stage("wait");
  say("Loading…");
  feedback.className = "feedback hidden";
  const data = await api(id ? `/api/twins/${encodeURIComponent(id)}` : "/api/twins/next");
  if (visit !== s.visit) return;
  counts(data.summary);
  s.q = data.question;
  if (!s.q) {
    say("You have seen every pair. New ones come from the games you import.");
    stage("over");
    return;
  }
  const { q } = s;
  Object.assign(s, { chess: chessAt(q.fen), lastMove: lastOf(q.last_uci), shapes: [arrow(q.move_uci, "blue")], both: null });
  watch.restart();
  if (q.proving) { toProve(q.proving); return; }
  say(`${who(q.side_to_move)} wants to play ${q.move_san}. Does it work here?`);
  stage("ask");
}

const who = (letter) => (letter === "w" ? "White" : "Black");

/** Where it works the answer is played too, and the player goes on. */
function toProve({ works, reply_uci: reply }) {
  s.shapes = [];
  for (const uci of [s.q.move_uci, reply].filter(Boolean)) {
    const move = play(s.chess, uci);
    if (move) sound(move);
    s.lastMove = lastOf(uci);
  }
  say(works ? `Right so far. ${who(s.chess.turn())} to play: what comes next?`
    : `Right, it fails. Play ${who(s.chess.turn())}'s answer that shows why.`);
  stage("prove");
}

async function answer(works) {
  const { q } = s;
  const r = await api(`/api/twins/${q.id}`, { method: "POST", body: { works, seconds: watch.seconds() } });
  counts(r.summary);
  if (r.prove) { toProve(r); return; }
  finish(r.correct, r.correct ? "Right, it works." : r.works ? "It works here." : "It fails here.", r, r.works);
}

async function prove(uci) {
  if (s.stage !== "prove") { refresh(); return; }
  const played = play(s.chess, uci);
  if (!played) { refresh(); return; }
  sound(played);
  s.lastMove = lastOf(uci);
  stage("wait");
  try {
    const r = await api(`/api/twins/${s.q.id}/prove`, { method: "POST", body: { move: uci } });
    counts(r.summary);
    finish(r.right, r.right ? "That is it." : `${played.san} does not show it.`, r, r.works);
  } catch (error) {
    if (s.stage !== "wait") return;
    s.chess.undo();
    say(error.message);
    stage("prove");
  }
}

async function giveUp() {
  const r = await api(`/api/twins/${s.q.id}/prove`, { method: "POST", body: {} });
  counts(r.summary);
  finish(false, "Here is why.", r, r.works);
}

function finish(good, text, r, works) {
  s.both = r.both;
  s.side = works ? "works" : "fails";
  const { game } = r;
  const side = (key) => `<p><strong>After ${escapeHtml(r.both[key].last_san)}</strong> ${escapeHtml(s.q.move_san.replace(/[+#]$/, ""))}
    ${key === "works" ? "works" : "fails"}: ${escapeHtml(r.both[key].says)}</p>`;
  feedback.className = `feedback ${good ? "pass" : "fail"}`;
  feedback.innerHTML = `${side(s.side)}${side(works ? "fails" : "works")}<p class="hint">${game
    ? `From your game against ${escapeHtml(game.opponent || "an opponent")}, where ${game.mine ? "you" : "they"} had the chance.
      <a href="/game-review?game=${encodeURIComponent(game.game_id)}&ply=${game.ply}">Open the game</a>`
    : "Made from a Lichess puzzle."}</p>`;
  // Not awaited: the buttons must work while the line is playing.
  void look(s.side, text);
}

/** Show one of the two boards, and what the move does on it. */
async function look(side, text = "") {
  const board = s.both[side];
  s.showing = side;
  Object.assign(s, { chess: chessAt(board.fen), lastMove: lastOf(board.last_uci), shapes: [arrow(s.q.move_uci, "blue")] });
  buttons.label("twin", side === s.side ? "See the twin" : "Back to yours");
  say(`${text} After ${board.last_san}: ${board.says}`.trim());
  stage("done");
  await playLine(s.chess, board.line_uci, {
    still: () => s.both?.[side] === board && s.showing === side && s.stage === "done" && isShowing("twins"),
    onStep: (move) => { s.lastMove = lastOf(uciOf(move)); s.shapes = []; },
  });
}

async function act(what) {
  if (what === "works" || what === "fails") return answerNow(what === "works");
  if (what === "show") return giveUp();
  if (what === "twin") { void look(s.showing === "works" ? "fails" : "works"); return null; }
  if (what === "next" && !s.item) return load(null);
  return backToSession(s.item, watch.seconds());
}

function answerNow(works) {
  void answer(works).catch((error) => { say(error.message); stage("ask"); });
}
stage("wait");
