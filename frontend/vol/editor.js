/* The position editor: set up any position and see its evaluation, its
 * volatility and why. */

import { drawArrows } from "./arrows.js";
import {
  board, onEditorChange, orientation, setBarsLoading, showEval, showLines, showVolatility,
} from "./board.js";
import { renderExplain } from "./explain.js";
import { flip, lineMate, turnOf } from "./format.js";

const { api } = window.ChessMax;
const byId = (id) => document.getElementById(id);
const fenInput = byId("fenInput");
const status = byId("editorStatus");
const START = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
const DELAY_MS = 450;

let active = false;
let timer = null;
let running = null;
let result = null; // {fen, volatility} on screen

/** chess.js loads boards without kings, and a side that left its king in check. */
function valid(fen) {
  try {
    const placement = fen.split(" ")[0];
    if (placement.split("K").length !== 2 || placement.split("k").length !== 2) return false;
    if (!new window.Chess().load(fen)) return false;
    const other = new window.Chess();
    other.load(`${placement} ${turnOf(fen) === "w" ? "b" : "w"} - - 0 1`);
    return !other.in_check();
  } catch {
    return false;
  }
}
const parts = () => fenInput.value.trim().split(/\s+/);

/** Castling stays possible only while king and rook are on their squares. */
function castling(placement) {
  const at = window.Chessboard.fenToObj(placement);
  const has = (square, piece) => at[square] === piece;
  return [
    ["K", "e1", "wK", "h1", "wR"], ["Q", "e1", "wK", "a1", "wR"],
    ["k", "e8", "bK", "h8", "bR"], ["q", "e8", "bK", "a8", "bR"],
  ].filter(([, king, k, rook, r]) => has(king, k) && has(rook, r)).map(([right]) => right).join("") || "-";
}

/** Any edit makes the old en-passant square and clocks meaningless. */
function setFen(placement, turn) {
  fenInput.value = `${placement} ${turn} ${castling(placement)} - 0 ${Math.max(1, Number(parts()[5]) || 1)}`;
  changed();
}

function changed() {
  const fen = fenInput.value.trim();
  const turn = turnOf(fen);
  for (const [id, side] of [["turnWhite", "w"], ["turnBlack", "b"]]) {
    byId(id).classList.toggle("active", turn === side);
    byId(id).setAttribute("aria-checked", String(turn === side));
  }
  clearTimeout(timer);
  running?.abort();
  result = null;
  paint();
  const ok = valid(fen);
  status.textContent = ok ? "" : "This position is not possible: each side needs one king, and the side that just moved cannot be in check.";
  if (ok && active && byId("autoAnalyze").checked) timer = setTimeout(analyze, DELAY_MS);
}

function paint() {
  const vol = result?.volatility;
  const turn = turnOf(result?.fen || fenInput.value);
  const best = vol?.top_lines?.[0];
  showEval(vol ? flip(vol.best_eval_cp, turn) : null, flip(lineMate(best), turn));
  showVolatility(vol?.score, {
    reason: vol?.reason, decided: vol?.decided,
    split: vol?.recurse_depth_used > 0 && vol.raw_cp > 0 && vol.local_raw_cp != null
      ? Math.max(0, Math.min(1, vol.local_raw_cp / vol.raw_cp)) : null,
  });
  showLines(byId("topLinesList"), vol?.top_lines, turn);
  renderExplain(vol);
  paintArrow();
}

export function paintArrow() {
  const best = result?.volatility.top_lines?.[0];
  drawArrows(best && byId("arrowToggle").checked ? [{ uci: best.uci, color: "var(--arrow-best)" }] : [], orientation());
}

async function analyze() {
  const fen = fenInput.value.trim();
  if (!valid(fen)) return;
  running?.abort();
  const mine = new AbortController();
  running = mine;
  setBarsLoading(true);
  status.textContent = "Analyzing…";
  const ask = (body) => api("/analyze/fen", { method: "POST", body: { fen, ...body }, signal: mine.signal });
  try {
    // A shallow look first, so the evaluation shows at once.
    const full = ask({ deep: byId("deepToggle").checked });
    ask({ deep: false, depth: 8, multipv: 1, recurse_depth: 0 }).then((quick) => {
      if (mine === running && !result) showEval(flip(quick.volatility.best_eval_cp, turnOf(fen)), null);
    }).catch(() => {});
    const { volatility } = await full;
    if (mine !== running) return;
    result = { fen, volatility };
    paint();
    status.textContent = "";
  } catch (error) {
    if (error.name !== "AbortError") status.textContent = error.message;
  } finally {
    if (mine === running) { setBarsLoading(false); running = null; }
  }
}

function load(fen) {
  board.position(fen.split(" ")[0]);
  board.setLastMove(null, null);
  changed();
}

export function showEditor() {
  active = true;
  load(fenInput.value.trim());
}
export function leaveEditor() {
  active = false;
  clearTimeout(timer);
  running?.abort();
}

onEditorChange(() => setFen(board.fen(), turnOf(fenInput.value)));
byId("btnStart").addEventListener("click", () => { fenInput.value = START; load(START); });
byId("btnClear").addEventListener("click", () => {
  board.clear();
  setFen(board.fen(), turnOf(fenInput.value));
});
byId("btnFlip").addEventListener("click", () => { board.flip(); setTimeout(paintArrow); });
byId("btnAnalyzeFen").addEventListener("click", () => void analyze());
byId("deepToggle").addEventListener("change", () => void analyze());
byId("arrowToggle").addEventListener("change", paintArrow);
byId("turnWhite").addEventListener("click", () => setFen(parts()[0], "w"));
byId("turnBlack").addEventListener("click", () => setFen(parts()[0], "b"));
fenInput.addEventListener("change", () => {
  if (valid(fenInput.value.trim())) load(fenInput.value.trim());
  else changed();
});
byId("copyFen").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(fenInput.value);
    status.textContent = "FEN copied.";
  } catch {
    fenInput.select();
    status.textContent = "Press Ctrl or Cmd and C to copy the selected FEN.";
  }
});
