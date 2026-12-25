/* Endgame Arena: hold a draw, convert a win or save a loss against a stand-in
 * for a human. The draw offer is judged by the server: it is only accepted when
 * the opponent is not winning.
 *
 * On the clock, the server keeps the time and this page shows it: the clock is
 * set again from every answer, and at zero the server is asked who is right. */

import {
  Chess, api, arrow, chessAt, colorName, delay, el, escapeHtml, lastOf, opponentName, play,
  refresh, registerView, REPLY_DELAY_MS, sound, STAND_IN,
} from "./core.js";

const BUCKETS = {
  drawn: ["Level", "Hold the draw."],
  winning: ["Winning", "Convert it, against a stronger opponent."],
  losing: ["Losing", "Try to save the half point."],
};
const SOURCES = { own_games: "One of your games", study: "A classic ending" };
const s = {
  game: null, busy: false, pending: null, shapes: [], hints: false, asked: 0, studies: [], loaded: false,
  ends: 0,
};
// One beside the board and one above it; the style sheet shows the one in sight.
const clocks = document.querySelectorAll("#puzzles-root .eg-clock");
const say = (text) => { el("eg-status").textContent = text || ""; };

registerView("endgame", {
  tagline: "Hold it, convert it or save it.",
  emptyNote: "Pick a challenge to begin.",
  position() {
    const { game } = s;
    if (!game) return null;
    const chess = s.pending ? s.pending.chess : chessAt(game.fen);
    const mine = game.status === "active" && !s.busy && chess.turn() === game.user_color;
    return {
      chess,
      orientation: colorName(game.user_color),
      movable: mine ? colorName(game.user_color) : null,
      lastMove: s.pending ? lastOf(s.pending.uci) : lastOf(game.moves.at(-1)),
      shapes: s.shapes,
    };
  },
  onMove,
  async enter(query) {
    await record();
    const bucket = query.get("bucket");
    const study = query.get("study");
    const clock = query.get("clock");
    if (clock) el("eg-clock").value = clock;
    if (!s.loaded) {
      s.loaded = true;
      const { session } = await api("/api/endgame/active");
      if (session) apply(session);
    }
    const playing = s.game && s.game.status === "active";
    if ((bucket || study) && !(playing && (!clock || s.game.clock_seconds))) await start({ bucket, study });
  },
});

function apply(game, message) {
  s.game = game;
  s.pending = null;
  s.shapes = [];
  const [label, aim] = BUCKETS[game.bucket];
  const study = s.studies.find((one) => one.key === game.study || one.name === game.study);
  el("eg-bucket-badge").textContent = label;
  el("eg-bucket-badge").dataset.bucket = game.bucket;
  el("eg-headline").textContent = aim;
  el("eg-scope").textContent = study ? study.idea : "";
  el("eg-opponent").textContent = opponentName(game.engine, game.maia_rating);
  el("eg-note").textContent = game.engine && game.engine !== "maia" ? STAND_IN : "";
  el("eg-source").textContent = SOURCES[game.source] || "Lichess endgame";
  el("eg-takebacks").textContent = game.takebacks || 0;
  const over = game.status === "finished";
  el("eg-live").classList.remove("hidden");
  for (const id of ["eg-takeback", "eg-draw", "eg-resign"]) el(id).disabled = over;
  // Neither help belongs in a game against the clock.
  const timed = Boolean(game.clock_seconds);
  for (const id of ["eg-takeback", "eg-takebacks-row", "eg-analysis-row"]) el(id).classList.toggle("hidden", timed);
  for (const row of clocks) row.classList.toggle("hidden", !timed);
  s.ends = timed ? performance.now() + game.clock_left * 1000 : 0;
  showClock(game.clock_left);
  el("eg-result").classList.toggle("hidden", !over);
  if (over) {
    el("eg-result-title").textContent = game.passed ? "Passed" : "Not this time";
    el("eg-result-title").dataset.passed = String(Boolean(game.passed));
    el("eg-result-detail").textContent = game.message || "";
  }
  say(over ? "" : message || game.message || "Your move.");
  refresh();
  if (!over) void hint();
  else void record();
}

/** One request at a time: a second click while the first runs does nothing. */
async function exclusive(work) {
  if (s.busy) return;
  setBusy(true);
  refresh();
  try {
    const game = await work();
    setBusy(false);
    apply(game);
  } catch (error) {
    setBusy(false);
    s.pending = null;
    say(error.message);
    refresh();
  }
}

function showClock(seconds) {
  if (!Number.isFinite(seconds)) return;
  const whole = Math.max(0, seconds);
  // Rounded up, so 0:00 only shows when the time is gone. Tenths near the end.
  const text = whole < 10 ? whole.toFixed(1)
    : `${Math.floor(Math.ceil(whole) / 60)}:${String(Math.ceil(whole) % 60).padStart(2, "0")}`;
  for (const row of clocks) {
    row.lastElementChild.textContent = text;
    row.lastElementChild.dataset.low = String(whole < 15);
  }
}

