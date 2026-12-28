/* What a coach sentence can put on a board: the moves that prove it, or, when
 * there is no short reason, two positions to choose between. */

import { orientation, showPosition } from "./board.js";
import { moveLabel, turnOf } from "./format.js";

const { escapeHtml } = window.ChessMax;
const box = document.getElementById("reviewShows");
const STEP_MS = 900;
const OPEN = { line: "Show the moves", positions: "Compare two positions" };

let on = null; // what is open: {lines, enter, timer}
let offered = null;

export const isShowing = () => Boolean(on);

export function stopShowing() {
  clearTimeout(on?.timer);
  on = null;
}

/** Put the button for this move on the card. `side` is the player's colour, `enter`
 * runs before the large board leaves the game, and `leave` brings it back. */
export function offerShows(ply, side, enter, leave) {
  stopShowing();
  const shows = ply.review?.shows;
  offered = shows && { ply, shows, side, enter, leave };
  box.classList.toggle("hidden", !shows);
  box.innerHTML = shows
    ? `<button type="button" class="btn" data-open aria-expanded="false">${OPEN[shows.kind]}</button><div></div>` : "";
}

function open() {
  const { ply, shows, side } = offered;
  const [button, body] = box.children;
  button.setAttribute("aria-expanded", "true");
  button.textContent = "Back to the game";
  if (shows.kind === "line") {
    on = { lines: [frames(shows.fen, shows.line)] };
    body.innerHTML = movesHtml(0);
    offered.enter();
    showPosition(shows.fen);
    toBoard();
    playOn(0);
    return;
  }
  on = { lines: [] };
  const pair = Math.random() < 0.5 ? ["better", "played"] : ["played", "better"];
  body.innerHTML = `<p>These come a few moves later: one after the better move, one after the move played.
      Which would you rather play as ${side === "white" ? "White" : "Black"}?</p>
    <div class="shows-pair">${pair.map((name, i) => `<button type="button" data-pick="${name}" aria-pressed="false">
      <span class="cg-wrap" aria-hidden="true"></span><span data-name>Position ${i + 1}</span></button>`).join("")}</div><div></div>`;
  body.querySelectorAll("[data-pick]").forEach((choice) => {
    window.Chessground(choice.firstElementChild, {
      fen: shows[choice.dataset.pick].fen, orientation: orientation(), viewOnly: true, coordinates: false,
    });
  });
}

/** The answer: what the engine thinks of both, and how each came about. After it, a
 * choice puts that position on the large board. */
function pick(name) {
  const { ply, shows, side } = offered;
  const [, body] = box.children;
  if (on.lines.length) {
    const line = name === "better" ? 0 : 1;
    step(line, on.lines[line].length - 1);
    toBoard();
    return;
  }
  const mine = (turnOf(ply.fenBefore) === "w" ? "white" : "black") === side;
  const chance = (which) => Math.round(100 * (mine ? shows[which].chance : 1 - shows[which].chance));
  const other = name === "better" ? "played" : "better";
  on.lines = ["better", "played"].map((which) => frames(ply.fenBefore, shows[which].line));
  body.querySelectorAll("[data-pick]").forEach((choice) => {
    const which = choice.dataset.pick;
    choice.setAttribute("aria-pressed", String(which === name));
    choice.classList.toggle("is-better", chance(which) > chance(which === "better" ? "played" : "better"));
    choice.querySelector("[data-name]").textContent = `After ${shows[which].line[0]}: ${chance(which)}%`;
  });
  body.lastElementChild.innerHTML = `<p>${chance(name) > chance(other) ? "Yes." : "The other one is better."}
    ${side === "white" ? "White" : "Black"}’s winning chances are ${chance(name)}% in the one you chose and ${chance(other)}%
    in the other. Choose a position or a move to see it on the large board.</p>${movesHtml(0)}${movesHtml(1)}`;
}

/** A line as positions, as far as it can be replayed. */
function frames(fen, line) {
  const chess = new window.Chess(fen);
  const out = [];
  for (const san of line) {
    const label = moveLabel(chess.fen());
    let move = null;
    try { move = chess.move(san); } catch { /* the line ends here */ }
    if (!move) break;
    out.push({
      san, uci: move.from + move.to, fen: chess.fen(),
      text: out.length && move.color === "b" ? san : `${label}${san}`,
    });
  }
  return out;
}

const movesHtml = (line) => `<div class="shows-line" role="group" aria-label="Moves after ${escapeHtml(on.lines[line][0].san)}">
  ${on.lines[line].map((f, i) => `<button type="button" data-line="${line}" data-step="${i}">${escapeHtml(f.text)}</button>`).join("")}</div>`;

function step(line, at) {
  const frame = on.lines[line][at];
  offered.enter();
  showPosition(frame.fen, frame.uci);
  if (window.LichessAudio) window.LichessAudio.playMove({ san: frame.san });
  for (const button of box.querySelectorAll("[data-step]")) {
    button.toggleAttribute("aria-current", button.dataset.line === String(line) && button.dataset.step === String(at));
  }
}

/** On a phone the large board may be scrolled away, or under the menu. */
function toBoard() {
  const { top, bottom } = document.getElementById("volBoard").getBoundingClientRect();
  const menu = document.getElementById("game-review-subnav").getBoundingClientRect().bottom;
  if (top < Math.max(0, menu) || bottom > window.innerHeight) window.scrollTo({ top: 0, behavior: "smooth" });
}

function playOn(at) {
  if (at >= on.lines[0].length) return;
  on.timer = setTimeout(() => {
    // Another page may have taken the place of this one.
    if (!box.offsetParent) return;
    step(0, at);
    playOn(at + 1);
  }, STEP_MS);
}

box.addEventListener("click", (event) => {
  const button = event.target.closest("button");
  if (!button) return;
  if (button.dataset.pick) pick(button.dataset.pick);
  else if (button.dataset.step) {
    clearTimeout(on.timer);
    step(Number(button.dataset.line), Number(button.dataset.step));
    toBoard();
  } else if (on) {
    offered.leave();
    box.querySelector("[data-open]")?.focus();
  } else open();
});
