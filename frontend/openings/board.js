/* The board both the builder and practice use, and the words they share. */

export const {
  api, escapeHtml, play, dests, sanLine, sanText, formatScore, moveBox, announce,
} = window.ChessMax;
const { isPromotion, choosePromotion } = window.ChessMax;
const { Chess, Chessground } = window;

export const START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
export const post = (path, body) => api(path, { method: "POST", body });
export const chessAt = (fen) => new Chess(fen);
export const percent = (share) => `${Math.round(share * 100)}%`;
export const count = (n, one, many = `${one}s`) => `${Number(n).toLocaleString("en")} ${n === 1 ? one : many}`;
export const other = (color) => (color === "white" ? "black" : "white");
export const wait = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

/** 0.083 as "once in 12 games". */
export function often(chance) {
  if (chance == null) return "";
  if (chance >= 0.995) return "every game";
  if (chance >= 0.6) return `${Math.round(chance * 10)} in 10 games`;
  if (chance <= 0) return "almost never";
  return `once in ${Math.max(2, Math.round(1 / chance)).toLocaleString("en")} games`;
}

/** The moves of a line as text, from wherever it starts. */
export const lineText = (moves, base = START) => sanText(sanLine(chessAt(base), moves));

export function buildLink(color, line = [], base = START) {
  const query = new URLSearchParams({ color });
  if (line.length) query.set("line", line.join(","));
  if (base !== START) query.set("from", base);
  return `/openings/build?${query}`;
}

/** White's wins, draws and Black's wins, as one bar. */
export function resultBar(white, draws, black) {
  const total = white + draws + black;
  if (!total) return "";
  const part = (n) => `${((n / total) * 100).toFixed(1)}%`;
  const label = `White wins ${percent(white / total)}, draws ${percent(draws / total)}, Black wins ${percent(black / total)}`;
  return `<span class="op-bar" role="img" aria-label="${label}" title="${label}">`
    + `<i style="width:${part(white)}"></i><i style="width:${part(draws)}"></i><i style="width:${part(black)}"></i></span>`;
}

export function sound(move) {
  const audio = window.LichessAudio;
  if (audio && move) audio.play?.(move.captured ? "capture" : "move");
}

/** A board in `host`. `onMove(uci)` hears of every legal move the player makes. */
export function makeBoard(host, onMove) {
  host.innerHTML = '<div class="op-board cg-wrap"></div>';
  const element = host.firstElementChild;
  let shown = { fen: START, orientation: "white", free: false };
  const ground = Chessground(element, {
    coordinates: true,
    animation: { enabled: true, duration: 160 },
    drawable: { enabled: true, visible: true },
    movable: { free: false, events: { after: moved } },
  });

  async function moved(from, to) {
    const chess = chessAt(shown.fen);
    let uci = from + to;
    if (isPromotion(chess, from, to)) {
      const piece = await choosePromotion(element, {
        color: chess.turn() === "w" ? "white" : "black", square: to, orientation: shown.orientation,
      });
      if (!piece) { draw(shown); return; }
      uci += piece;
    }
    onMove(uci);
  }

  /** `movable`: may the side to move play here. */
  function draw({ fen, orientation = shown.orientation, movable = true, last, shapes = [] }) {
    shown = { fen, orientation, movable, last, shapes };
    // A reply can already be on the board while practice is still waiting.
    // Preserve keyboard focus and accept text only when the move can count.
    box.querySelector("input").readOnly = !movable;
    box.querySelector("button").disabled = !movable;
    const chess = chessAt(fen);
    const turn = chess.turn() === "w" ? "white" : "black";
    ground.set({
      fen, orientation, turnColor: turn, check: chess.in_check(),
      lastMove: last ? [last.slice(0, 2), last.slice(2, 4)] : undefined,
      movable: { free: false, color: movable ? turn : undefined, dests: movable ? dests(chess) : new Map() },
    });
    ground.setAutoShapes(shapes);
  }

  const box = moveBox(host, () => chessAt(shown.fen), (uci) => { if (shown.movable) onMove(uci); });
  return { draw, box, redraw: () => ground.redrawAll(), get fen() { return shown.fen; } };
}

export const arrow = (uci, brush) => ({ orig: uci.slice(0, 2), dest: uci.slice(2, 4), brush });

/** A line at the bottom of the page with one thing to press, gone after a while. */
let toastTimer = 0;
/** Called before every change, so that "Undo" never belongs to the one before. */
export function hideToast() {
  const host = document.getElementById("op-toast");
  if (host) { host.className = ""; host.replaceChildren(); }
}
export function toast(text, action, run) {
  let host = document.getElementById("op-toast");
  if (!host) {
    host = document.createElement("div");
    host.id = "op-toast";
    host.setAttribute("role", "status");
    document.getElementById("openings-root").append(host);
  }
  clearTimeout(toastTimer);
  host.innerHTML = `<span>${escapeHtml(text)}</span>${action ? `<button type="button">${escapeHtml(action)}</button>` : ""}`;
  host.className = "is-shown";
  host.querySelector("button")?.addEventListener("click", () => { hideToast(); void run(); });
  toastTimer = setTimeout(() => { host.className = ""; }, action ? 9000 : 4000);
}
