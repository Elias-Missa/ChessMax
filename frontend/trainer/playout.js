/* Play a position out against Maia, or replay a finished one. */

import {
  Chess, api, chessAt, colorName, delay, el, escapeHtml, lastOf, nearestRating, opponentName,
  play, ratingOptions, refresh, registerView, REPLY_DELAY_MS, sanLine, sound, STAND_IN, user,
} from "./core.js";

const s = {
  id: null, active: false, busy: false, color: "w", initialFen: null, moves: [], line: [],
  at: 0, engine: null, rating: 1500,
};
const status = el("playout-status");

registerView("playout", {
  tagline: "Convert the position against a human-like opponent.",
  emptyNote: "Start from a finished puzzle, or paste any position.",
  position() {
    if (!s.initialFen) return null;
    const latest = s.at === s.line.length;
    const chess = chessAt(s.at ? s.line[s.at - 1].fen : s.initialFen);
    return {
      chess,
      orientation: colorName(s.color),
      movable: s.active && !s.busy && latest && chess.turn() === s.color ? colorName(s.color) : null,
      lastMove: s.at ? lastOf(s.line[s.at - 1].uci) : undefined,
    };
  },
  onMove,
  async enter(query) {
    el("playout-rating").innerHTML = ratingOptions(nearestRating(user.rating));
    if (query.get("fen")) {
      el("playout-fen").value = query.get("fen");
      el("playout-new").open = true;
    }
    render();
  },
});

function setLine(initialFen, moves) {
  s.initialFen = initialFen;
  s.moves = moves;
  s.line = sanLine(new Chess(initialFen), moves);
  s.at = s.line.length;
}

export async function startPlayout(body) {
  const game = await api("/api/playout/start", { method: "POST", body });
  Object.assign(s, {
    id: game.playout_id, active: game.status === "active", busy: false, color: body.user_color,
    engine: game.engine, rating: game.maia_rating,
  });
  setLine(game.initial_fen, game.move_list);
  el("playout-new").open = false;
  status.textContent = s.active ? "Your move." : "The game is already over.";
  render();
}

export function reviewPlayout(game) {
  Object.assign(s, {
    id: null, active: false, busy: false, engine: game.engine, rating: game.maia_rating,
    color: game.initial_fen.split(" ")[1],
  });
  setLine(game.initial_fen, game.move_list);
  status.textContent = "Replay. Use the arrow keys or the buttons.";
  render();
}

const RESULT = { win: "You won.", loss: "You lost.", draw: "Draw.", ended: "Stopped." };

async function onMove(uci) {
  if (!s.active || s.busy) return;
  const before = [...s.moves];
  s.busy = true;
  setLine(s.initialFen, [...s.moves, uci]);
  sound(s.line.at(-1));
  status.textContent = "Thinking…";
  refresh();
  try {
    const game = await api(`/api/playout/${s.id}/move`, { method: "POST", body: { move: uci } });
    if (game.maia_move) await delay(REPLY_DELAY_MS);
    setLine(game.initial_fen, game.move_list);
    if (game.maia_move) sound(s.line.at(-1));
    s.active = game.status === "active";
    s.engine = game.engine;
    status.textContent = s.active ? "Your move." : RESULT[game.result] || "Game over.";
  } catch (error) {
    setLine(s.initialFen, before);
    status.textContent = error.message;
  }
  s.busy = false;
  render();
}

function render() {
  const has = Boolean(s.initialFen);
  el("playout-engine").textContent = has ? opponentName(s.engine, s.rating) : "—";
  el("playout-note").textContent = has && s.engine !== "maia" ? STAND_IN : "";
  el("playout-move-counter").textContent = `${s.at} / ${s.line.length}`;
  el("playout-prev-button").disabled = s.at <= 0;
  el("playout-next-button").disabled = s.at >= s.line.length;
  el("playout-end-button").disabled = !s.active;
  el("playout-takeback-button").disabled = !s.active || !s.moves.length;
  el("playout-review-button").classList.toggle("hidden", s.active || !s.moves.length);
  const rows = [];
  s.line.forEach((move, i) => {
    if (move.side === "w" || i === 0) rows.push(`<li><span class="ply-num">${move.label}</span>`);
    rows[rows.length - 1] += `<button type="button" data-ply="${i + 1}"`
      + `${s.at === i + 1 ? ' aria-current="true"' : ""}>${escapeHtml(move.san)}</button>`;
  });
  el("playout-moves").innerHTML = rows.map((r) => `${r}</li>`).join("");
  refresh();
}

function jump(at) {
  s.at = Math.max(0, Math.min(at, s.line.length));
  render();
}

el("playout-moves").addEventListener("click", (event) => {
  const button = event.target.closest("[data-ply]");
  if (button) jump(Number(button.dataset.ply));
});
el("playout-prev-button").addEventListener("click", () => jump(s.at - 1));
el("playout-next-button").addEventListener("click", () => jump(s.at + 1));
document.addEventListener("keydown", (event) => {
  if (el("view-playout").classList.contains("hidden") || el("puzzles-root").classList.contains("hidden")) return;
  if (event.target.closest("input, textarea, select")) return;
  const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
  if (step) { event.preventDefault(); jump(s.at + step); }
});

el("playout-takeback-button").addEventListener("click", async () => {
  try {
    const game = await api(`/api/playout/${s.id}/takeback`, { method: "POST" });
    setLine(game.initial_fen, game.move_list);
    status.textContent = "Taken back. Your move.";
  } catch (error) {
    status.textContent = error.message;
  }
  render();
});
el("playout-end-button").addEventListener("click", async () => {
  try {
    const { result } = await api(`/api/playout/${s.id}/end`, { method: "POST" });
    s.active = false;
    status.textContent = `${RESULT[result] || "Stopped."} Saved.`;
  } catch (error) {
    status.textContent = error.message;
  }
  render();
});
el("playout-review-button").addEventListener("click", () => {
  const chess = new Chess(s.initialFen);
  for (const uci of s.moves) play(chess, uci);
  window.__shellNavigate("/game-review");
  window.__shellReady("vol").then(() => window.__volAnalyzePgn(chess.pgn()));
});
el("playout-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const fen = el("playout-fen").value.trim();
  try {
    await startPlayout({
      fen, user_color: el("playout-color").value, maia_rating: Number(el("playout-rating").value),
    });
  } catch (error) {
    status.textContent = error.message;
  }
});
