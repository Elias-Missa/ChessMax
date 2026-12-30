/* The puzzle feed: rated by default, or unrated practice on one theme. */

import {
  Chess, api, arrow, chessAt, circle, colorName, delay, el, escapeHtml, formatScore, isShowing,
  fillRatings, lastOf, offerRatings, play, playLine, refresh, registerView, REPLY_DELAY_MS,
  sanLine, sanText, show, sound, uciOf, user,
} from "./core.js";
import { startPlayout } from "./playout.js";

const session = { seen: 0, solved: 0, streak: 0 };
const s = {
  puzzle: null, chess: null, step: 0, locked: true, lastMove: undefined, shapes: [],
  filter: null, result: null, hinted: false, loading: false,
  // Every move played on this puzzle, and which position of it the board shows.
  moves: [], at: 0, playing: false,
};

const status = el("status");
const feedback = el("feedback");
const HERO_KEY = "chessmax.puzzles.heroCollapsed";
const OPENINGS = { london: "London System", "caro-kann": "Caro-Kann" };

/** "discoveredAttack" and "mateIn2" as words. */
export const themeName = (theme) => theme.replace(/([a-z])([A-Z0-9])/g, "$1 $2").toLowerCase();

registerView("train", {
  tagline: "Decide if there is a tactic, or just make a solid move.",
  position() {
    if (!s.chess) return null;
    const live = s.at === s.moves.length;
    return {
      chess: live ? s.chess : boardAt(s.at),
      orientation: colorName(s.puzzle.side_to_move),
      movable: s.locked || !live ? null : colorName(s.puzzle.side_to_move),
      // While the answer plays out, the board is ahead of the moves the player made.
      lastMove: live && !s.playing ? lastMoveAt(s.at) : s.lastMove,
      shapes: live ? s.shapes : [],
    };
  },
  onMove: submit,
  async enter(query) {
    const wanted = readFilter(query);
    const changed = JSON.stringify(wanted) !== JSON.stringify(s.filter);
    if (changed || !s.puzzle) {
      s.filter = wanted;
      renderFilter();
      await next();
    }
  },
});

// ── Filtered practice ────────────────────────────────────────────────────

function readFilter(query) {
  const filter = {};
  for (const key of ["theme", "opening", "min_rating", "max_rating"]) {
    if (query.get(key)) filter[key] = query.get(key);
  }
  return Object.keys(filter).length ? filter : null;
}

function renderFilter() {
  const f = s.filter;
  el("practice-active").classList.toggle("hidden", !f);
  el("practice-picker").classList.toggle("hidden", Boolean(f));
  el("puzzle-session").classList.toggle("hidden", Boolean(f));
  if (!f) return;
  const parts = [
    f.theme && themeName(f.theme), f.opening && (OPENINGS[f.opening] || f.opening),
    (f.min_rating || f.max_rating) && `${f.min_rating || "any"} to ${f.max_rating || "any"}`,
  ].filter(Boolean);
  el("practice-label").textContent = parts.join(", ");
}

const LEVELS = { easier: [-1000, -150], level: [-150, 150], harder: [100, 500] };

el("practice-picker").addEventListener("toggle", async (event) => {
  const select = el("practice-theme");
  if (!event.target.open || select.options.length > 1) return;
  try {
    const { themes, openings } = await api("/api/puzzle/practice/filters");
    select.insertAdjacentHTML("beforeend", themes.map(
      (t) => `<option value="${escapeHtml(t)}">${escapeHtml(themeName(t))}</option>`,
    ).join(""));
    el("practice-opening").insertAdjacentHTML("beforeend", openings.map(
      (o) => `<option value="${escapeHtml(o)}">${escapeHtml(OPENINGS[o] || o)}</option>`,
    ).join(""));
  } catch (error) {
    status.textContent = error.message;
  }
});

el("practice-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const query = new URLSearchParams();
  if (el("practice-theme").value) query.set("theme", el("practice-theme").value);
  if (el("practice-opening").value) query.set("opening", el("practice-opening").value);
  const level = LEVELS[el("practice-level").value];
  if (level || !query.size) {
    const [low, high] = level || [-400, 400];
    query.set("min_rating", Math.max(0, user.rating + low));
    query.set("max_rating", user.rating + high);
  }
  window.__shellNavigate(`/puzzles?${query}`);
});
el("practice-stop").addEventListener("click", () => window.__shellNavigate("/puzzles"));

// ── One puzzle ───────────────────────────────────────────────────────────

