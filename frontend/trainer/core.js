/* One board, many modes. Each mode is a view that says what the board should
 * show (`position()`) and what a move means (`onMove(uci)`); this file owns the
 * board, the promotion choice, calculation mode and typed moves. */

import { Chess } from "/vendor/chess.js/dist/esm/chess.js";
import { Chessground } from "/vendor/chessground/dist/chessground.js";

export { Chess };
export const {
  api, escapeHtml, localDay, uciOf, play, dests, sanLine, sanText, formatScore, opponentName, STAND_IN,
} = window.ChessMax;
const { isPromotion, choosePromotion, readMove, announce } = window.ChessMax;

export const REPLY_DELAY_MS = 450;
export const user = { rating: 1500 };
// Until the server says which opponents it has (server/maia.py:offered_ratings).
let ratings = [1100, 1300, 1500, 1700, 1900];

const root = document.getElementById("puzzles-root");
const boardElement = document.getElementById("board");
const boardPanel = root.querySelector(".board-panel");
const emptyNote = document.getElementById("board-empty");
const calcButton = document.getElementById("calc-toggle");
const moveForm = document.getElementById("move-form");
const moveInput = document.getElementById("move-input");
const actions = document.getElementById("board-actions");
const tagline = document.getElementById("topbar-tagline");

const views = new Map();
let current = null;
let flipped = false;
let calc = null; // a Chess of its own while calculating

export const delay = (ms) => new Promise((resolve) => setTimeout(resolve, ms));
export const el = (id) => document.getElementById(id);
export const chessAt = (fen) => new Chess(fen);
export const colorName = (letter) => (letter === "w" ? "white" : "black");
export const isShowing = (name) => current === name;

/** Fill a list of opponents, starting at the one nearest the player. */
export function fillRatings(select) {
  const nearest = ratings.reduce(
    (best, r) => (Math.abs(r - user.rating) < Math.abs(best - user.rating) ? r : best),
  );
  select.innerHTML = ratings.map(
    (r) => `<option value="${r}"${r === nearest ? " selected" : ""}>${r}</option>`,
  ).join("");
}

/** What this server offers, in every list of opponents on the page. */
export function offerRatings(offered) {
  if (offered?.length) ratings = offered;
  root.querySelectorAll("select.maia-ratings").forEach(fillRatings);
}

export const board = Chessground(boardElement, {
  coordinates: true,
  disableContextMenu: true,
  draggable: { showGhost: true },
  drawable: {
    enabled: true,
    brushes: {
      green: { key: "g", color: "#15781B", opacity: 1, lineWidth: 10 },
      red: { key: "r", color: "#882020", opacity: 1, lineWidth: 10 },
      blue: { key: "b", color: "#003088", opacity: 1, lineWidth: 10 },
      yellow: { key: "y", color: "#e68f00", opacity: 1, lineWidth: 10 },
      pink: { key: "p", color: "#ec4899", opacity: 0.9, lineWidth: 10 },
    },
  },
  movable: { free: false, events: { after: onBoardMove } },
});
// Chessground remembers where the board is until something scrolls. The text above it
// changes with every question, and then a tap would land one rank off.
for (const event of ["touchstart", "mousedown"]) {
  document.addEventListener(event, () => board.state.dom.bounds.clear(), { capture: true, passive: true });
}

/** `view`: { tagline, position(), onMove(uci), enter(query), leave() }.
 *  `position()` returns null for an empty board, or
 *  { chess, orientation, movable: "white"|"black"|"both"|null, lastMove, shapes }.
 *  `actions` is an element of buttons shown right under the board, where a thumb
 *  reaches them on a phone without scrolling. */
export function registerView(name, view) {
  views.set(name, { ...view, element: el(`view-${name}`) });
}

const position = () => (current && views.get(current).position ? views.get(current).position() : null);

/** Redraw the board from whatever the current view says. */
export function refresh() {
  if (!current) return;
  const shown = position();
  const empty = !shown;
  boardPanel.classList.toggle("is-empty", empty);
  emptyNote.textContent = empty ? views.get(current).emptyNote || "" : "";
  if (empty) {
    calc = null;
    board.set({ fen: "8/8/8/8/8/8/8/8", lastMove: undefined, movable: { color: undefined, dests: new Map() } });
    board.setAutoShapes([]);
  } else {
    const chess = calc || shown.chess;
    const base = shown.orientation || "white";
    const movable = calc ? "both" : shown.movable || undefined;
    board.set({
      fen: chess.fen(),
      check: chess.inCheck(),
      turnColor: colorName(chess.turn()),
      orientation: flipped ? (base === "white" ? "black" : "white") : base,
      lastMove: calc ? undefined : shown.lastMove,
      movable: { color: movable, dests: movable ? dests(chess) : new Map() },
    });
    board.setAutoShapes(calc ? [] : shown.shapes || []);
  }
  boardPanel.classList.toggle("calc-mode", Boolean(calc));
  calcButton.disabled = empty;
  calcButton.setAttribute("aria-pressed", calc ? "true" : "false");
  calcButton.textContent = calc ? "Stop calculating" : "Calculate";
  moveInput.disabled = empty || (!calc && !shown.movable);
}