setInterval(() => {
  const { game } = s;
  if (!game || !game.clock_seconds || game.status !== "active" || s.busy) return;
  const left = (s.ends - performance.now()) / 1000;
  showClock(left);
  if (left <= 0) void exclusive(() => post(`${game.session_id}/flag`));
}, 100);

function setBusy(busy) {
  s.busy = busy;
  for (const button of el("view-endgame").querySelectorAll("button, #eg-study, #eg-clock")) button.disabled = busy;
}

const post = (path, body = {}) => api(`/api/endgame/${path}`, { method: "POST", body });
const inGame = (path) => {
  if (s.game && s.game.status === "active") void exclusive(() => post(`${s.game.session_id}/${path}`));
};

function start({ bucket = null, study = null }) {
  say("Finding an endgame…");
  const clock = Number(el("eg-clock").value) || null;
  return exclusive(() => post("start", { bucket, study, clock }));
}

async function onMove(uci) {
  const { game } = s;
  if (!game || game.status !== "active" || s.busy) return;
  const chess = new Chess(game.fen);
  const move = play(chess, uci);
  if (!move) { refresh(); return; }
  sound(move);
  s.pending = { chess, uci };
  s.shapes = [];
  say("Thinking…");
  await exclusive(async () => {
    const [next] = await Promise.all([
      // The player's clock starts with the answer, so nothing may hold it back.
      post(`${game.session_id}/move`, { move: uci }), delay(game.clock_seconds ? 0 : REPLY_DELAY_MS),
    ]);
    if (next.maia_move_uci) {
      const reply = play(chess, next.maia_move_uci);
      if (reply) sound(reply);
    }
    return next;
  });
}

el("eg-pickers").addEventListener("click", (event) => {
  const button = event.target.closest(".eg-pick");
  if (button) void start({ bucket: button.dataset.bucket || null });
});
el("eg-study").addEventListener("change", (event) => {
  if (event.target.value) void start({ study: event.target.value });
  event.target.value = "";
});
el("eg-takeback").addEventListener("click", () => inGame("takeback"));
el("eg-draw").addEventListener("click", () => inGame("draw"));
el("eg-resign").addEventListener("click", () => inGame("resign"));
el("eg-again").addEventListener("click", () => start({ bucket: s.game ? s.game.bucket : null }));
el("eg-analyse").addEventListener("click", async () => {
  try {
    const { pgn } = await api(`/api/endgame/${s.game.session_id}/pgn`);
    await window.ChessMax.reviewPgn(pgn, s.game.user_color);
  } catch (error) {
    say(error.message);
  }
});

// ── Live analysis: green is the engine's move, pink a player's at this level ─

const HINT_KEY = "chessmax.arena.analysis";
try { s.hints = localStorage.getItem(HINT_KEY) === "1"; } catch { /* private mode */ }
el("eg-analysis-toggle").checked = s.hints;
el("eg-analysis-toggle").addEventListener("change", (event) => {
  s.hints = event.target.checked;
  try { localStorage.setItem(HINT_KEY, s.hints ? "1" : "0"); } catch { /* private mode */ }
  s.shapes = [];
  refresh();
  void hint();
});

async function hint() {
  const { game } = s;
  if (!s.hints || !game || game.clock_seconds || game.status !== "active") return;
  const asked = ++s.asked;
  const answer = await post("hint", { fen: game.fen, maia_rating: game.maia_rating }).catch(() => null);
  if (!answer || asked !== s.asked || s.game !== game || s.busy || !s.hints) return;
  const best = answer.best && answer.best.uci;
  const human = answer.human && answer.human.uci;
  s.shapes = [
    best && arrow(best, "green"), human && human !== best && arrow(human, "pink"),
  ].filter(Boolean);
  refresh();
}

async function record() {
  const data = await api("/api/endgame/summary");
  s.studies = data.studies;
  if (el("eg-study").options.length === 1) {
    el("eg-study").insertAdjacentHTML("beforeend", data.studies.map(
      (one) => `<option value="${escapeHtml(one.key)}">${escapeHtml(one.name)}</option>`,
    ).join(""));
  }
  const rows = data.buckets_order.map((bucket) => {
    const entry = data.buckets[bucket];
    if (!entry || !entry.played) return "";
    return `<div class="eg-record-row"><span>${BUCKETS[bucket][0]}</span>`
      + `<b>${Math.round(entry.pass_rate * 100)}%</b><em>${entry.passed}/${entry.played}</em></div>`;
  }).join("");
  const { clock } = data;
  const timed = clock.played
    ? `<div class="eg-record-row"><span>On the clock${clock.ran_out ? ` (ran out ${clock.ran_out} ${clock.ran_out === 1 ? "time" : "times"})` : ""}</span>`
      + `<b>${Math.round(100 * clock.passed / clock.played)}%</b><em>${clock.passed}/${clock.played}</em></div>` : "";
  el("eg-record").innerHTML = rows ? `<div class="eg-record-title">Your record</div>${rows}${timed}` : "";
}
