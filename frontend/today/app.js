/* The signed-in front page: what to do now, and what is new. Every part loads
 * on its own, so one that fails does not take the others with it. */

import { parsePgn, storedReview } from "../vol/game.js";
import { sample } from "./lesson.js";

const { api, escapeHtml } = window.ChessMax;
const root = document.getElementById("today-root");

root.innerHTML = `
  <main class="td-page">
    <h1 class="td-title" id="tdHello">Today</h1>
    <section class="td-card td-lead" id="tdLesson" hidden></section>
    <div class="td-grid">
      <section class="td-card td-wide td-debrief" id="tdDebrief" aria-label="Look back on your last game" hidden></section>
      <section class="td-card td-main" id="tdDaily" aria-label="Daily check-in"></section>
      <section class="td-card" id="tdNext" aria-label="Next drill"></section>
      <section class="td-card" id="tdReport" aria-label="Latest report"></section>
      <section class="td-card td-wide" id="tdLearning" hidden></section>
      <section class="td-card td-wide" id="tdGames" aria-label="Recent games"></section>
    </div>
  </main>`;
const el = (id) => document.getElementById(id);

const daily = (day) => {
  const done = day.phases.map((p) => (
    `<li class="${p.status === "done" ? "is-done" : ""}">${escapeHtml(p.title)}</li>`)).join("");
  const minutes = Math.round(day.target_total / 60);
  return `<h2>${day.study ? "Today’s study session" : "Daily check-in"}</h2>
    ${day.study ? `<p class="td-note">Session ${day.study.session} of ${day.study.sessions}, week ${day.study.week} of your plan</p>` : ""}
    <p>${day.complete ? "Done for today. Come back tomorrow."
    : `${day.phases_done} of ${day.phases_total} parts done, about ${minutes} minutes in all.`}</p>
    <details class="td-routine" ${day.begun ? "open" : ""}><summary>See the routine</summary>
      <ol class="td-phases">${done}</ol></details>
    <p class="td-note">${day.streak.current ? `${day.streak.current} day${day.streak.current === 1 ? "" : "s"} in a row` : "No streak yet"}</p>
    <a class="td-button" href="/daily">${day.complete ? "See the calendar" : day.phases_done || day.active_phase ? "Carry on" : "Start"}</a>`;
};

const ENDED = { won: "You won", lost: "You lost", drew: "You drew" };
const debrief = ({ waiting: [game] }) => {
  if (!game) return "";
  return `<h2>Replay a decision from your game</h2>
    <p>${ENDED[game.outcome] || "You played"} against ${escapeHtml(game.opponent || "an opponent")}.
      ${game.moments === 1 ? "One move" : `${game.moments} moves`} to try before you see the analysis.</p>
    <a class="td-button" href="/training/debrief?game=${encodeURIComponent(game.game_id)}">Look back</a> ${sampleLink}`;
};

const nextDrill = ({ queue, recommended }) => {
  const due = queue.due + queue.new;
  const [first] = Object.values(recommended);
  return `<h2>Next drill</h2>
    ${due ? `<p><strong class="td-number">${due}</strong> position${due === 1 ? "" : "s"} waiting in practice.</p>`
    : "<p>Nothing is due in practice.</p>"}
    <a class="td-button" href="${due ? "/training/practice" : "/puzzles"}">${due ? "Practise" : "Solve puzzles"}</a>
    ${first ? `<p class="td-note">From your study plan: <a href="${escapeHtml(first.route)}">${escapeHtml(first.why)}</a></p>` : ""}`;
};

const report = async () => {
  const { runs } = await api("/api/insights");
  const run = runs.find((r) => r.has_report);
  if (!run) {
    return `<h2>Your games</h2><p>See what costs you the most points, and what to do about it.</p>
      <a class="td-button" href="/insights">Make a report</a>`;
  }
  return `<h2>Latest report</h2><p>${escapeHtml(run.headline || `${run.games_analyzed} games looked at.`)}</p>
    <p class="td-note">${run.games_analyzed} games, ${date(run.created_at)}</p>
    <a class="td-button" href="/insights/${encodeURIComponent(run.run_id)}/verdict">Open report</a>
    <a class="td-link" href="/insights/${encodeURIComponent(run.run_id)}/study-plan">Study plan</a>`;
};

