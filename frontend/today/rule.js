/* The rule for the next games, and how it is going. The server counts and judges
 * (server/rules.py); only what it calls clear is said as a change. */

const { api, escapeHtml } = window.ChessMax;

const percent = (some, all) => `${Math.round((100 * some) / all)}%`;
const times = (n) => (n === 1 ? "once" : `${n} times`);
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

/** What the games with the rule say, without comparing. */
function soFar(r) {
  const games = plural(r.games, `${r.speed} game`);
  if (!r.times) return `It did not come up in ${games}.`;
  return `It came up ${times(r.times)} in ${games}. ${r.right} of ${r.times} went without a mistake${
    r.timed ? `, and you took your time for ${r.slow} of ${r.timed}` : ""}.`;
}

/** The two comparisons, each with its own certainty. */
function result(r) {
  const { before, verdict } = r;
  if (!before) return ["There are too few games from before this rule to compare with."];
  const out = [];
  if (!verdict.slow || !r.timed || !before.timed) out.push("Too few of these games have clock times to say whether you take your time.");
  else {
    const numbers = `${percent(r.slow, r.timed)} of the time, ${percent(before.slow, before.timed)} before`;
    out.push({
      more: `You take your time there more often now: ${numbers}.`,
      fewer: `You take your time there less often now: ${numbers}.`,
      same: `You took your time ${numbers}. That is too close to call.`,
    }[verdict.slow.change]);
  }
  if (verdict.wrong && r.times && before.times) {
    const numbers = `${percent(r.times - r.right, r.times)} of the time, ${percent(before.times - before.right, before.times)} before`;
    out.push({
      more: `You make more mistakes there now: ${numbers}.`,
      fewer: `You make fewer mistakes there now: ${numbers}.`,
      same: `Mistakes there: ${numbers}. Too close to call: a change in mistakes usually takes about 100 games to show.`,
    }[verdict.wrong.change]);
  }
  return out;
}

function draw(host, { rule: r, choices, past }) {
  host.hidden = !r;
  if (!r) return;
  const { before } = r;
  host.innerHTML = `<p class="td-kicker">Your rule${r.done ? ": the result" : ""}</p>
    <h2>${escapeHtml(r.text)}</h2>
    ${r.done ? result(r).map((line) => `<p>${escapeHtml(line)}</p>`).join("")
    : r.games ? `<p>${escapeHtml(soFar(r))}</p>` : `<p>Keep it in mind in your next games. Each one is counted here${
      before?.times ? `. Until now it came up about ${times(Math.round(before.times / before.games) || 1)} a game` : ""}.</p>`}
    ${r.done ? `<p class="td-note">${escapeHtml(soFar(r))}</p>
      <div class="td-actions"><button type="button" class="td-button" data-next>Next rule</button>
        <button type="button" class="td-choice" data-keep>Keep it for more games</button></div>`
    : `<progress max="${r.needed}" value="${r.games}" aria-label="Games counted"></progress>
      <p class="td-note">${r.games} of ${r.needed} games. Then it gets a result.</p>`}
    ${r.examples.length ? `<p class="td-note">Mistakes there: ${r.examples.map((m, i) => `<a href="/game-review?game=${
      encodeURIComponent(m.game_id)}&ply=${m.ply}">${["the latest", "one before", "another"][i]}</a>`).join(", ")}</p>` : ""}
    <details class="td-more"><summary>How this is counted, and other rules</summary>
      <ul><li>${escapeHtml(r.moment)} The board decides that, whatever you played.</li>
        <li>You took your time: at least as long as for your other moves in that game. Moves short of time do not count.
          It shows that you use the rule, not that the move was better.</li>
        <li>A mistake costs 10 points of winning chances or more.</li></ul>
      <form><fieldset><legend>Keep another rule</legend>${choices.map((c) => `
        <label class="td-pick"><input type="radio" name="rule" value="${c.key}" ${c.key === r.key ? "checked" : ""}>
          <span>${escapeHtml(c.text)}</span></label>`).join("")}</fieldset>
        <div class="td-actions" hidden><button class="td-choice">Change to this rule</button></div>
        <p class="td-note" hidden>${r.games && !r.done ? `The one you have now ends early, after ${plural(r.games, "game")}.` : ""}</p></form>
      ${past.length ? `<h3>Before</h3><ul>${past.map((p) => `<li><b>${escapeHtml(p.text)}</b> ${
        escapeHtml(p.verdict ? result(p).join(" ") : `Ended after ${plural(p.games, "game")}, too early for a result.`)}</li>`).join("")}</ul>` : ""}
      <p class="td-note" role="status"></p>
    </details>`;
  const change = async (path, method, body, open) => {
    try {
      const next = await api(path, { method, body });
      if (!host.isConnected) return;
      draw(host, next);
      if (open) {
        host.querySelector("details").open = true;
        host.querySelector("summary").focus();
      }
    } catch (error) {
      host.querySelector("details").open = true;
      host.querySelector("[role=status]").textContent = error.message;
    }
  };
  // Only the button changes it: a stray tap must not end a rule with games behind it.
  const form = host.querySelector("form");
  form.onchange = () => {
    for (const node of form.querySelectorAll(".td-actions, .td-note")) node.hidden = form.elements.rule.value === r.key;
  };
  form.onsubmit = (event) => {
    event.preventDefault();
    void change("/api/rule", "PUT", { rule: form.elements.rule.value }, true);
  };
  if (r.done) {
    host.querySelector("[data-next]").onclick = () => void change("/api/rule", "PUT", {});
    host.querySelector("[data-keep]").onclick = () => void change("/api/rule/keep", "POST", {});
  }
}

export async function ruleCard(host, signal) {
  try {
    const state = await api("/api/rule", { signal });
    if (!signal.aborted) draw(host, state);
  } catch (error) {
    if (signal.aborted) return;
    host.hidden = false;
    host.textContent = error.message;
  }
}
