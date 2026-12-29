/* The front page of the repertoire: how much is covered, what is due, and the
 * biggest gap for each colour. */

import { api, buildLink, chessAt, count, escapeHtml, hideToast, lineText, often, percent, post, sanLine, toast } from "./board.js";

const SHOWN = 8;
const COLORS = ["white", "black"];
const NAME = { white: "White", black: "Black" };
const GOAL_WORDS = {
  25: "Short: positions you meet once in 25 games", 50: "Basic: once in 50 games",
  100: "Solid: once in 100 games", 200: "Deep: once in 200 games", 400: "Tournament: once in 400 games",
};

export function homeView(root) {
  root.innerHTML = `
    <header class="op-head">
      <div><h1>Your openings</h1><p data-el="lead">Loading…</p></div>
      <div class="op-head-actions" data-el="actions"></div>
    </header>
    <p class="op-problem hidden" data-el="problem" role="status"></p>
    <section class="op-start hidden" data-el="start" aria-label="Ways to start"></section>
    <div class="op-sides" data-el="sides"></div>
    <section class="op-card hidden" data-el="prep" aria-label="Openings that cost you points"></section>
    <details class="op-card op-settings" data-el="settings"><summary>How deep, and whose games</summary>
      <form data-el="form"></form></details>`;
  const ui = Object.fromEntries(Array.from(root.querySelectorAll("[data-el]"), (n) => [n.dataset.el, n]));
  let data = null;
  let turn = 0; // a newer visit stops the lookups of an older one
  let filling = null;
  const showAll = {};

  async function enter() {
    const mine = ++turn;
    data = await api("/api/opening-book/overview");
    if (mine !== turn) return;
    draw();
    void prep(mine);
    void askAround(mine);
  }

  function leave() { turn += 1; if (filling) filling.stop = true; }

  /** Fill in how often each reply is played, a few positions per request. */
  async function askAround(mine) {
    for (const color of COLORS) {
      while (mine === turn && !filling && data.sides[color].saved && data.sides[color].to_ask) {
        const side = await post("/api/opening-book/look-up", { color, limit: 3 }).catch(() => null);
        if (mine !== turn || !side) return;
        data.sides[color] = side;
        data.problem = side.problem;
        draw();
        if (!side.answered) return;
      }
    }
  }

  function draw() {
    const { white, black } = data.sides;
    const saved = white.moves + black.moves;
    const due = white.due + black.due;
    const fresh = white.new + black.new;
    ui.start.classList.toggle("hidden", saved > 0);
    ui.sides.classList.toggle("hidden", !saved && !filling);
    ui.settings.classList.toggle("hidden", !saved);
    if (!saved) {
      ui.lead.textContent = "Choose what you play, see how it does at your level, and practise it until you know it.";
      ui.actions.innerHTML = "";
      ui.start.innerHTML = startCards(white.games + black.games);
    } else {
      const { answered, right } = data.practice;
      ui.lead.textContent = [
        count(saved, "move"), `${white.known + black.known} well known`,
        answered ? `${percent(right / answered)} right in the last 30 days` : "not practised yet",
      ].join(" · ");
      ui.actions.innerHTML = due || fresh
        ? `<a class="op-primary" href="/openings/practice">${due ? `Practise ${count(due, "move")}` : `Learn ${count(Math.min(fresh, 8), "new move")}`}</a>`
        : '<a class="op-ghost" href="/openings/practice?mode=all">Nothing is due. Practise anyway</a>';
      ui.actions.innerHTML += '<a class="op-ghost" href="/training/lessons?kind=mine">Plans and attacks for these</a>';
    }
    ui.problem.classList.toggle("hidden", !data.problem);
    ui.problem.textContent = data.problem
      ? `${data.problem} Win rates and completion use what was looked up before, and your own games.` : "";
    ui.sides.innerHTML = COLORS.map((c) => sideCard(data.sides[c], filling && filling.color === c ? filling : null)).join("");
    drawSettings();
  }

  const startCards = (games) => [
    ["From my own games", games
      ? `Keep the moves you already play and that are sound, from ${count(games, "game")}, and answer what opponents play against them.`
      : "Import your games first; then the moves you already play become your repertoire.",
    games ? '<button type="button" class="op-primary" data-start="games">Build it for me</button>'
      : '<a class="op-ghost" href="/profile">Link an account</a>'],
    ["Bring one in", "Paste lines or a PGN, drop a file, or give a Lichess study link.",
      '<a class="op-primary" href="/openings/import">Import</a>'],
    ["Move by move", "Walk through the board and pick every move yourself.",
      `<a class="op-ghost" href="${buildLink("white")}">As White</a> <a class="op-ghost" href="${buildLink("black")}">As Black</a>`],
  ].map(([title, text, action]) => `<article class="op-card"><h2>${title}</h2><p>${text}</p><p>${action}</p></article>`).join("");

  function sideCard(side, busy) {
    const { color } = side;
    const gap = side.gaps[0];
    const name = NAME[color];
    const bar = side.complete == null ? "" : `<div class="op-meter" role="img" aria-label="${percent(side.complete)} complete">
      <i style="width:${percent(side.complete)}"></i></div>`;
    const status = busy
      ? `<p class="op-note" role="status">${escapeHtml(busy.text)} <button type="button" class="op-link" data-stop>Stop</button></p>`
      : side.saved && side.to_ask && !data.problem
        ? `<p class="op-note" role="status">Looking up what players at your level reply… ${count(side.to_ask, "position")} to go</p>` : "";
    if (!side.saved && !busy) {
      return `<article class="op-card op-side"><header><h2>${name}</h2></header>
        <p>No moves yet.</p>
        <p class="op-row"><a class="op-primary" href="${buildLink(color)}">Start building</a>
        <button type="button" class="op-ghost" data-fill="${color}">Build it for me</button>
        <a class="op-ghost" href="/openings/import">Import</a></p></article>`;
    }
    return `<article class="op-card op-side">
      <header><h2>${name}</h2><strong class="op-big">${side.complete == null ? "" : percent(side.complete)}</strong></header>
      ${bar}
      <p class="op-note">${[
    side.complete == null ? "Completion is unknown until replies are looked up"
      : side.complete >= 1 ? `Complete for positions that come up once in ${side.settings.goal} games` : "of your goal covered",
    count(side.moves, "move"), side.depth ? `lasts ${side.depth} of your moves on average` : "",
  ].filter(Boolean).join(" · ")}</p>
      ${status}
      <p class="op-row">
        ${gap ? `<a class="op-primary" href="${buildLink(color, gap.path, gap.path.length || gap.fen.startsWith("rnbqkbnr/pppppppp") ? undefined : gap.fen)}" data-gap>Biggest gap: ${escapeHtml(gapName(gap))}</a>`
    : `<a class="op-ghost" href="${buildLink(color)}">Open the board</a>`}
        ${gap && !busy ? `<button type="button" class="op-ghost" data-fill="${color}">Fill gaps for me</button>` : ""}
        ${side.due || side.new ? `<a class="op-ghost" href="/openings/practice?color=${color}">Practise ${name}</a>` : ""}
      </p>
      <ul class="op-list">${side.openings.slice(0, showAll[color] ? undefined : SHOWN).map((o) => openingRow(o, color)).join("")}</ul>
      ${side.openings.length > SHOWN && !showAll[color] ? `<button type="button" class="op-link" data-all="${color}">Show ${side.openings.length - SHOWN} more</button>` : ""}
      ${side.loose ? `<p class="op-note">${count(side.loose, "chapter")} from a set-up position, not counted above but practised with the rest.</p>` : ""}
      <p class="op-row op-foot"><a href="/openings/map?color=${color}">See it as a map</a>
        <a href="/api/opening-book/export?color=${color}" download>Download PGN</a>
        <button type="button" class="op-link is-bad" data-clear="${color}">Empty it</button></p>
    </article>`;
  }

  const gapName = (gap) => {
    if (!gap.path.length) return "your first move";
    const last = sanLine(chessAt(gap.path.length ? undefined : gap.fen), gap.path).pop();
    return `${last.label} ${last.san}, ${often(gap.chance)}`;
  };

  function openingRow(o, color) {
    const done = o.complete;
    const detail = [often(o.chance), o.moves ? count(o.moves, "move") : "no answer yet", o.due ? `${o.due} due` : ""]
      .filter(Boolean).join(" · ");
    return `<li><a href="${buildLink(color, o.gaps ? o.biggest_gap.path : o.path)}">
        <span class="op-list-name">${escapeHtml(o.name)}</span>
        <span class="op-list-pct">${done == null ? "" : percent(done)}</span>
        <span class="op-meter"><i style="width:${done == null ? 0 : percent(done)}"></i></span>
        <span class="op-note">${detail}${o.gaps ? ` · ${count(o.gaps, "gap")}` : ""}</span></a>
      ${o.moves ? `<a class="op-mini" href="/openings/practice?mode=all&color=${color}&opening=${encodeURIComponent(o.name)}"
        aria-label="Practise the ${escapeHtml(o.name)}">Practise</a>` : ""}</li>`;
  }

  function drawSettings() {
    const s = data.sides.white.settings;
    if (ui.form.contains(document.activeElement)) return;
    ui.form.innerHTML = `
      <label>Cover <select name="goal">${s.goals.map((g) => (
    `<option value="${g}"${g === s.goal ? " selected" : ""}>${GOAL_WORDS[g]}</option>`)).join("")}</select></label>
      <label>Win rates from <select name="rating">
        <option value="">${s.rating && !s.chosen_rating ? `Players near your rating (Lichess ${s.band.join("–")})` : "Players near my rating"}</option>
        ${s.ratings.map((r) => `<option value="${r}"${r === s.chosen_rating ? " selected" : ""}>Lichess ${r} and up a group</option>`).join("")}
      </select></label>
      <p class="op-note">Win rates come from rated blitz, rapid and classical games on Lichess, where ratings run a few hundred points above Chess.com's.</p>`;
  }

  /** What Insights says the openings cost, as somewhere to start. */
  async function prep(mine) {
    const found = await api("/api/opening-book/prep").catch(() => null);
    if (mine !== turn) return;
    const rows = found?.suggestions || [];
    ui.prep.classList.toggle("hidden", !rows.length);
    ui.prep.innerHTML = rows.length ? `<h2>Costing you points in your games</h2><ul class="op-list">${rows.map((s) => `
      <li><a href="${buildLink(s.color, s.line_uci || [])}"><span class="op-list-name">${escapeHtml(s.opening)} as ${s.color}</span>
      <span class="op-list-pct">−${(s.points_per_100_games || 0).toFixed(1)}</span>
      <span class="op-note">${escapeHtml(s.why || "")}</span></a></li>`).join("")}</ul>
      <p class="op-note">Points lost per 100 games, from your last report.</p>` : "";
  }

  /** Answer gap after gap until the repertoire is complete or this is enough. */
  async function fill(color, most = 12) {
    turn += 1;
    hideToast();
    const job = { color, stop: false, text: "Looking for the biggest gap…" };
    filling = job;
    const ids = [];
    let end = null;
    draw();
    while (!job.stop && ids.length < most * 2) {
      const step = await post("/api/opening-book/fill", { color }).catch((error) => ({ stopped: "error", message: error.message }));
      if (!step.added) { end = step; break; }
      ids.push(...step.edge_ids);
      job.text = `${step.added.path.length ? lineText([...step.added.path, step.added.uci]) : step.added.san}. ${step.added.why}`;
      draw();
    }
    filling = null;
    if (!job.stop || document.contains(root)) await enter();
    if (ids.length) {
      toast(`Added ${count(ids.length, "move")}.`, "Undo", async () => {
        await post("/api/opening-book/undo", { edge_ids: ids });
        await enter();
      });
    } else if (end) toast(end.message);
  }

  root.addEventListener("click", async (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    if (button.dataset.fill) void fill(button.dataset.fill);
    if (button.dataset.all) { showAll[button.dataset.all] = true; draw(); }
    if (button.dataset.stop !== undefined) filling.stop = true;
    if (button.dataset.start) { await fill("white"); await fill("black"); }
    if (button.dataset.clear) {
      const color = button.dataset.clear;
      hideToast();
      const { moves } = await post("/api/opening-book/clear", { color });
      await enter();
      toast(`Your ${color} repertoire is empty.`, "Undo", async () => {
        await post("/api/opening-book/restore", { color, moves });
        await enter();
      });
    }
  });
  ui.form.addEventListener("change", async () => {
    const { goal, rating } = ui.form.elements;
    await api("/api/opening-book/settings", {
      method: "PUT", body: { goal: Number(goal.value), rating: rating.value ? Number(rating.value) : null },
    });
    document.activeElement?.blur();
    await enter();
  });

  return { enter, leave };
}
