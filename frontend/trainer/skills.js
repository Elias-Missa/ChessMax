/* Did practice reach the player's games? Each skill before and after (server/skills.py). */

import { api, el, escapeHtml, isShowing } from "./core.js";

let asked = 0;

const games = (n) => `${n} game${n === 1 ? "" : "s"}`;
const day = (iso) => new Date(iso).toLocaleDateString(undefined, { day: "numeric", month: "long", year: "numeric" });
const status = (text) => { el("skills-status").textContent = text; };

export async function showSkills(speed = "") {
  const mine = ++asked;
  const still = () => mine === asked;
  if (!el("skills-list").childElementCount) status("Looking at your games…");
  try {
    let report;
    let before = Infinity;
    do {
      report = await api(`/api/skills${speed ? `?speed=${encodeURIComponent(speed)}` : ""}`);
      if (!still()) return;
      if (report.left) {
        // Another game can arrive while these are read, but the pile has to shrink.
        if (report.left >= before) throw new Error("Your games could not all be read. Try again later.");
        before = report.left;
        status(`Reading your reviewed games, ${report.left} to go…`);
      }
    } while (report.left && isShowing("stats"));
    if (!report.left) render(report);
  } catch (error) {
    if (still()) status(error.message);
  }
}

function render(report) {
  const some = report.speeds.length > 0;
  status(some ? "" : "This needs reviewed games from Chess.com or Lichess. Make a report under Progress, or link your account in your profile, and they appear here.");
  const select = el("skills-speed");
  select.innerHTML = report.speeds.map((s) => (
    `<option value="${escapeHtml(s.id)}"${s.id === report.speed ? " selected" : ""}>${escapeHtml(s.id)} (${s.games})</option>`)).join("");
  select.parentElement.classList.toggle("hidden", report.speeds.length < 2);

  const trained = report.skills.filter((s) => s.state !== "not_practised");
  const rest = report.skills.filter((s) => s.state === "not_practised");
  el("skills-list").innerHTML = trained.map(skill).join("");
  if (some && !trained.length) {
    status("Once you practise a skill here, this compares your games from before with the ones since.");
  }
  const more = el("skills-rest");
  more.classList.toggle("hidden", !rest.length);
  more.open = some && !trained.length;
  more.querySelector("summary").textContent = `Not practised yet (${rest.length})`;
  more.querySelector("ul").innerHTML = rest.map((s) => `<li>
    <div class="skill-top"><strong>${escapeHtml(s.name)}</strong><a href="${s.route}">Practise</a></div>
    ${s.now ? `<p class="skill-numbers"><b>${s.now.text}</b> <span>${escapeHtml(s.measure)}, in ${games(s.now.games)}</span></p>`
    : '<p class="hint">It has not come up in your reviewed games.</p>'}</li>`).join("");
  const note = el("skills-note");
  note.classList.toggle("hidden", !trained.length);
  note.textContent = `From your reviewed ${report.speed} games, before your first drill and since. This shows whether your games changed, not why: a skill you picked because it looked bad often looks better later by luck alone.`;
}

const tone = (s) => (s.level === "clear" ? (s.better ? " is-better" : " is-worse") : "");

function skill(s) {
  const { before, after, opponents } = s;
  const played = before || after;
  const sides = [before && `${games(before.games)} before`, after && `${games(after.games)} since ${day(s.since)}`];
  return `<li data-skill="${s.id}">
    <div class="skill-top"><strong>${escapeHtml(s.name)}</strong><span class="skill-verdict${tone(s)}">${escapeHtml(s.verdict)}</span></div>
    ${played ? `<p class="skill-numbers"><b>${before ? before.text : "—"}</b> before, <b>${after ? after.text : "—"}</b> since
      <span>${escapeHtml(s.measure)}</span></p>` : ""}
    <p class="hint">${[...sides.filter(Boolean), `${s.drills} answer${s.drills === 1 ? "" : "s"} in practice`].join(", ")}.</p>
    <p class="hint">${escapeHtml(s.detail)}</p>
    ${opponents.before && opponents.after
    ? `<p class="hint">Your opponents in the same games: ${opponents.before.text}, then ${opponents.after.text}.</p>` : ""}
    ${s.ideas?.length ? ideas(s.ideas) : ""}
    ${s.examples?.length ? `<p class="hint">Missed lately: ${s.examples.map((e) => (
    `<button type="button" class="skill-game" data-game="${escapeHtml(e.game_id)}" data-ply="${e.ply}">${escapeHtml(e.idea || "a tactic")}</button>`)).join(", ")}</p>` : ""}
    <p><a href="${s.route}">Practise</a></p>
  </li>`;
}

/** Counts, not percentages: most ideas come up a handful of times. */
function ideas(rows) {
  const cell = (side) => (side ? `${Math.round(side.value * side.times)} of ${side.times}` : "—");
  return `<details><summary>By idea</summary><table class="skill-ideas">
    <tr><th>Found</th><th>Before</th><th>Since</th></tr>
    ${rows.map((r) => `<tr><td>${escapeHtml(r.name)}${r.level === "clear" ? ` <span class="skill-verdict${tone(r)}">${escapeHtml(r.verdict)}</span>` : ""}</td>
      <td>${cell(r.before)}</td><td>${cell(r.after)}</td></tr>`).join("")}</table></details>`;
}

el("skills-speed").addEventListener("change", (event) => void showSkills(event.target.value));
el("skills").addEventListener("click", (event) => {
  const button = event.target.closest("[data-game]");
  if (button) void window.ChessMax.openReview(button.dataset.game, Number(button.dataset.ply));
});
