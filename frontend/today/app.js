/* Today: one card that says what to do now, and one button that does it. The
 * server chooses (server/chooser.py, server/today.py); this page only shows it. */

import { parsePgn, storedReview } from "../vol/game.js";
import { sample } from "./lesson.js";
import { calendar } from "./calendar.js";
import { ruleCard } from "./rule.js";

const { api, escapeHtml, localDay } = window.ChessMax;
const root = document.getElementById("today-root");

root.innerHTML = `
  <main class="td-page">
    <h1 class="td-title" id="tdHello">Today</h1>
    <section class="td-card td-lead" id="tdLesson" hidden></section>
    <div class="td-grid">
      <section class="td-card td-wide" id="tdRule" aria-label="Your rule" hidden></section>
      <section class="td-card td-wide" id="tdGames" aria-label="Recent games" hidden></section>
      <section class="td-card" id="tdDays" aria-label="Your days"></section>
      <section class="td-card" id="tdOwn"><h2>Choose yourself</h2>
        <p>Every exercise on its own: puzzles, threats, endgames, forced lines and more.</p>
        <a class="td-button" href="/training">All exercises</a></section>
    </div>
  </main>`;
const el = (id) => document.getElementById(id);
const POLL_MS = 2500;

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

function date(text) {
  const parsed = new Date(String(text || "").replace(" ", "T"));
  return Number.isNaN(parsed.getTime()) ? "" : parsed.toLocaleDateString(undefined, { day: "numeric", month: "short" });
}

el("tdGames").addEventListener("click", (event) => {
  const button = event.target.closest("[data-game]");
  if (button) void window.ChessMax.openReview(button.dataset.game);
});

const lesson = el("tdLesson");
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

// ── The one card ─────────────────────────────────────────────────────────

const ENDED = { won: "win", lost: "loss", drew: "draw" };
const minutes = (seconds) => Math.floor(seconds / 60);

function theCard(day) {
  const { focus, session, look, minutes: length } = day;
  const begun = session && session.seconds > 0;
  const done = begun && session.seconds >= 60 * session.minutes;
  const spent = begun ? minutes(session.seconds) : 0;
  const first = look && !begun
    ? `<p>First, your ${ENDED[look.outcome] || "game"} against ${escapeHtml(look.opponent || "an opponent")}: ${
      look.moments === 1 ? "the move that mattered" : `the ${look.moments} moves that mattered`}.</p>` : "";
  const title = done ? "Done for today" : spent ? `${spent} of ${session.minutes} minutes done` : `${length} minutes`;
  lesson.innerHTML = `<p class="td-kicker">${done ? `${spent} minutes${session.answered ? `, ${session.right} of ${session.answered} right` : ""}` : "Your session"}</p>
    <h2>${title}</h2>
    <p class="td-focus">Focus: <strong>${escapeHtml(focus.name)}</strong></p>
    <p>${escapeHtml(done ? `For your next game: ${day.rule}` : focus.why[0])}</p>
    ${first}
    ${day.games || day.accounts ? "" : '<p class="td-note">It gets much better with your own games: <a href="/profile">link an account</a> or <a href="/?lesson=paste">paste one</a>.</p>'}
    ${begun && !done ? `<progress max="${60 * session.minutes}" value="${session.seconds}" aria-label="Time done"></progress>` : ""}
    <div class="td-actions"><a class="${done ? "td-choice" : "td-button"} td-go" id="tdGo" href="/session${done ? "?more=1" : ""}">${
      done ? "Five more minutes" : begun ? "Carry on" : "Start"}</a>${day.games ? "" : sampleLink}</div>
    <details class="td-more"><summary>Why this, and how to change it</summary>
      <ul>${focus.why.map((line) => `<li>${escapeHtml(line)}</li>`).join("")}</ul>
      ${focus.cost !== null && !focus.reach_known ? `<p class="td-note">What is within your reach is not counted here: that needs the model of human play, which has not looked at your games.</p>` : ""}
      <p class="td-note">Half of your time goes to it for two weeks. Today is day ${focus.day} of ${focus.days}. The other half is mixed, so that nothing is forgotten.</p>
      <form>
        <fieldset><legend>Work on</legend>${focus.choices.map((c) => `
          <label class="td-pick"><input type="radio" name="skill" value="${c.skill}" ${c.skill === focus.skill ? "checked" : ""}>
            <span><b>${escapeHtml(sentence(c.name))}</b> <small>${escapeHtml(c.about)}${
              c.cost == null ? "" : ` · ${c.cost ? `${points(c.cost)} points a game` : "nothing lost"}`}</small></span></label>`).join("")}
        </fieldset>
        <fieldset class="td-lengths"><legend>Minutes a day</legend>${day.lengths.map((n) => `
          <label><input type="radio" name="minutes" value="${n}" ${n === length ? "checked" : ""}> ${n}</label>`).join("")}
        </fieldset><p class="td-note" role="status"></p>
      </form>
    </details>`;
  const form = lesson.querySelector("form");
  form.onchange = async ({ target }) => {
    const note = form.querySelector("[role=status]");
    try {
      if (target.name === "skill") await api("/api/today/focus", { method: "PUT", body: { skill: target.value } });
      else await api("/api/today/minutes", { method: "PUT", body: { minutes: Number(target.value), day: localDay() } });
      const next = await api(`/api/today?day=${localDay()}`);
      if (!lesson.contains(form)) return;
      theCard(next);
      lesson.querySelector("details").open = true;
      lesson.querySelector(`input[name=${target.name}]:checked`).focus();
    } catch (error) { note.textContent = error.message; }
  };
}

