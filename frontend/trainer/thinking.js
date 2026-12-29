/* Show your thinking: list the moves worth a look, choose one, play the answer you
 * expect, say how sure you are. Then see which step went wrong. */

import {
  api, arrow, chessAt, colorName, el, escapeHtml, isShowing, lastOf, play, playLine, refresh, registerView,
  sound, stopwatch, uciOf,
} from "./core.js";
import { backToSession, buttonRow } from "./part.js";

const watch = stopwatch("thinking");
const s = {
  q: null, chess: null, item: null, stage: "wait", lastMove: undefined, shapes: [], listed: [], chosen: null,
  reply: null, r: null, visit: 0,
};
const SURE = { guess: "A guess", likely: "Fairly sure", sure: "Sure" };

el("view-thinking").innerHTML = `
  <div class="card mode-header-card">
    <h3>Show Your Thinking</h3>
    <p class="mode-desc">Your games show which mistakes you make. This shows at which step they begin. There may be
      a tactic on the board, or a trap, or neither.</p>
    <ol class="lesson-parts" id="thinking-steps"><li>Moves</li><li>Choice</li><li>Answer</li><li>Sure?</li></ol>
  </div>
  <div class="card">
    <p class="mode-status" id="thinking-status" data-status aria-live="polite">Loading…</p>
    <p class="thinking-list" id="thinking-list"></p>
    <div class="feedback hidden" id="thinking-feedback"></div>
  </div>
  <div class="card" id="thinking-summary"></div>`;
const status = el("thinking-status");
const listNote = el("thinking-list");
const feedback = el("thinking-feedback");
const buttons = buttonRow({
  listed: ["btn-primary", "That is my list"], back: ["btn-secondary", "Take it back"],
  guess: ["btn-secondary", SURE.guess], likely: ["btn-secondary", SURE.likely], sure: ["btn-secondary", SURE.sure],
  best: ["btn-secondary", "Best line"], mine: ["btn-secondary", "Your move"], next: ["btn-primary", "Next"],
  leave: ["btn-secondary", "Not now"],
}, act, say);

function say(text) {
  status.textContent = text;
  if (isShowing("thinking")) el("topbar-tagline").textContent = text;
}

const STEPS = ["list", "choose", "reply", "sure"];

function stage(name) {
  s.stage = name;
  el("view-thinking").classList.toggle("is-answered", name === "done");
  const at = name === "done" ? STEPS.length : STEPS.indexOf(name);
  [...el("thinking-steps").children].forEach((li, n) => {
    li.classList.toggle("is-done", n < at);
    if (n === at) li.setAttribute("aria-current", "step"); else li.removeAttribute("aria-current");
  });
  const wrong = s.r && !s.r.right && s.r.reply_uci;
  buttons.show(...{
    list: ["listed", ...(s.item ? ["leave"] : [])], choose: ["back"], reply: ["back"], sure: ["guess", "likely", "sure"],
    done: [...(wrong ? ["mine", "best"] : ["best"]), "next"], wait: [], over: [],
  }[name]);
  buttons.enable("listed", s.listed.length > 0);
  refresh();
}

registerView("thinking", {
  tagline: "Show your thinking, step by step.",
  emptyNote: "No board loaded.",
  actions: buttons.row,
  position: () => s.chess && {
    chess: s.chess, orientation: colorName(s.q.side_to_move), lastMove: s.lastMove, shapes: s.shapes,
    movable: ["list", "choose", "reply"].includes(s.stage) ? colorName(s.chess.turn()) : null,
  },
  async onMove(uci) {
    if (s.stage === "list") list(uci);
    else if (s.stage === "choose") choose(uci);
    else if (s.stage === "reply") expect(uci);
    else refresh();
  },
  leave: () => watch.pause(),
  async enter(query) {
    s.item = query.get("item");
    buttons.label("next", s.item ? "Go on" : "Next");
    await load(query.get("board"));
  },
});

async function load(id) {
  s.visit += 1;
  const { visit } = s;
  Object.assign(s, { chess: null, r: null, listed: [], chosen: null, reply: null });
  stage("wait");
  say("Loading…");
  feedback.className = "feedback hidden";
  listNote.textContent = "";
  const data = await api(id ? `/api/thinking/${encodeURIComponent(id)}` : "/api/thinking/next");
  if (visit !== s.visit) return;
  summary(data.summary);
  s.q = data.question;
  if (!s.q) {
    say("You have shown your thinking on every board there is.");
    stage("over");
    return;
  }
  watch.restart();
  toList();
}

// ── The four steps ───────────────────────────────────────────────────────
const who = (letter) => (letter === "w" ? "White" : "Black");
const sanOf = (uci) => { const move = play(chessAt(s.q.fen), uci); return move ? move.san : uci; };

function atStart() {
  Object.assign(s, { chess: chessAt(s.q.fen), lastMove: lastOf(s.q.last_uci), chosen: null, reply: null });
  s.shapes = s.listed.map((uci) => arrow(uci, "blue"));
  listNote.textContent = s.listed.length ? `Your list: ${s.listed.map(sanOf).join(", ")}` : "";
}

function toList() {
  atStart();
  say(`You are ${who(s.q.side_to_move)}. Play every move worth a look, up to ${s.q.most}. Play one again to take it off.`);
  stage("list");
}

function list(uci) {
  if (s.listed.includes(uci)) s.listed = s.listed.filter((x) => x !== uci);
  else if (s.listed.length < s.q.most) s.listed.push(uci);
  else { atStart(); say(`${s.q.most} is the most. Play one again to take it off.`); refresh(); return; }
  toList();
}

function toChoice() {
  atStart();
  if (s.listed.length === 1) { choose(s.listed[0]); return; }
  say("Now play the one you choose.");
  stage("choose");
}