async function next(skip = false) {
  if (s.loading) return;
  s.loading = true;
  const locked = s.locked;
  s.locked = true;
  buttons();
  refresh();
  try {
    const path = s.filter ? "/api/puzzle/practice/next" : "/api/puzzle/next";
    const query = new URLSearchParams(s.filter || {});
    if (skip && s.puzzle) query.set("exclude", s.puzzle.position_id);
    s.puzzle = await api(query.size ? `${path}?${query}` : path);
    restart();
  } catch (error) {
    if (skip && s.puzzle) {
      s.locked = locked;
      status.textContent = error.message;
      buttons();
      return;
    }
    s.puzzle = null;
    s.result = null;
    s.chess = null;
    feedback.className = "feedback";
    feedback.innerHTML = '<a href="/training/practice">Open practice</a> · <a href="/?lesson=sample">Try a sample lesson</a>';
    status.textContent = error.message;
    buttons();
  } finally {
    s.loading = false;
    refresh();
  }
}

function restart() {
  s.chess = chessAt(s.puzzle.fen);
  Object.assign(s, {
    step: 0, locked: false, lastMove: undefined, shapes: [], result: null, hinted: false,
    moves: [], at: 0, playing: false,
  });
  showBrowsing();
  feedback.className = "feedback hidden";
  feedback.replaceChildren();
  el("side-to-move").textContent = s.puzzle.side_to_move === "w" ? "White" : "Black";
  el("turn-chip").dataset.side = s.puzzle.side_to_move;
  status.textContent = s.puzzle.replay ? "Unrated replay. Find the best move, or play something solid."
    : "Find the best move, or play something solid.";
  renderRating(0);
  buttons();
  refresh();
}

/** What can be pressed follows from where the puzzle is, in one place. */
function buttons() {
  const { puzzle, result } = s;
  const busy = s.locked && !result;
  el("skip-button").classList.toggle("hidden", Boolean(result));
  el("hint-button").classList.toggle("hidden", Boolean(result));
  el("reveal-button").classList.toggle("hidden", Boolean(result));
  el("hint-button").disabled = el("reveal-button").disabled = !puzzle || busy;
  el("skip-button").disabled = busy && Boolean(puzzle);
  el("next-button").classList.toggle("hidden", !result);
  el("retry-button").classList.toggle("hidden", !result || result.solved);
  el("replay-button").classList.toggle("hidden", !result || result.solved || !answerLine(result).length);
  el("playout-start").classList.toggle("hidden", !result || !result.can_play_out);
}

const answerLine = (result) => (result.solution_uci.length
  ? result.solution_uci : [result.best_move_uci].filter(Boolean));

async function submit(uci) {
  if (s.locked) return;
  // A move made while looking back returns to the live position first.
  if (s.at !== s.moves.length) goTo(s.moves.length);
  const played = play(s.chess, uci);
  if (!played) { refresh(); return; }
  sound(played);
  s.moves.push(uci);
  s.at = s.moves.length;
  s.userMoves += 1;
  Object.assign(s, { locked: true, lastMove: lastOf(uci), shapes: [] });
  status.textContent = "Checking…";
  buttons();
  refresh();
  await settle(() => api(`/api/puzzle/${s.puzzle.position_id}/attempt`, {
    method: "POST", body: { move: uci, step: s.step, practice: Boolean(s.filter) },
  }));
}

async function settle(ask) {
  const puzzle = s.puzzle;
  let result;
  try {
    result = await ask();
  } catch (error) {
    restart();
    status.textContent = error.message;
    return;
  }
  if (s.puzzle !== puzzle) return;
  s.at = s.moves.length;
  if (result.opponent_move_uci) {
    await delay(REPLY_DELAY_MS);
    if (s.puzzle !== puzzle) return;
    const reply = play(s.chess, result.opponent_move_uci);
    if (reply) {
      sound(reply);
      s.lastMove = lastOf(result.opponent_move_uci);
      s.moves.push(result.opponent_move_uci);
      s.at = s.moves.length;
    }
  }
  if (result.status === "continue") {
    Object.assign(s, { step: result.next_step, locked: false });
    status.textContent = "Right. Find the next move.";
  } else {
    finish(result);
  }
  buttons();
  refresh();
}

