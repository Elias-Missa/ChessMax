/* Insights: the questions a player asks, with a straight answer to each.
 *
 * server/insights_answers.py decides every word and number here. This file
 * draws them, opens the moves they rest on, and starts the drill. */
(function () {
  "use strict";

  const root = document.getElementById("insights-answers");
  if (!root) return;

  const { escapeHtml } = window.ChessMax;
  const SETTLING_GAMES = 100;

  let answers = null;
  let meta = {};
  let games = 0;
  let cut = "moment";
  let part = null;

  const isNum = (v) => typeof v === "number" && Number.isFinite(v);

  function figure(v, unit) {
    if (!isNum(v)) return "—";
    return unit === "score" ? `${Math.round(v * 100)}%` : v.toFixed(1);
  }

  // ── Rating left on the board ────────────────────────────────────────────

  function freeHtml() {
    const { free } = answers;
    if (!free) return "";
    const cuts = free.cuts || [];
    const now = cuts.find((c) => c.id === cut) || cuts[0];
    return `<section class="insights-panel an-free">
      <div class="an-free-head">
        <p class="eyebrow">Rating left on the board</p>
        ${isNum(free.points) ? `<b class="an-big">${free.points}</b><span class="an-unit">points</span>` : ""}
        <p>${escapeHtml(free.text)}</p>
      </div>
      ${now ? `<div class="an-free-cuts">
        <div class="an-seg" role="group" aria-label="How to split it">${cuts.map((c) =>
          `<button type="button" data-cut="${c.id}" aria-pressed="${c === now}">${escapeHtml(c.title)}</button>`).join("")}</div>
        <ul class="an-parts">${now.parts.map((p) => partHtml(p, now.parts[0].share)).join("")}</ul>
      </div>` : ""}
    </section>`;
  }

  function partHtml(p, most) {
    const open = part === p.id;
    return `<li>
      <button type="button" class="an-part" data-part="${p.id}" aria-expanded="${open}">
        <span class="an-part-name">${escapeHtml(p.label)}</span>
        <span class="an-bar" aria-hidden="true"><i style="width:${Math.max(2, 100 * p.share / (most || 1))}%"></i></span>
        <span class="an-part-pts"><b>${p.points}</b> points</span>
        <span class="an-part-n">${p.moves} move${p.moves === 1 ? "" : "s"}, ${p.games} game${p.games === 1 ? "" : "s"}</span>
      </button>
      ${open ? spotsHtml(p.examples) : ""}
    </li>`;
  }

  // ── The questions ───────────────────────────────────────────────────────

  function rowsHtml(rows) {
    if (!rows.length) return "";
    const pair = rows.some((r) => isNum(r.expected));
    const unit = rows[0].unit === "score" ? "" : `<caption>In ${escapeHtml(rows[0].unit)}. Less is better.</caption>`;
    return `<table class="an-table">${unit}
      <thead><tr><th scope="col"><span class="an-hidden">What</span></th><th scope="col">You</th>
        ${pair ? '<th scope="col">Expected</th>' : ""}<th scope="col">From</th></tr></thead>
      <tbody>${rows.map((r) => {
        const sure = r.level === "clear" ? (r.kind === "leak" ? " is-bad" : " is-good") : "";
        return `<tr><th scope="row">${escapeHtml(r.label)}</th><td class="an-you${sure}">${figure(r.you, r.unit)}</td>
          ${pair ? `<td>${figure(r.expected, r.unit)}</td>` : ""}<td>${r.n} ${escapeHtml(r.n_unit)}</td></tr>`;
      }).join("")}</tbody></table>`;
  }

  function spotsHtml(spots) {
    if (!spots || !spots.length) return "";
    return `<ul class="an-spots">${spots.map((s) => `<li><button type="button" data-game="${escapeHtml(s.game_id)}" data-ply="${s.ply}">
      <b>vs ${escapeHtml(s.opponent || "your opponent")}, move ${s.move_no}</b><span>${escapeHtml(s.note)}</span></button></li>`).join("")}</ul>`;
  }

  function boardsHtml(boards) {
    if (!boards || !boards.length) return "";
    return `<div class="an-boards">${boards.map((b, i) => `<figure>
      <div class="an-board" data-board="${i}" role="img" aria-label="Position after ${escapeHtml(b.line.slice(-1)[0] || "the start")}"></div>
      <figcaption><b>${b.losses} of ${b.n} lost</b><span>${escapeHtml(b.opening || "")} as ${b.user_color === "white" ? "White" : "Black"}</span>
        ${b.choose ? `<a href="/openings/build?${new URLSearchParams({ color: b.user_color, line: b.choose.join(",") })}">Choose your move here</a>` : ""}</figcaption>
    </figure>`).join("")}</div>`;
  }

  function questionHtml(q, open) {
    return `<details class="an-q" data-tone="${q.tone}" data-q="${q.id}"${open ? " open" : ""}>
      <summary>
        <span class="an-ask">${escapeHtml(q.question)}</span>
        <span class="an-verdict">${escapeHtml(q.verdict)}</span>
        ${q.worth ? `<span class="an-worth" title="What playing this like the rest of your game would bring">about ${q.worth} points</span>` : ""}
      </summary>
      <div class="an-body">
        <p>${escapeHtml(q.text)}</p>
        ${rowsHtml(q.rows)}
        ${boardsHtml(q.boards)}
        ${q.examples.length ? `<p class="an-label">From your games</p>${spotsHtml(q.examples)}` : ""}
        <p class="an-acts">
          ${q.drill ? drillHtml(q.drill) : ""}
          <button type="button" class="an-link" data-section="${q.section}">See the numbers</button>
        </p>
      </div>
    </details>`;
  }

  function drillHtml(d) {
    if (d.route) return `<a class="insights-primary an-go" href="${escapeHtml(d.route)}">${escapeHtml(d.label)}</a>`;
    if (d.game_id) return `<button type="button" class="insights-primary an-go" data-game="${escapeHtml(d.game_id)}" data-ply="${d.ply}">${escapeHtml(d.label)}</button>`;
    return `<span class="an-rule">${escapeHtml(d.label)}. ${escapeHtml(d.detail)}</span>`;
  }

  /** Few games settle few questions; a longer period costs nothing but time. */
  function moreHtml() {
    const unsettled = answers.questions.filter((q) => q.tone === "open" || q.tone === "warn").length;
    if (games >= SETTLING_GAMES || unsettled < 4 || Number(meta.window_days) >= 365) return "";
    return `<p class="an-more"><span>${unsettled} of these ${answers.questions.length} questions are not settled, because this report has only ${games} games.
      A longer period answers more of them.</span>
      <button type="button" class="insights-ghost" data-longer>Set up a report over the last year</button></p>`;
  }

  // ── Drawing ─────────────────────────────────────────────────────────────

  function render() {
    root.classList.toggle("hidden", !answers || !answers.questions.length);
    if (!answers || !answers.questions.length) { root.innerHTML = ""; return; }
    const open = new Set([...root.querySelectorAll(".an-q[open]")].map((d) => d.dataset.q));
    const first = !root.firstChild;
    root.innerHTML = `${freeHtml()}
      <section class="insights-panel">
        <div class="insights-panel-head"><h2>Your questions, answered</h2>
          <span class="count">What costs you most comes first</span></div>
        ${answers.note ? `<p class="an-note">${escapeHtml(answers.note)}</p>` : ""}
        ${moreHtml()}
        <div class="an-list">${answers.questions.map((q, i) =>
          questionHtml(q, first ? i === 0 || (q.tone === "bad" && i < 4) : open.has(q.id))).join("")}</div>
      </section>`;
    drawBoards();
  }

  function drawBoards() {
    const { boards = [] } = answers.questions.find((q) => q.boards && q.boards.length) || {};
    root.querySelectorAll(".an-q[open] [data-board]:empty").forEach((el) => {
      const b = boards[Number(el.dataset.board)];
      window.Chessground(el, { fen: b.fen, orientation: b.user_color, viewOnly: true, coordinates: false });
    });
  }

  root.addEventListener("click", (event) => {
    const { target } = event;
    const game = target.closest("[data-game]");
    if (game) { window.__insightsGoReview(game.dataset.game, Number(game.dataset.ply)); return; }
    const link = target.closest("a[href^='/']");
    if (link) { event.preventDefault(); window.__shellNavigate(link.getAttribute("href")); return; }
    const section = target.closest("[data-section]");
    if (section) { window.__insightsOpenDeepDive(section.dataset.section); return; }
    const chosen = target.closest("[data-cut]");
    const row = target.closest("[data-part]");
    if (chosen) { cut = chosen.dataset.cut; part = null; render(); refocus(`[data-cut="${cut}"]`); }
    else if (row) {
      const id = row.dataset.part;
      part = part === id ? null : id;
      render();
      refocus(`[data-part="${id}"]`);
    } else if (target.closest("[data-longer]")) {
      document.getElementById("insights-window").value = "365";
      const form = document.getElementById("insights-form");
      form.scrollIntoView({ block: "center" });
      document.getElementById("insights-generate").focus({ preventScroll: true });
    }
  });
  const refocus = (selector) => root.querySelector(selector)?.focus();
  // A board drawn while its card is closed has no size.
  root.addEventListener("toggle", drawBoards, true);

  window.__insightsAnswers = (metrics, nextMeta) => {
    const same = answers === (metrics && metrics.answers);
    answers = (metrics && metrics.answers) || null;
    meta = nextMeta || {};
    games = (metrics && metrics.games) || 0;
    if (same) return;
    part = null;
    root.innerHTML = "";
    render();
  };
})();
