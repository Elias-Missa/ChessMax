/* Today's session on the board. The server decides what comes next and when it is
 * enough (server/today.py); this counts the time and shows it. */

import { api, escapeHtml, goTo, localDay, stopwatch } from "./core.js";
import { queueView } from "./practice.js";

const watch = stopwatch("session");
let head = null;
/** The question just answered: reading the answer is counted with it. */
let answered = null;

const minutes = (seconds) => Math.floor(seconds / 60);

function show({ session, focus, question }) {
  head.innerHTML = `<div class="mode-title-row"><h3>${question?.part === "mixed" ? "Mixed" : "Your focus"}</h3>
      <span class="streak-badge">${minutes(session.seconds)} of ${session.minutes} min</span></div>
    <p class="mode-desc">${question?.part === "mixed" ? "Anything can come up here, and nothing says what."
    : `${escapeHtml(focus.name[0].toUpperCase() + focus.name.slice(1))}.`}</p>
    <progress class="session-bar" max="${60 * session.minutes}" value="${session.seconds}" aria-label="Time done today"></progress>`;
}

async function next() {
  const after = answered;
  const data = await api("/api/today/next", {
    method: "POST", body: { day: localDay(), after, seconds: after === null ? 0 : watch.seconds() },
  });
  answered = null;
  const { question } = data;
  head.classList.toggle("hidden", !question);
  if (question?.kind === "look") {
    void window.__shellNavigate(
      `/session/look?game=${encodeURIComponent(question.game_id)}&item=${question.item}`, { replace: true },
    );
    return { card: null, over: null };
  }
  if (question?.kind === "lesson") {
    void window.__shellNavigate(
      `/session/lesson?lesson=${encodeURIComponent(question.lesson)}&item=${question.item}`, { replace: true },
    );
    return { card: null, over: null };
  }
  if (question?.kind === "twin" || question?.kind === "think") {
    const name = question.kind === "twin" ? "twin" : "board";
    void window.__shellNavigate(
      `/session/${question.kind}?${name}=${question.ref}&item=${question.item}`, { replace: true },
    );
    return { card: null, over: null };
  }
  if (!question) return { card: null, over: data.ending };
  show(data);
  watch.restart();
  return { card: { ...question, kind: question.from || "new", fresh: question.kind === "new" } };
}

function end(host, over) {
  if (!over) { host.replaceChildren(); return; }
  const { answered: asked, right, new_answered: fresh, new_right: found, streak } = over;
  const nothing = !asked && !over.seconds;
  host.innerHTML = nothing ? `<div class="card"><h3>Nothing to ask yet</h3>
      <p>There are no positions here to practice with. Link your account or paste a game, and it begins with that.</p>
      <a class="btn-primary btn-wide" href="/profile">Link an account</a></div>`
    : `<div class="card session-end"><h3>Done for today</h3>
      <p>${minutes(over.seconds)} minutes. ${asked ? `${right} of ${asked} right${fresh ? `, ${found} of ${fresh} on boards you had never seen` : ""}.` : ""}</p>
      <p class="session-rule"><span>For your next game</span>${escapeHtml(over.rule)}</p>
      ${over.because ? `<p class="hint">Because you said: ${escapeHtml(over.because)}.</p>` : ""}
      ${over.thinking ? `<p class="hint">Because this is where your thinking usually breaks: ${escapeHtml(over.thinking)}.</p>` : ""}
      <p class="hint">${streak.current > 1 ? `${streak.current} days in a row.` : "What you missed comes back in the next days."}</p>
      <a class="btn-primary btn-wide" href="/">Back to Today</a>
      <button type="button" class="btn-ghost btn-wide" data-more>Five more minutes</button></div>`;
  const button = host.querySelector("[data-more]");
  if (button) button.onclick = () => goTo("/session?more=1");
}

queueView("session", [], {
  tagline: { title: "Today", text: "" },
  session: {
    async enter(node, query) {
      head = node;
      answered = null;
      if (query.get("more")) {
        await api("/api/today/more", { method: "POST", body: { day: localDay() } });
        // Coming back to this address must not add minutes again.
        history.replaceState({}, "", "/session");
      }
    },
    leave: () => watch.pause(),
    next,
    async answer(card, uci) {
      const r = await api(`/api/today/items/${card.item}/attempt`, {
        method: "POST", body: { move: uci, seconds: watch.seconds() },
      });
      if (r.status !== "continue") { answered = card.item; watch.restart(); }
      return r;
    },
    // Asked for again, a question starts from its first move.
    again: () => api("/api/today/next", { method: "POST", body: { day: localDay() } }),
    skip: (card) => api(`/api/today/items/${card.item}/skip`, { method: "POST", body: { seconds: watch.seconds() } }),
    end,
  },
});