function finish(result) {
  const before = user.rating;
  user.rating = result.user_rating_after;
  s.result = result;
  if (result.rated) {
    session.seen += 1;
    session.solved += result.solved ? 1 : 0;
    session.streak = result.solved ? session.streak + 1 : 0;
    for (const key of ["seen", "solved", "streak"]) el(`session-${key}`).textContent = session[key];
    el("session-streak").parentElement.dataset.hot = session.streak >= 3 ? "true" : "false";
  }
  renderRating(result.rated ? user.rating - before : 0);
  if (result.refutation_uci) s.shapes = [arrow(result.refutation_uci, "red")];
  renderFeedback(result);
}

// ── Stepping through the line ────────────────────────────────────────────

function boardAt(ply) {
  const chess = chessAt(s.puzzle.fen);
  for (const uci of s.moves.slice(0, ply)) play(chess, uci);
  return chess;
}

const lastMoveAt = (ply) => (ply > 0 ? lastOf(s.moves[ply - 1]) : undefined);

function goTo(ply) {
  if (!s.puzzle || !s.moves.length) return;
  s.at = Math.max(0, Math.min(ply, s.moves.length));
  showBrowsing();
  refresh();
}

/** While looking back, the status says where in the line the board is. */
function showBrowsing() {
  const note = el("line-position");
  if (!note) return;
  const back = s.puzzle && s.at < s.moves.length;
  note.classList.toggle("hidden", !back);
  note.textContent = back ? `Move ${s.at} of ${s.moves.length}. → returns to the board.` : "";
}

document.addEventListener("keydown", (event) => {
  if (!isShowing("train") || el("puzzles-root").classList.contains("hidden")) return;
  if (event.target.closest("input, textarea, select") || event.altKey || event.ctrlKey || event.metaKey) return;
  if (el("calc-toggle").getAttribute("aria-pressed") === "true") return;
  const step = { ArrowLeft: -1, ArrowRight: 1, Home: -Infinity, End: Infinity }[event.key];
  if (step === undefined || !s.moves.length) return;
  event.preventDefault();
  goTo(s.at + step);
});

function renderRating(delta) {
  el("rating").textContent = user.rating;
  const chip = el("rating-delta");
  chip.textContent = delta ? `${delta > 0 ? "+" : "−"}${Math.abs(delta)}` : "";
  chip.dataset.dir = delta > 0 ? "up" : delta < 0 ? "down" : "";
}

const GRADE_TEXT = {
  best: "Best move.", excellent: "Excellent move.", good: "Good move.", acceptable: "Solid enough.",
  inaccuracy: "Inaccuracy.", mistake: "Mistake.", blunder: "Blunder.", revealed: "Answer shown.",
};

/** The engine's verdict on the move played, or "" when no engine graded it. */
function verdict(result) {
  if (result.grade === "revealed" || typeof result.eval_before !== "number") return "";
  const side = s.puzzle.side_to_move === "w" ? "White" : "Black";
  const fell = result.win_loss >= 0.1
    ? ` Winning chances fell by ${result.win_loss.toFixed(1)} points.` : "";
  return `<p class="verdict"><strong>${escapeHtml(GRADE_TEXT[result.grade] || result.grade)}</strong> `
    + `Evaluation ${formatScore(result.eval_before)} before your move, ${formatScore(result.eval_after)} after, `
    + `for ${side}.${fell}</p>`;
}

function lineRows(result) {
  const rows = [];
  const best = result.solution_line
    || (result.top_lines && result.top_lines[0] ? result.top_lines[0].pv_san : result.best_move);
  if (best) rows.push(["Best line", best]);
  if (result.played_line) rows.push(["Your line", result.played_line]);
  if (!rows.length) return "";
  return `<dl class="lines">${rows.map(([name, line]) => (
    `<dt>${name}</dt><dd>${escapeHtml(line)}</dd>`)).join("")}</dl>`;
}

