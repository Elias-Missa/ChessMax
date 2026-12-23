/* Practice: play through your own lines. Moves you know are played for you,
 * new ones are shown first and asked at once afterwards, and a missed move
 * comes back before the line is over. */

import {
  api, arrow, buildLink, count, escapeHtml, lineText, makeBoard, percent, post, sound, wait,
} from "./board.js";

const REPLY_MS = 380;
const LEAD_IN = 2; // moves shown before the first question
const MODES = [["mix", "Due and new"], ["due", "Due only"], ["learn", "New only"], ["all", "Everything"]];

export function practiceView(root) {
  root.innerHTML = `
    <div class="op-two">
      <div class="op-boardcol"><div data-el="board"></div></div>
      <div class="op-panel">
        <header><p class="op-note" data-el="scope"></p><h1 data-el="title">Practice</h1></header>
        <div class="op-meter" data-el="meter"><i></i></div>
        <p class="op-note" data-el="progress"></p>
        <p class="op-line" data-el="line"></p>
        <div class="op-says" data-el="says" role="status" aria-live="polite"></div>
        <p class="op-row" data-el="buttons"></p>
        <form class="op-row op-foot" data-el="form"></form>
      </div>
    </div>`;
  const ui = Object.fromEntries(Array.from(root.querySelectorAll("[data-el]"), (n) => [n.dataset.el, n]));
  const board = makeBoard(ui.board, (uci) => void answer(uci));
  let scope = {};
  let visit = 0; // everything that waits checks that it is still the same session
  let s = null;

  async function enter(query) {
    scope = Object.fromEntries(["mode", "color", "opening", "fen"].map((k) => [k, query.get(k)]).filter(([, v]) => v));
    await start();
  }

  async function start() {
    const mine = ++visit;
    s = null;
    says("Loading…");
    ui.buttons.innerHTML = "";
    const session = await api(`/api/opening-book/session?${new URLSearchParams(scope)}`);
    if (mine !== visit) return;
    drawForm();
    if (!session.asked) { nothing(session); return; }
    s = {
      runs: session.runs, total: session.asked, done: 0, right: 0, missed: [], run: 0,
      ply: 0, move: null, state: "wait", redo: null, hint: 0, waiting: session.waiting,
    };
    await run(mine);
  }

  function nothing({ waiting, saved }) {
    board.draw({ fen: "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1", movable: false });
    ui.title.textContent = "Nothing to practise now";
    ui.progress.textContent = ui.line.textContent = "";
    ui.meter.classList.add("hidden");
    if (!saved) {
      ui.title.textContent = "No moves to practise yet";
      says("Practice asks for the moves in your repertoire. Build one from your own games, import one, or pick the moves yourself.");
      ui.buttons.innerHTML = '<a class="op-primary" href="/openings">Start your repertoire</a>';
      return;
    }
    says(waiting.due || waiting.new ? "Other moves are waiting; choose “Due and new” below."
      : "Every move here is remembered. Come back when one is due, or add more.");
    ui.buttons.innerHTML = `<a class="op-primary" href="${buildLink(scope.color || "white")}">Add moves</a>
      ${scope.mode === "all" ? "" : '<button type="button" class="op-ghost" data-do="all">Practise everything anyway</button>'}`;
  }

  // ── Playing a line ───────────────────────────────────────────────────────

  const moves = () => s.runs[s.run].moves;
  const asks = (move, i) => (s.redo ? s.redo.has(i) : move.ask);

  async function run(mine) {
    const { color, opening } = s.runs[s.run];
    ui.meter.classList.remove("hidden");
    ui.title.textContent = opening;
    ui.scope.textContent = `You are ${color === "white" ? "White" : "Black"}`;
    const first = moves().findIndex(asks);
    s.ply = Math.max(0, first - LEAD_IN);
    s.again = new Set();
    show();
    await wait(REPLY_MS);
    if (mine === visit) await forward(mine);
  }

  /** Play what is not asked, up to the next question or the end of the line. */
  async function forward(mine) {
    const list = moves();
    while (s.ply < list.length && !asks(list[s.ply], s.ply)) {
      if (!list.slice(s.ply).some((m, i) => asks(m, s.ply + i))) { s.ply = list.length; break; }
      sound(true);
      s.ply += 1;
      show();
      await wait(REPLY_MS);
      if (mine !== visit) return;
    }
    if (s.ply >= list.length) { await endOfLine(mine); return; }
    s.move = list[s.ply];
    s.hint = 0;
    // A new move is shown once, then asked when the line comes round again.
    s.state = s.move.new && !s.redo ? "teach" : "ask";
    if (s.state === "teach") {
      says(`<b>New move: ${escapeHtml(s.move.san)}</b>${note(s.move.note)}<span>Play it on the board.</span>`);
      show([arrow(s.move.uci, "green")]);
    } else {
      says(`<b>Your move</b>${s.move.missed ? "<span>You missed this one before.</span>" : ""}`);
      show();
    }
    buttons();
  }

  async function endOfLine(mine) {
    if (s.again.size) {
      s.redo = s.again;
      says("<b>Once more, from memory.</b>");
      ui.buttons.innerHTML = "";
      await wait(700);
      if (mine === visit) await run(mine);
      return;
    }
    s.redo = null;
    s.run += 1;
    if (s.run < s.runs.length) { await run(mine); return; }
    finish();
  }

  async function answer(uci) {
    if (!s || !["ask", "teach", "fix"].includes(s.state)) return;
    const mine = visit;
    const { move, state } = s;
    const right = move.accepted.includes(uci);
    if (state !== "ask") {
      if (uci !== move.uci) { show([arrow(move.uci, "green")]); return; }
      s.again.add(s.ply);
      await next(mine);
      return;
    }
    // Asked again after a miss: the first answer is the one that counted.
    const counts = move.new ? !move.counted : !s.redo;
    if (right) {
      if (counts) { move.counted = true; record(move, uci, s.hint > 0); tally(move, !s.hint); }
      if (s.hint) s.again.add(s.ply);
      if (uci !== move.uci) says(`<b>Also yours.</b><span>This line goes on with ${escapeHtml(move.san)}.</span>`);
      else says("<b class=\"is-good\">Right</b>");
      await next(mine);
      return;
    }
    s.state = "fix";
    s.again.add(s.ply);
    says(`<b class="is-bad">Your move here is ${escapeHtml(move.san)}</b>${note(move.note)}<span data-el="why"></span><span>Play it to go on.</span>`);
    show([arrow(uci, "red"), arrow(move.uci, "green")]);
    ui.buttons.innerHTML = "";
    if (!counts) return;
    move.counted = true;
    const result = await record(move, uci, false);
    // A move as good as the saved one, where the line ends, costs nothing.
    tally(move, false, result && !result.counted);
    if (mine !== visit || s.move !== move || s.state !== "fix" || !result?.also_good) return;
    ui.says.querySelector('[data-el="why"]').textContent = result.counted
      ? `${result.played_san} is as good, but your next moves follow ${move.san}.`
      : `${result.played_san} is as good, so this does not count against you.`;
  }

  async function next(mine) {
    sound(true);
    s.state = "wait";
    s.ply += 1;
    show();
    buttons();
    await wait(REPLY_MS);
    if (mine === visit) await forward(mine);
  }

  const record = (move, uci, hinted) => post("/api/opening-book/answer", {
    color: s.runs[s.run].color, fen: move.fen, uci, hinted,
  }).catch(() => { ui.progress.textContent = "The last answer was not saved. Check the connection."; return null; });

  function tally(move, right, free = false) {
    s.done += 1;
    s.right += right || free ? 1 : 0;
    if (!right && !free) {
      s.missed.push({ color: s.runs[s.run].color, san: move.san, path: moves().slice(0, s.ply).map((m) => m.uci), base: moves()[0].fen });
    }
    progress();
  }

  function hint() {
    if (s.state !== "ask") return;
    s.hint += 1;
    show([s.hint > 1 ? arrow(s.move.uci, "green") : { orig: s.move.uci.slice(0, 2), brush: "green" }]);
    says(s.hint > 1 ? `<b>${escapeHtml(s.move.san)}</b>${note(s.move.note)}` : "<b>This piece moves.</b>");
    buttons();
  }

  function finish() {
    s.state = "over";
    ui.title.textContent = "Done";
    ui.scope.textContent = ui.line.textContent = "";
    says(`<b>${s.right} of ${s.total} right first time${s.total ? ` (${percent(s.right / s.total)})` : ""}</b>
      ${s.missed.length ? `<ul class="op-list">${s.missed.map((m) => `<li><a href="${buildLink(m.color, m.path, m.base)}">
        <span class="op-list-name">${escapeHtml(m.san)}</span><span class="op-note">${escapeHtml(m.path.length ? `after ${lineText(m.path, m.base)}` : "your first move")}</span></a></li>`).join("")}</ul>
        <span>${s.missed.length === 1 ? "It comes" : "They come"} back tomorrow.</span>` : "<span>Nothing missed.</span>"}`);
    ui.buttons.innerHTML = `<button type="button" class="op-primary" data-do="again">Next session</button>
      <a class="op-ghost" href="/openings">Your openings</a>`;
  }

  // ── Drawing ──────────────────────────────────────────────────────────────

  const note = (text) => (text ? `<q>${escapeHtml(text)}</q>` : "");
  function says(html) { ui.says.innerHTML = html; }

  function show(shapes = []) {
    const list = moves();
    const before = list[s.ply - 1];
    const fen = list[s.ply] ? list[s.ply].fen : after(before);
    board.draw({
      fen, orientation: s.runs[s.run].color, movable: ["ask", "teach", "fix"].includes(s.state),
      last: before?.uci, shapes,
    });
    ui.line.textContent = s.ply ? lineText(list.slice(0, s.ply).map((m) => m.uci), list[0].fen) : "";
    progress();
  }

  function after(move) {
    const chess = new window.Chess(move.fen);
    window.ChessMax.play(chess, move.uci);
    return chess.fen();
  }

  function progress() {
    ui.meter.firstElementChild.style.width = percent(s.done / s.total);
    ui.progress.textContent = `${s.done} of ${count(s.total, "move")}${s.missed.length ? ` · ${s.missed.length} missed` : ""}`;
  }

  function buttons() {
    ui.buttons.innerHTML = s.state === "ask"
      ? `<button type="button" class="op-ghost" data-do="hint">${s.hint ? "Show the move" : "Hint"}</button>` : "";
  }

  function drawForm() {
    ui.form.innerHTML = `
      <label>Moves <select name="mode">${MODES.map(([v, t]) => `<option value="${v}"${v === (scope.mode || "mix") ? " selected" : ""}>${t}</option>`).join("")}</select></label>
      <label>Side <select name="color">${[["", "Both"], ["white", "White"], ["black", "Black"]].map(([v, t]) => (
    `<option value="${v}"${v === (scope.color || "") ? " selected" : ""}>${t}</option>`)).join("")}</select></label>
      ${scope.opening || scope.fen ? `<span class="op-tag">${escapeHtml(scope.opening || "From one position")}
        <button type="button" class="op-icon" data-do="wide" aria-label="Practise all openings">✕</button></span>` : ""}`;
  }

  function change(next) {
    scope = Object.fromEntries(Object.entries(next).filter(([, v]) => v));
    history.replaceState(history.state, "", `/openings/practice?${new URLSearchParams(scope)}`);
    void start();
  }

  ui.form.addEventListener("submit", (event) => event.preventDefault());
  ui.form.addEventListener("change", () => change({
    ...scope, mode: ui.form.elements.mode.value, color: ui.form.elements.color.value,
  }));
  root.addEventListener("click", (event) => {
    const what = event.target.closest("[data-do]")?.dataset.do;
    if (what === "hint") hint();
    if (what === "again") void start();
    if (what === "all") change({ ...scope, mode: "all" });
    if (what === "wide") change({ ...scope, opening: null, fen: null });
  });

  return { enter, leave: () => { visit += 1; s = null; } };
}