async function onBoardMove(from, to) {
  const shown = position();
  if (!shown) return;
  const chess = calc || shown.chess;
  let promotion = "";
  if (isPromotion(chess, from, to)) {
    promotion = await choosePromotion(boardElement, {
      color: colorName(chess.turn()), square: to, orientation: board.state.orientation,
    });
    if (!promotion) { refresh(); return; }
  }
  await submit(`${from}${to}${promotion}`);
}

async function submit(uci) {
  if (calc) {
    const move = play(calc, uci);
    if (move) sound(move);
    refresh();
    return;
  }
  await views.get(current).onMove(uci);
}

export function sound(move) {
  if (window.LichessAudio) window.LichessAudio.playMove({ san: move.san });
  announce(move.san);
}

/** Play a line on `chess`, one move at a time, redrawing after each. */
export async function playLine(chess, ucis, { onStep, still = () => true } = {}) {
  for (const uci of ucis) {
    await delay(REPLY_DELAY_MS + 150);
    if (!still()) return false;
    const move = play(chess, uci);
    if (!move) return false;
    sound(move);
    onStep(move);
    refresh();
  }
  return true;
}

export const arrow = (uci, brush) => ({ orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush });
export const circle = (square, brush) => ({ orig: square, brush });
export const lastOf = (uci) => (uci ? [uci.slice(0, 2), uci.slice(2, 4)] : undefined);

function toggleCalc() {
  const shown = position();
  if (!shown) return;
  calc = calc ? null : new Chess(shown.chess.fen());
  refresh();
}

calcButton.addEventListener("click", toggleCalc);
el("board-flip").addEventListener("click", () => { flipped = !flipped; refresh(); });
document.addEventListener("keydown", (event) => {
  if (event.key === "Escape" && calc) toggleCalc();
});
moveForm.addEventListener("submit", (event) => {
  event.preventDefault();
  const shown = position();
  if (!shown) return;
  const uci = readMove(calc || shown.chess, moveInput.value);
  moveInput.setAttribute("aria-invalid", uci ? "false" : "true");
  if (!uci) { announce("That is not a legal move here."); return; }
  moveInput.value = "";
  void submit(uci);
});

/** The board is sized by what is left below everything stacked above it. */
export function publishHeroHeight() {
  const hero = el("puzzleHero");
  const height = root.dataset.view === "train" ? hero.getBoundingClientRect().height : 0;
  root.style.setProperty("--puzzle-hero-h", `${Math.round(height)}px`);
}
new ResizeObserver(publishHeroHeight).observe(el("puzzleHero"));

export function show(name, query = new URLSearchParams()) {
  if (!views.has(name)) return;
  const previous = current && views.get(current);
  if (previous && current !== name && previous.leave) previous.leave();
  calc = null;
  flipped = false;
  current = name;
  board.setShapes([]);
  root.dataset.view = name;
  publishHeroHeight();
  const view = views.get(name);
  tagline.textContent = view.tagline || "";
  actions.replaceChildren(...(view.actions ? [view.actions] : []));
  boardPanel.classList.toggle("has-actions", Boolean(view.actions));
  views.forEach((v, key) => v.element.classList.toggle("hidden", key !== name));
  refresh();
  Promise.resolve(view.enter ? view.enter(query) : null).then(refresh, (error) => {
    const status = view.element.querySelector("[data-status]");
    if (status) status.textContent = error.message;
  });
  if (window.__onPuzzlesTabChange) window.__onPuzzlesTabChange(name);
}

/** Seconds a view was really looked at: it stops in another tab and in another view. */
export function stopwatch(name) {
  let total = 0;
  let since = null;
  const watched = () => isShowing(name) && document.visibilityState === "visible" && !root.classList.contains("hidden");
  const settle = () => {
    if (since !== null) total += Date.now() - since;
    since = watched() ? Date.now() : null;
  };
  document.addEventListener("visibilitychange", settle);
  return {
    restart() { total = 0; since = watched() ? Date.now() : null; },
    pause: () => { if (since !== null) total += Date.now() - since; since = null; },
    resume: settle,
    seconds() { settle(); return Math.round(total / 1000); },
  };
}

export const goTo = (path) => window.__shellNavigate && window.__shellNavigate(path);
export const leaveTrainer = () => {
  if (calc) toggleCalc();
  const { leave } = views.get(current) || {};
  if (leave) leave();
};