function renderFeedback(result) {
  const tactical = result.position_classification === "tactical";
  const rows = [];
  const kind = tactical ? "There was a tactic here." : "There was no tactic here, only a sensible move.";
  status.textContent = result.solved ? "Correct." : result.grade === "revealed" ? "Answer shown." : "Missed.";
  if (result.alternative) rows.push("Not the listed move, but just as good.");
  rows.push(result.idea ? `${kind} The idea: ${escapeHtml(result.idea)}.` : kind);
  if (result.idea_in_games) {
    const n = result.idea_in_games;
    rows.push(`${n} mistake${n === 1 ? "" : "s"} from your games had this idea, so it comes up more often here.`);
  }
  if (tactical && !result.solved) {
    rows.push(`Answer: <strong>${escapeHtml(sanText(sanLine(new Chess(s.puzzle.fen), result.solution_uci)))}</strong>`);
  } else if (!result.solved && result.best_move) {
    rows.push(`Best was <strong>${escapeHtml(result.best_move)}</strong>.`);
  }
  if (result.refutation) {
    rows.push(`Your move runs into <strong>${escapeHtml(result.refutation)}</strong> (red arrow).`);
  }
  const facts = [
    tactical && `Puzzle rating ${result.position_rating}`,
    result.opening_tag && escapeHtml(OPENINGS[result.opening_tag] || result.opening_tag),
    !result.rated && "not rated",
  ].filter(Boolean);
  const lines = (result.top_lines || []).map((line) => (
    `<li><strong>${escapeHtml(line.move_san)}</strong> <span class="eval">${formatScore(line.eval_cp)}</span>`
    + ` <span class="pv">${escapeHtml(line.pv_san)}</span></li>`)).join("");
  feedback.className = `feedback ${result.solved ? "pass" : "fail"}`;
  feedback.innerHTML = verdict(result) + rows.map((r) => `<p>${r}</p>`).join("")
    + lineRows(result)
    + (lines ? `<ul class="top-lines">${lines}</ul>` : "")
    + `<p class="hint">${facts.join(" · ")}</p>`
    + (result.solved ? "" : '<p class="hint">Saved to your practice queue.</p>');
}

// ── Buttons ──────────────────────────────────────────────────────────────

el("next-button").addEventListener("click", () => next());
el("skip-button").addEventListener("click", () => next(true));
el("retry-button").addEventListener("click", () => {
  restart();
  status.textContent = "Try it again. This one no longer counts for rating.";
});
el("hint-button").addEventListener("click", async () => {
  if (!s.puzzle || s.locked) return;
  const puzzle = s.puzzle;
  try {
    const { square } = await api(`/api/puzzle/${puzzle.position_id}/hint`, {
      method: "POST", body: { step: s.step },
    });
    if (s.puzzle !== puzzle || s.locked) return;
    s.shapes = [circle(square, "blue")];
    status.textContent = "Move the marked piece. With a hint, this one is not rated.";
    refresh();
  } catch (error) {
    status.textContent = error.message;
  }
});
el("reveal-button").addEventListener("click", async () => {
  if (!s.puzzle || s.locked) return;
  s.locked = true;
  buttons();
  await settle(() => api(`/api/puzzle/${s.puzzle.position_id}/reveal`, {
    method: "POST", body: { step: s.step, practice: Boolean(s.filter) },
  }));
  if (s.result) void replay();
});
el("replay-button").addEventListener("click", replay);

async function replay() {
  const { result, puzzle } = s;
  if (!result) return;
  s.chess = chessAt(puzzle.fen);
  Object.assign(s, { shapes: [], lastMove: undefined, at: s.moves.length, playing: true });
  refresh();
  await playLine(s.chess, answerLine(result), {
    still: () => s.result === result && isShowing("train"),
    onStep: (move) => { s.lastMove = lastOf(uciOf(move)); },
  });
  s.playing = false;
}

fillRatings(el("maia-rating"));
el("playout-button").addEventListener("click", async () => {
  try {
    await startPlayout({
      position_id: s.puzzle.position_id,
      fen: s.chess.fen(),
      user_color: s.puzzle.side_to_move,
      maia_rating: Number(el("maia-rating").value),
    });
    show("playout");
  } catch (error) {
    status.textContent = error.message;
  }
});

// ── Intro banner ───────────────────────────────────────

const hero = el("puzzleHero");
const heroToggle = el("puzzleHeroToggle");
function setHero(collapsed) {
  hero.classList.toggle("is-collapsed", collapsed);
  heroToggle.textContent = collapsed ? "What is this?" : "Hide intro";
  heroToggle.setAttribute("aria-expanded", String(!collapsed));
}
let collapsed = true;
try { collapsed = localStorage.getItem(HERO_KEY) !== "0"; } catch { /* private mode */ }
setHero(collapsed);
heroToggle.addEventListener("click", () => {
  collapsed = !hero.classList.contains("is-collapsed");
  setHero(collapsed);
  try { localStorage.setItem(HERO_KEY, collapsed ? "1" : "0"); } catch { /* private mode */ }
});

export async function loadUser() {
  const [me, opponents] = await Promise.all([
    api("/api/user"),
    api("/api/playout/capabilities").catch(() => null), // the usual list stays
  ]);
  user.rating = me.rating;
  renderRating(0);
  offerRatings(opponents?.offered_ratings);
}
