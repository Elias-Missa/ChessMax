/* The signed-in front page: what to do now, and what is new. Every part loads
 * on its own, so one that fails does not take the others with it. */

const { api, escapeHtml } = window.ChessMax;
const root = document.getElementById("today-root");

root.innerHTML = `
  <main class="td-page">
    <h1 class="td-title" id="tdHello">Today</h1>
    <div class="td-grid">
      <section class="td-card td-wide td-debrief" id="tdDebrief" aria-label="Look back on your last game" hidden></section>
      <section class="td-card td-main" id="tdDaily" aria-label="Daily check-in"></section>
      <section class="td-card" id="tdNext" aria-label="Next drill"></section>
      <section class="td-card" id="tdReport" aria-label="Latest report"></section>
      <section class="td-card td-wide" id="tdGames" aria-label="Recent games"></section>
    </div>
  </main>`;
const el = (id) => document.getElementById(id);

const daily = async () => {
  const day = await api(`/api/daily/today?day=${localDay()}`);
  const done = day.phases.map((p) => (
    `<li class="${p.status === "done" ? "is-done" : ""}">${escapeHtml(p.title)}</li>`)).join("");
  const minutes = Math.round(day.target_total / 60);
  return `<h2>${day.study ? "Today’s study session" : "Daily check-in"}</h2>
    ${day.study ? `<p class="td-note">Session ${day.study.session} of ${day.study.sessions}, week ${day.study.week} of your plan</p>` : ""}
    <p>${day.complete ? "Done for today. Come back tomorrow."
    : `${day.phases_done} of ${day.phases_total} parts done, about ${minutes} minutes in all.`}</p>
    <ol class="td-phases">${done}</ol>
    <p class="td-note">${day.streak.current ? `${day.streak.current} day${day.streak.current === 1 ? "" : "s"} in a row` : "No streak yet"}</p>
    <a class="td-button" href="/daily">${day.complete ? "See the calendar" : day.phases_done || day.active_phase ? "Carry on" : "Start"}</a>`;
};

const ENDED = { won: "You won", lost: "You lost", drew: "You drew" };
const debrief = async () => {
  const { waiting: [game] } = await api("/api/debrief");
  el("tdDebrief").hidden = !game;
  if (!game) return "";
  return `<h2>Two minutes on your last game?</h2>
    <p>${ENDED[game.outcome] || "You played"} against ${escapeHtml(game.opponent || "an opponent")}.
      ${game.moments === 1 ? "One move" : `${game.moments} moves`} mattered most.</p>
    <a class="td-button" href="/training/debrief?game=${encodeURIComponent(game.game_id)}">Look back</a>`;
};

const nextDrill = async () => {
  const { queue, recommended } = await api("/api/training");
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
const games = async () => {
  const { reviews } = await api("/api/reviews?limit=6&order=played");
  if (!reviews.length) {
    return `<h2>Recent games</h2><p>Link your Chess.com or Lichess name and your games are reviewed for you, or paste one.</p>
      <a class="td-button" href="/profile">Link an account</a> <a class="td-link" href="/game-review">Paste a game</a>`;
  }
  return `<h2>Recent games</h2><ul class="td-games">${reviews.map((g) => {
    const result = (SCORE[g.result] || ["", ""])[g.user_color === "white" ? 0 : 1];
    return `<li><button type="button" data-game="${escapeHtml(g.game_id)}">
      <span class="td-result is-${result}">${result || "—"}</span>
      <span class="td-who">vs ${escapeHtml(g.opponent || "?")}</span>
      <span class="td-note">${escapeHtml(g.opening_name || "")}</span>
      <span class="td-note">${g.accuracy == null ? "" : `${Math.round(g.accuracy)}% accuracy`}</span>
      <span class="td-note">${date(g.played_at)}</span></button></li>`;
  }).join("")}</ul><a class="td-link" href="/game-review/library">All games</a>`;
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

window.__todayShow = () => {
  const hour = new Date().getHours();
  el("tdHello").textContent = hour < 12 ? "Good morning" : hour < 18 ? "Good afternoon" : "Good evening";
  for (const [id, fill] of [["tdDebrief", debrief], ["tdDaily", daily], ["tdNext", nextDrill], ["tdReport", report], ["tdGames", games]]) {
    fill().then(
      (html) => { el(id).innerHTML = html; },
      (error) => { el(id).innerHTML = `<p class="td-note">${escapeHtml(error.message)}</p>`; },
    );
  }
};