const SCORE = { "1-0": ["won", "lost"], "0-1": ["lost", "won"], "1/2-1/2": ["drew", "drew"] };
const games = ({ reviews }) => {
  if (!reviews.length) {
    return "";
  }
  return `<h2>Recent games</h2><ul class="td-games">${reviews.map((g) => {
    const result = (SCORE[g.result] || ["", ""])[g.user_color === "white" ? 0 : 1];
    return `<li><button type="button" data-game="${escapeHtml(g.game_id)}">
      <span class="td-result is-${result}">${result || "—"}</span>
      <span class="td-who">vs ${escapeHtml(g.opponent || "?")}</span>
      <span class="td-note">${escapeHtml(g.opening_name || "")}</span>
      <span class="td-note">${g.accuracy == null ? "" : `${Math.round(g.accuracy)}% accuracy`}</span>
      <span class="td-note">${date(g.played_at)}</span></button></li>`;
  }).join("")}</ul><a class="td-link" href="/game-review/library">All games</a>
    <a class="td-link" href="/?lesson=paste">Paste a game</a>`;
};

function localDay() {
  const now = new Date();
  return [now.getFullYear(), now.getMonth() + 1, now.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
}
function date(text) {
  const parsed = new Date(String(text || "").replace(" ", "T"));
  return Number.isNaN(parsed.getTime()) ? "" : parsed.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

el("tdGames").addEventListener("click", (event) => {
  const button = event.target.closest("[data-game]");
  if (button) void window.ChessMax.openReview(button.dataset.game);
});

const lesson = el("tdLesson");
const pasteLink = '<a class="td-button" href="/?lesson=paste">Paste a game</a>';
const sampleLink = '<a class="td-link" href="/?lesson=sample">Try a sample lesson</a>';

function paste(signal) {
  lesson.innerHTML = `<p class="td-kicker">From your own games</p>
    <h2>Which side did you play?</h2>
    <form class="td-paste">
      <div class="td-actions">
        <label><input required type="radio" name="side" value="white"> White</label>
        <label><input required type="radio" name="side" value="black"> Black</label>
      </div>
      <label>Game in PGN format
        <textarea rows="4" required placeholder="1. e4 e5 2. Nf3 Nc6 …"></textarea>
      </label>
      <div class="td-actions"><button type="submit" class="td-button">Find my lesson</button>
        <a class="td-link" href="/">Cancel</a></div>
      <p class="td-note" role="status">A quick review will be saved in your game library.</p>
    </form>`;
  const form = lesson.querySelector("form");
  const note = form.querySelector("[role=status]");
  form.onsubmit = async (event) => {
    event.preventDefault();
    const pgn = form.querySelector("textarea").value.trim();
    if (!parsePgn(pgn)) {
      note.textContent = "I couldn’t read those moves. Paste one complete PGN, including any starting position.";
      return;
    }
    const color = form.elements.side.value;
    for (const field of form.elements) field.disabled = true;
    note.textContent = "Looking for a decision that changed your game…";
    try {
      const review = await storedReview(pgn, color, "shallow", {
        signal, onProgress: (n) => { if (n !== null) note.textContent = `Reviewing moves · ${Math.round(100 * n)}%`; },
      });
      if (!signal.aborted) void window.__shellNavigate(`/training/debrief?game=${encodeURIComponent(review.game_id)}`);
    } catch (error) {
      if (signal.aborted) return;
      note.textContent = error.message;
      for (const field of form.elements) field.disabled = false;
    }
  };
}

// Give one task priority, keeping the other cards independently available.
function recommend({ day, training, recent, look }, signal) {
  const stats = training?.learning;
  const panel = el("tdLearning");
  panel.hidden = !stats || !(stats.decisions.total || stats.recall.total);
  if (!panel.hidden) {
    const ratio = (stat) => stat.total ? `${stat.correct} of ${stat.total}` : "Waiting for examples";
    panel.innerHTML = `<p class="td-kicker">Last 30 days</p><h2>What you remembered</h2>
      <div class="td-comparison">
        <div><strong>${ratio(stats.decisions)}</strong><p>Found on your first debrief try</p></div>
        <div><strong>${ratio(stats.recall)}</strong><p>Recalled in Practice after 7+ days apart</p></div>
      </div>
      ${stats.cue ? `<p class="td-note">You last said “${escapeHtml(stats.cue.reason)}”.</p>
        <p>${escapeHtml(stats.cue.habit)}</p>` : ""}`;
  }
  const resume = day && !day.complete && day.begun;
  const due = training && training.queue.due + training.queue.new;
  const hasGame = recent?.reviews.length;
  if (resume) {
    const phase = day.phases.find((p) => p.key === (day.active_phase || day.next_phase));
    lesson.innerHTML = `<p class="td-kicker">Continue today’s session</p>
      <h2>${escapeHtml(phase?.title || "Return to Daily")}</h2>
      <p>${day.phases_done} of ${day.phases_total} parts complete. Your time is saved.</p>
      <a class="td-button" href="/daily">Resume session</a> ${sampleLink}`;
  } else if (look?.waiting.length) {
    lesson.hidden = true;
  } else if (due) {
    const why = training.queue.due ? "Ready for spaced review" : "New in your queue";
    lesson.innerHTML = `<p class="td-kicker">${why}</p><h2>Start with one position</h2>
      <p>${training.queue.due} due for recall · ${training.queue.new} new</p>
      <a class="td-button" href="/training/practice">Start practice</a> ${sampleLink}`;
  } else if (day?.study && !day.complete) {
    lesson.innerHTML = `<p class="td-kicker">From your study plan</p><h2>${escapeHtml(day.phases[0].title)}</h2>
      <p>${escapeHtml(day.phases[0].blurb)}</p><a class="td-button" href="/daily">Start session</a> ${sampleLink}`;
  } else if (hasGame) {
    lesson.innerHTML = `<p class="td-kicker">King safety · 4 positions</p>
      <h2>Would this move allow checkmate?</h2>
      <p>Compare similar positions, then check how you handled the threat in your games.</p>
      <a class="td-button" href="/?lesson=sample">Open lesson &amp; results</a>
      <a class="td-link" href="/training/safe">Is this safe?</a>`;
  } else {
    lesson.innerHTML = `<div class="td-intro"><div><p class="td-kicker">Your first lesson · About 5 minutes</p>
      <h2>Learn from your last game</h2>
      <p>Replay a key decision without hints. See the reply you missed and save the position for later.</p>
      <div class="td-actions">${pasteLink}<a class="td-choice" href="/profile">Link an account</a>${sampleLink}</div></div>
      <a class="td-preview" aria-label="Preview the king safety exercise" href="/?lesson=sample">
        <div class="cg-wrap" aria-hidden="true"></div><span>Black to play · Is Nf6 safe? ↗</span>
      </a></div>`;
    const preview = lesson.querySelector(".td-preview");
    if (training?.sample_fen) {
      const board = window.Chessground(preview.firstElementChild, {
        fen: training.sample_fen, orientation: "black", viewOnly: true, coordinates: false,
      });
      signal.addEventListener("abort", () => board.destroy(), { once: true });
    } else preview.hidden = true;
  }
}

let visit;
window.__todayHide = () => visit?.abort();
window.__todayShow = (query) => {
  window.__todayHide();
  visit = new AbortController();
  const { signal } = visit;
  const mode = query.get("lesson");
  const hour = new Date().getHours();
  el("tdHello").textContent = mode === "sample" ? "King safety" : mode === "paste" ? "Review one game"
    : hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  lesson.hidden = false;
  lesson.textContent = "Preparing your lesson…";
  el("tdDebrief").hidden = true;
  el("tdLearning").hidden = true;
  const cards = root.querySelector(".td-grid");
  cards.hidden = ["sample", "paste"].includes(mode);
  if (cards.hidden) {
    window.scrollTo(0, 0);
    if (mode === "paste") paste(signal);
    else sample(lesson, signal).catch((error) => {
      if (!signal.aborted) lesson.textContent = error.message;
    });
    return;
  }

  const data = {};
  const fill = async (id, key, path, render) => {
    const card = el(id);
    card.replaceChildren();
    try {
      const value = await api(path, { signal });
      if (signal.aborted) return;
      data[key] = value;
      card.innerHTML = render(value);
      card.hidden = !card.innerHTML;
    } catch (error) {
      if (!signal.aborted) card.textContent = error.message;
    }
  };
  void Promise.all([
    fill("tdDebrief", "look", "/api/debrief", debrief),
    fill("tdDaily", "day", `/api/daily/today?day=${localDay()}`, daily),
    fill("tdNext", "training", "/api/training", nextDrill),
    fill("tdGames", "recent", "/api/reviews?limit=6&order=played", games),
  ]).then(() => {
    if (!signal.aborted) recommend(data, signal);
  });
  el("tdReport").replaceChildren();
  report().then((html) => { if (!signal.aborted) el("tdReport").innerHTML = html; },
    (error) => { if (!signal.aborted) el("tdReport").textContent = error.message; });
};
