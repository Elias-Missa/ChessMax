/* The one large board, shared by the review and the position editor, with its
 * bars. In a review pieces cannot be dragged, except while trying a move again. */

import { evalFill, evalText, volColor } from "./format.js";

const { choosePromotion, dests, isPromotion } = window.ChessMax;
const byId = (id) => document.getElementById(id);

let onEdit = () => {};
let onTry = null;
let mode = "review";

export const board = window.Chessboard("volBoard", {
  draggable: true, sparePieces: true, dropOffBoard: "trash", position: "start",
  onChange: () => { if (mode === "editor") onEdit(); },
  onDrop: (source, target, piece, _now, before) => {
    if (mode !== "editor" || source === "spare" || source === target || !window.LichessAudio) return;
    const captured = before[target] && before[target] !== piece;
    window.LichessAudio.playMove({ san: `${piece[1]}${captured ? "x" : ""}${target}` });
  },
});

export const orientation = () => board.orientation();
export const onEditorChange = (handler) => { onEdit = handler; };

/** "editor" lets any piece go anywhere, "review" none. */
export function setBoardMode(next) {
  mode = next;
  onTry = null;
  const free = next === "editor";
  board._cg.set({
    draggable: { enabled: free }, selectable: { enabled: free },
    movable: { free: true, color: free ? "both" : undefined, dests: undefined, showDests: false },
  });
}

/** Let the player make one legal move from `chess`. */
export function askMove(chess, handler) {
  mode = "try";
  onTry = handler;
  const color = chess.turn() === "w" ? "white" : "black";
  board._cg.set({
    fen: chess.fen(), turnColor: color, lastMove: undefined,
    draggable: { enabled: true }, selectable: { enabled: true },
    movable: {
      free: false, color, dests: dests(chess), showDests: true,
      events: {
        after: async (from, to) => {
          let piece = "";
          if (isPromotion(chess, from, to)) {
            piece = await choosePromotion(document.querySelector("#volBoard .cb-board-wrap"), {
              color, square: to, orientation: orientation(),
            });
          }
          if (!onTry) return;
          if (piece === null) askMove(chess, handler);
          else onTry(`${from}${to}${piece}`);
        },
      },
    },
  });
}

export function showPosition(fen, move) {
  board.position(fen.split(" ")[0]);
  if (move) board.setLastMove(move.slice(0, 2), move.slice(2, 4));
}

// ── Bars ─────────────────────────────────────────────────────────────────

export function showEval(cpWhite, mateWhite) {
  byId("evalBar").style.setProperty("--fill", mateWhite ? Number(mateWhite > 0) : evalFill(cpWhite));
  byId("evalLabel").textContent = evalText(cpWhite, mateWhite);
}

/** Hidden rather than level when there is none: "no human model" is not "equal". */
export function showHumanEval(human) {
  const wrap = byId("humanEvalWrap");
  const has = typeof human?.cp === "number";
  wrap.classList.toggle("hidden", !has);
  if (!has) return;
  byId("humanEvalBar").style.setProperty("--fill", evalFill(human.cp));
  byId("humanEvalLabel").textContent = evalText(human.cp);
  const delta = human.delta_cp || 0;
  const why = Math.abs(delta) < 50 ? "Players at this level would find the engine’s line."
    : delta > 0 ? "Better for White than the engine says, because the refutation is hard to find."
      : "Worse for White than the engine says, because the punishing move is easy.";
  wrap.title = `Between players around ${human.rating}: ${evalText(human.cp)}, engine ${evalText(human.engine_cp)}. ${why}`;
}

export function showVolatility(score, { reason, decided, split } = {}) {
  const bar = byId("volBar");
  const fill = score == null ? 0 : Math.max(0, Math.min(1, score / 100));
  bar.style.setProperty("--fill", fill);
  bar.style.setProperty("--local", split == null ? 0 : fill * split);
  bar.style.setProperty("--split-visible", split == null ? 0 : 1);
  bar.dataset.color = volColor(score || 0);
  bar.dataset.decided = String(Boolean(decided));
  byId("volLabel").textContent = score == null ? reason || "—" : score.toFixed(0);
}

export function setBarsLoading(on) {
  for (const id of ["evalBar", "volBar"]) byId(id).classList.toggle("bar-loading", on);
}

/** Engine lines as a list, best first. */
export function showLines(list, lines, turn) {
  list.replaceChildren(...(lines || []).map((line, i) => {
    const item = document.createElement("li");
    item.className = `top-line${i ? "" : " best"}`;
    const side = turn === "b" ? -1 : 1;
    const score = document.createElement("span");
    score.className = "top-line-eval";
    score.textContent = evalText(line.eval_cp * side, line.mate ? line.mate * side : null);
    score.dataset.sign = line.eval_cp * side > 30 ? "pos" : line.eval_cp * side < -30 ? "neg" : "neutral";
    const moves = document.createElement("span");
    moves.className = "top-line-pv";
    moves.textContent = (line.pv_san?.length ? line.pv_san : [line.san]).join(" ");
    item.append(score, moves);
    return item;
  }));
}