const sentence = (text) => text[0].toUpperCase() + text.slice(1);
const points = (cost) => (cost >= 10 ? Math.round(cost) : cost.toFixed(1));

// ── A new account ────────────────────────────────────────────────────────

/** Three questions, and where the games are. */
function askThree({ goals, lengths, minutes: usual }) {
  lesson.innerHTML = `<p class="td-kicker">Three questions</p>
    <h2>Then we start with your last lost game</h2>
    <form class="td-setup">
      <label>1. What is your rating, about?
        <input name="rating" type="number" inputmode="numeric" min="100" max="3200" step="1" required placeholder="1200"></label>
      <fieldset><legend>2. What do you want to get better at first?</legend>${goals.map((g) => `
        <label class="td-pick"><input type="radio" name="goal" value="${g.skill}" required> <span>${escapeHtml(g.label)}</span></label>`).join("")}</fieldset>
      <fieldset class="td-lengths"><legend>3. How many minutes a day?</legend>${lengths.map((n) => `
        <label><input type="radio" name="minutes" value="${n}" ${n === usual ? "checked" : ""}> ${n}</label>`).join("")}</fieldset>
      <fieldset class="td-names"><legend>Where do you play? One name is enough</legend>
        <label>Chess.com<input name="chesscom" maxlength="64" autocapitalize="none" autocomplete="off" spellcheck="false" placeholder="your name there"></label>
        <label>Lichess<input name="lichess" maxlength="64" autocapitalize="none" autocomplete="off" spellcheck="false" placeholder="your name there"></label></fieldset>
      <div class="td-actions"><button type="submit" class="td-button">Find my last lost game</button>
        <button type="button" class="td-choice" data-paste>Paste a game</button>${sampleLink}</div>
      <p class="td-note" role="status">Only your public games are read. No password is needed.</p>
    </form>`;
  const form = lesson.querySelector("form");
  const note = form.querySelector("[role=status]");
  const save = async (then) => {
    const { rating, goal, minutes: length, chesscom, lichess } = form.elements;
    const names = { chesscom: chesscom.value.trim(), lichess: lichess.value.trim() };
    if (then === "games" && !names.chesscom && !names.lichess) {
      note.textContent = "Fill in one of the two names, or paste a game.";
      chesscom.focus();
      return;
    }
    try {
      await api("/api/today/setup", { method: "POST", body: {
        rating: Number(rating.value), goal: goal.value, minutes: Number(length.value), day: localDay(),
      } });
      if (then === "paste") { void window.__shellNavigate("/?lesson=paste"); return; }
      await api("/api/sync/accounts", { method: "PUT", body: names });
      await api("/api/sync", { method: "POST", body: {} });
      void window.__shellNavigate("/");
    } catch (error) { note.textContent = error.message; }
  };
  form.onsubmit = (event) => { event.preventDefault(); void save("games"); };
  form.querySelector("[data-paste]").onclick = () => { if (form.reportValidity()) void save("paste"); };
}

/** The games are on their way: wait for the first review, then say what it is. */
async function firstGame(signal) {
  const say = (html) => {
    lesson.innerHTML = `<p class="td-kicker">Your last lost game</p><h2>Looking for it…</h2>${html}`;
  };
  say('<p role="status">Reading your latest games. The first one takes a few seconds.</p>');
  for (;;) {
    const sync = await api("/api/sync", { signal });
    const day = await api(`/api/today?day=${localDay()}`, { signal });
    if (signal.aborted) return;
    if (day.look) { theCard(day); void fillGames(signal); return; }
    if (!sync.running) {
      const wrong = sync.accounts.map((a) => a.detail).filter(Boolean).join(" ");
      theCard(day);
      lesson.insertAdjacentHTML("afterbegin", `<p class="td-notice" role="status">${escapeHtml(wrong
        || (day.games ? "Your latest games had no clear turning point, so today begins on new boards."
          : "No games with clock times were found under that name in the last year."))}
        <a href="/profile">Change the name</a> or <a href="/?lesson=paste">paste a game</a>.</p>`);
      return;
    }
    const [one] = sync.accounts.filter((a) => a.total);
    if (one) say(`<p role="status">${one.total} games found. Reviewing the one you lost last.</p>`);
    await new Promise((resolve) => { setTimeout(resolve, POLL_MS); });
    if (signal.aborted) return;
  }
}

async function fillGames(signal) {
  const card = el("tdGames");
  try {
    const recent = await api("/api/reviews?limit=6&order=played", { signal });
    if (signal.aborted) return;
    card.innerHTML = games(recent);
  } catch (error) {
    if (signal.aborted) return;
    card.textContent = error.message;
  }
  card.hidden = !card.innerHTML;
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
  lesson.textContent = "Loading…";
  const cards = root.querySelector(".td-grid");
  cards.hidden = true;
  const failed = (error) => { if (!signal.aborted) lesson.textContent = error.message; };
  if (mode === "sample" || mode === "paste") {
    window.scrollTo(0, 0);
    if (mode === "paste") paste(signal);
    else sample(lesson, signal).catch(failed);
    return;
  }
  api(`/api/today?day=${localDay()}`, { signal }).then(async (day) => {
    if (signal.aborted) return;
    cards.hidden = Boolean(day.setup);
    if (day.setup) { askThree(day.setup); return; }
    void fillGames(signal);
    void calendar(el("tdDays"), signal);
    void ruleCard(el("tdRule"), signal);
    // Nothing reviewed yet although an account is linked: the first sync is on its way.
    if (!day.games && day.accounts) await firstGame(signal);
    else theCard(day);
  }).catch(failed);
};
