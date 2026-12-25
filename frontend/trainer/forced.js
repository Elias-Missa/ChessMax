/* Forced Lines: enter the whole line, both sides, before anything is checked. */

import {
  Chess, api, chessAt, colorName, el, escapeHtml, isShowing, lastOf, play, playLine, refresh,
  registerView, sanLine, sanText, sound, uciOf,
} from "./core.js";

const s = { puzzle: null, chess: null, line: [], done: false, busy: false, lastMove: undefined };
const ui = {};
for (const id of ["ply-count", "rating", "entered", "line", "undo", "reset", "submit", "next", "feedback", "total", "passed", "streak", "streak-badge"]) {
  ui[id] = el(`forced-${id}`);
}

registerView("forced", {
  tagline: "See the whole line before you touch a piece.",
  emptyNote: "No puzzle loaded.",
  position: () => s.chess && {
    chess: s.chess,
    orientation: colorName(s.puzzle.side_to_move),
    movable: s.done || s.busy || s.line.length >= s.puzzle.ply_count ? null : "both",
    lastMove: s.lastMove,
  },
  onMove(uci) {
    const move = play(s.chess, uci);
    if (move) { sound(move); s.line.push(uci); s.lastMove = lastOf(uci); }
    render();
  },
  async enter() {
    totals(await api("/api/forced/summary"));
    if (!s.puzzle) await next();
  },
});

async function next() {
  if (s.busy) return;
  s.busy = true;
  render();  // moves entered on the old board would be lost when the new one comes
  try {
    s.puzzle = await api("/api/forced/next");
    s.done = false;
    ui.feedback.className = "feedback hidden";
    reset();
  } catch (error) {
    ui.feedback.className = "feedback fail";
    ui.feedback.textContent = error.message;
  }
  s.busy = false;
  render();
}

function reset() {
  s.chess = chessAt(s.puzzle.fen);
  s.line = [];
  s.lastMove = undefined;
}

function render() {
  ui.next.disabled = s.busy;
  if (!s.puzzle) return;
  const { ply_count: count } = s.puzzle;
  const mine = Math.ceil(count / 2);
  ui["ply-count"].textContent = `${mine} of yours, ${count - mine} repl${count - mine === 1 ? "y" : "ies"}`;
  ui.rating.textContent = s.puzzle.rating;
  ui.entered.textContent = `${s.line.length} / ${count}`;
  ui.undo.disabled = ui.reset.disabled = s.done || !s.line.length;
  ui.submit.disabled = s.done || s.busy || s.line.length !== count;
  const entered = sanLine(new Chess(s.puzzle.fen), s.line);
  ui.line.innerHTML = Array.from({ length: count }, (_, i) => {
    const who = i % 2 ? "opp" : "you";
    return entered[i]
      ? `<li class="forced-ply ${who}"><span class="ply-num">${entered[i].label}</span>${escapeHtml(entered[i].san)}</li>`
      : `<li class="forced-ply pending">${i % 2 ? "their reply" : "your move"}</li>`;
  }).join("");
  refresh();
}

ui.undo.addEventListener("click", () => {
  s.line.pop();
  s.chess.undo();
  s.lastMove = lastOf(s.line.at(-1));
  render();
});
ui.reset.addEventListener("click", () => { reset(); render(); });
ui.next.addEventListener("click", next);
ui.submit.addEventListener("click", async () => {
  s.busy = true;
  ui.submit.textContent = "Checking…";
  render();
  try {
    const result = await api(`/api/forced/${s.puzzle.position_id}/submit`, {
      method: "POST", body: { line: s.line },
    });
    s.done = true;
    totals(result.summary);
    feedback(result);
    const { puzzle } = s;
    s.chess = chessAt(puzzle.fen);
    s.lastMove = undefined;
    s.busy = false;
    render();
    await playLine(s.chess, result.solution_uci, {
      still: () => s.puzzle === puzzle && isShowing("forced"),
      onStep: (move) => { s.lastMove = lastOf(uciOf(move)); },
    });
  } catch (error) {
    ui.feedback.className = "feedback fail";
    ui.feedback.textContent = error.message;
  } finally {
    s.busy = false;
    ui.submit.textContent = "Check line";
    render();
  }
});

const ICON = { match: "✓", acceptable: "≈", wrong: "✗", missing: "✗", not_reached: "·" };

function feedback(result) {
  const answer = sanText(sanLine(new Chess(s.puzzle.fen), result.solution_uci));
  const rows = result.verdicts.map((v) => (
    `<li class="verdict ${v.verdict}"><span class="verdict-icon" aria-hidden="true">${ICON[v.verdict] || "·"}</span> `
    + `${escapeHtml(v.user_san || v.user_uci || "—")}`
    + (v.verdict === "wrong" && v.expected_san ? ` <span class="expected">best: ${escapeHtml(v.expected_san)}</span>` : "")
    + (v.note ? ` <span class="note">${escapeHtml(v.note)}</span>` : "") + "</li>")).join("");
  ui.feedback.className = `feedback ${result.passed ? "pass" : "fail"}`;
  ui.feedback.innerHTML = `<p><strong>${result.passed ? "You saw it all." : "Not the forced line."}</strong> `
    + `${result.matched_plies} of ${result.total_plies} moves right.</p>`
    + `<ul class="verdict-list">${rows}</ul><p>The line: <strong>${escapeHtml(answer)}</strong></p>`;
}

function totals(summary) {
  for (const key of ["total", "passed", "streak"]) ui[key].textContent = summary[key];
  ui["streak-badge"].textContent = `streak ${summary.streak}`;
  ui["streak-badge"].classList.toggle("hot", summary.streak >= 3);
}
