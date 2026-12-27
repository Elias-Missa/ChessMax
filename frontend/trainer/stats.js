/* Puzzle ratings, accuracy and finished playouts. */

import { api, el, escapeHtml, opponentName, registerView, show } from "./core.js";
import { themeName } from "./feed.js";
import { reviewPlayout } from "./playout.js";
import { showSkills } from "./skills.js";

let playouts = [];

registerView("stats", {
  tagline: "Your progress at a glance.",
  async enter() {
    // Reading new games can take a while, and the rest of the page need not wait.
    void showSkills();
    const [stats, recent] = await Promise.all([api("/api/stats"), api("/api/playout/recent")]);
    playouts = recent.playouts;
    render(stats);
  },
});

const share = (row) => (row.attempts ? `${Math.round(row.accuracy_pct)}% of ${row.attempts}` : "—");

function render(stats) {
  el("stats-ratings").innerHTML = [["tactical", "Tactics"], ["quiet", "Quiet moves"]].map(([kind, label]) => {
    const r = stats.puzzle_ratings[kind];
    return `<div><span class="label">${label}</span><strong>${r.rated ? r.rating : "—"}</strong>
      <span class="hint">${r.rated ? `likely ${r.low} to ${r.high}, ${r.rated} rated` : "none rated yet"}</span></div>`;
  }).join("");
  el("stats-overall").textContent = share(stats.overall);
  el("stats-quiet").textContent = share(stats.quiet);
  el("stats-tactical").textContent = share(stats.tactical);
  const p = stats.playouts;
  el("stats-playouts").textContent = p.total ? `${p.wins} won, ${p.draws} drawn, ${p.losses} lost` : "—";
  list("stats-themes", stats.theme_accuracy, (row) => (
    `<a href="/puzzles?theme=${encodeURIComponent(row.theme)}">${escapeHtml(themeName(row.theme))}</a>`));
  list("stats-openings", stats.opening_accuracy, (row) => escapeHtml(row.opening));
  el("stats-playout-games").innerHTML = playouts.map((game, i) => (
    `<li><span>${escapeHtml(String(game.timestamp).slice(0, 10))}, ${escapeHtml(opponentName(game.engine, game.maia_rating))}</span>`
    + `<strong>${escapeHtml(game.result)}</strong>`
    + `<button type="button" class="btn-ghost" data-game="${i}">Replay</button></li>`)).join("")
    || "<li>No games yet.</li>";
  chart(stats.rating_history);
}

/** Weakest first, and only where there is enough to say something. */
function list(id, rows, name) {
  const shown = rows.filter((r) => r.attempts >= 3).sort((a, b) => a.accuracy_pct - b.accuracy_pct);
  el(id).innerHTML = shown.map((row) => `<li><span>${name(row)}</span><strong>${share(row)}</strong></li>`).join("")
    || "<li>Needs at least 3 puzzles of one kind.</li>";
}

el("stats-playout-games").addEventListener("click", (event) => {
  const button = event.target.closest("[data-game]");
  if (!button) return;
  reviewPlayout(playouts[Number(button.dataset.game)]);
  show("playout");
});

function chart(history) {
  const host = el("stats-chart");
  if (history.length < 2) {
    host.innerHTML = '<p class="hint">Solve a few rated puzzles to see a line here.</p>';
    return;
  }
  const values = history.map((h) => Number(h.rating));
  const [low, high] = [Math.min(...values), Math.max(...values)];
  const [w, h, left] = [800, 200, 52];
  const x = (i) => left + (i / (values.length - 1)) * (w - left - 10);
  const y = (v) => 14 + (1 - (v - low) / Math.max(1, high - low)) * (h - 28);
  const points = values.map((v, i) => `${x(i).toFixed(1)},${y(v).toFixed(1)}`).join(" ");
  host.innerHTML = `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="Rating from ${values[0]} to ${values.at(-1)}">
    ${[high, low].map((v) => `<line x1="${left}" x2="${w}" y1="${y(v)}" y2="${y(v)}" class="grid"/>
      <text x="0" y="${y(v) + 5}">${v}</text>`).join("")}
    <polyline points="${points}" /><circle cx="${x(values.length - 1)}" cy="${y(values.at(-1))}" r="4" /></svg>`;
}