function choose(uci) {
  if (!s.listed.includes(uci)) { say(`${sanOf(uci)} is not on your list. Choose one that is, or take the list back.`); refresh(); return; }
  s.chosen = uci;
  const move = play(s.chess, uci);
  sound(move);
  s.lastMove = lastOf(uci);
  s.shapes = [];
  if (s.chess.isGameOver()) { askSure(); return; }
  say(`You play ${move.san}. What does ${who(s.chess.turn())} answer? Play the best move for them.`);
  stage("reply");
}

function expect(uci) {
  const move = play(s.chess, uci);
  if (!move) { refresh(); return; }
  s.reply = uci;
  sound(move);
  s.lastMove = lastOf(uci);
  askSure();
}

function askSure() {
  say(`How sure are you that ${sanOf(s.chosen)} is right?`);
  stage("sure");
}

// ── What went wrong ──────────────────────────────────────────────────────
async function send(sure) {
  stage("wait");
  try {
    s.r = await api(`/api/thinking/${s.q.id}`, {
      method: "POST", body: { listed: s.listed, chosen: s.chosen, reply: s.reply, sure, seconds: watch.seconds() },
    });
  } catch (error) { say(error.message); stage("sure"); return; }
  const { r } = s;
  watch.restart();
  const [title, why] = verdict(r);
  say(title);
  feedback.className = `feedback ${r.cause ? "fail" : "pass"}`;
  feedback.innerHTML = `<p>${escapeHtml(why)}</p>
    ${r.cause && r.sure === "sure" ? "<p>You were sure. That is the moment for one last check: what is their best answer?</p>" : ""}
    ${r.rule ? `<p class="session-rule"><span>Next time</span>${escapeHtml(r.rule)}</p>` : ""}
    <p class="hint">${escapeHtml(r.about)}</p>`;
  listNote.textContent = `Your list: ${r.listed.map((m) => `${m.san} ${m.loss ? `(costs ${m.loss})` : "(right)"}`).join(", ")}`;
  summary(r.summary);
  best();
}

function verdict(r) {
  const chosen = r.chosen_san;
  const answer = r.reply_san;
  if (r.right) {
    if (r.expected === false) return [`${chosen} is right.`, `But the answer to count on is ${answer}, not the one you expected.`];
    return [`${chosen} is right.`, r.expected ? `And ${answer} is the best answer, as you expected.` : "You had it on your list, and you chose it."];
  }
  if (r.close) {
    return [`${chosen} is playable, but ${r.best_san} is better.`, `It costs ${r.loss} points. That is no mistake, so it is not counted as one.`];
  }
  const had = r.listed.find((m) => !m.loss);
  const cost = `${chosen} costs ${r.loss} points${answer ? `, because of ${answer}` : ""}.`;
  if (r.cause === "unseen") return [cost, `The right move, ${r.best_san}, was not on your list.`];
  const right = had.san;
  if (r.cause === "reply") return [cost, `You had ${right} on your list, and it was right. You chose ${chosen} without expecting ${answer}.`];
  return [cost, r.expected ? `You saw ${answer} coming and played ${chosen} all the same. ${right}, also on your list, was right.`
    : `You had ${right} on your list, and it was right.`];
}

async function run(fen, line, shapes) {
  s.visit += 1;
  const { visit } = s;
  Object.assign(s, { chess: chessAt(fen), lastMove: undefined, shapes });
  stage("done");
  await playLine(s.chess, line, {
    still: () => visit === s.visit && s.stage === "done" && isShowing("thinking"),
    onStep: (move) => { s.lastMove = lastOf(uciOf(move)); s.shapes = []; },
  });
}

// Not awaited: the next button may be pressed while a line is still playing.
const best = () => void run(s.q.fen, s.r.line_uci, [arrow(s.r.best_uci, "green")]);
const mine = () => void run(s.q.fen, [s.r.chosen_uci, s.r.reply_uci], [arrow(s.r.chosen_uci, "red")]);

function summary({ asked, right, close, causes, usual, expected, sure }) {
  const missed = asked - right - close;
  el("thinking-summary").innerHTML = !asked ? `<p class="hint">After about 100 boards this names the step where your thinking usually breaks.</p>`
    : `<h3>Where it breaks</h3>
      <p>${right} of ${asked} right.${close ? ` ${close} close, with no mistake.` : ""}${missed ? " The mistakes, by the first step that went wrong:" : ""}</p>
      ${missed ? `<ul class="thinking-causes">${causes.map((c) => `<li><span>${escapeHtml(c.name[0].toUpperCase() + c.name.slice(1))}</span>
        <strong>${c.times}</strong><progress max="${missed}" value="${c.times}" aria-hidden="true"></progress></li>`).join("")}</ul>` : ""}
      <p>${usual ? (usual.level === "clear" ? `Your usual one is clear: ${escapeHtml(usual.name)}.` : `It leans one way, but could still be chance: ${escapeHtml(usual.name)}.`)
    : missed ? "Too few to say which one is usual. About 100 boards are enough for a strong habit." : ""}</p>
      <p class="hint">${expected.asked ? `You expected the best answer ${expected.right} of ${expected.asked} times. ` : ""}${
  Object.entries(SURE).filter(([key]) => sure[key].asked).map(([key, name]) => `${name}: right ${sure[key].right} of ${sure[key].asked}.`).join(" ")}</p>`;
}

async function act(what) {
  if (what === "listed") return toChoice();
  if (what === "back") return toList();
  if (what in SURE) return send(what);
  if (what === "best") return best();
  if (what === "mine") return mine();
  if (what === "next" && !s.item) return load(null);
  return backToSession(s.item, watch.seconds());
}
stage("wait");
