/* Where your real games left the repertoire, and who left it. */

import { api, buildLink, chessAt, count, escapeHtml, lineText, percent } from "./board.js";

const WHO = {
  all: "All", you: "You left it", they: "No answer saved", end: "Line ended",
};

export function gamesView(root) {
  root.innerHTML = `
    <header class="op-head"><div><h1>Your games against your repertoire</h1><p data-el="lead">Loading…</p></div>
      <span class="op-toggle" role="group" aria-label="Your side"><button type="button" data-color="white">White</button><button type="button" data-color="black">Black</button></span></header>
    <section class="op-card hidden" data-el="habits"></section>
    <div class="op-tiles" data-el="tiles"></div>
    <div class="op-row" data-el="filters" role="group" aria-label="Show"></div>
    <div class="op-exits" data-el="list"></div>`;
  const ui = Object.fromEntries(Array.from(root.querySelectorAll("[data-el]"), (n) => [n.dataset.el, n]));
  const s = { color: "white", who: "all", latest: false, data: null };
  let turn = 0;

  async function enter(query) {
    if (query?.get("color")) s.color = query.get("color") === "black" ? "black" : "white";
    const mine = ++turn;
    const data = await api(`/api/opening-book/games?color=${s.color}`);
    if (mine !== turn) return;
    s.data = data;
    draw();
    const { cards } = await api("/api/repertoire/drill").catch(() => ({ cards: [] }));
    if (mine === turn) habits(cards.filter((c) => c.verdict === "fix" && c.color === s.color));
  }

  /** Moves played again and again that the reviews found to lose points. */
  function habits(cards) {
    ui.habits.classList.toggle("hidden", !cards.length);
    ui.habits.innerHTML = cards.length ? `<h2>Habits that cost you</h2><ul class="op-list">${cards.slice(0, 5).map((c) => {
      const chess = chessAt();
      const path = c.line_san.map((san) => chess.move(san)).filter(Boolean).map((m) => m.from + m.to + (m.promotion || ""));
      return `<li><a href="${buildLink(c.color, path)}"><span class="op-list-name">${escapeHtml(c.expected_san)} instead of ${escapeHtml(c.played_san)}</span>
        <span class="op-list-pct">${count(c.games, "game")}</span>
        <span class="op-note">${escapeHtml(path.length ? `After ${lineText(path)}. ` : "")}${escapeHtml(c.reason || "")}</span></a></li>`;
    }).join("")}</ul>` : "";
  }

  function draw() {
    const { data } = s;
    for (const b of root.querySelectorAll("[data-color]")) b.setAttribute("aria-pressed", String(b.dataset.color === s.color));
    const { you, they, end, whole } = data.counts;
    const usable = data.games && data.has_book;
    ui.tiles.innerHTML = ui.filters.innerHTML = ui.list.innerHTML = "";
    if (!usable) {
      ui.lead.innerHTML = !data.games
        ? `No reviewed games as ${s.color} yet. <a href="/profile">Import your games</a> and they are checked here.`
        : `Your ${s.color} repertoire is empty. <a href="${buildLink(s.color)}">Add a first move</a>, and your ${count(data.games, "game")} can be checked against it.`;
      return;
    }
    ui.lead.textContent = `Your last ${count(data.games, "game")} as ${s.color}.${
      data.practised ? ` ${count(data.practised, "saved move")} came up in new games and counted as practice.` : ""}`;
    const tile = (big, small) => `<div class="op-tile"><b>${big}</b><span>${small}</span></div>`;
    ui.tiles.innerHTML = tile(data.lasted ?? "–", "of your moves followed the repertoire, on average")
      + tile(you, "games where you left it first")
      + tile(they, "games with a reply you have no answer to")
      + tile(end + whole, "games that followed it to the end");
    ui.filters.innerHTML = Object.entries(WHO).map(([key, words]) => (
      `<button type="button" class="op-chip" data-who="${key}" aria-pressed="${key === s.who}">${words}</button>`)).join("")
      + `<button type="button" class="op-chip" data-latest aria-pressed="${s.latest}">Latest game only</button>`;
    const newest = data.exits.flatMap((e) => e.games).map((g) => g.played_at || "").sort().pop();
    const shown = data.exits.filter((e) => (s.who === "all" || e.who === s.who)
      && (!s.latest || e.games.some((g) => (g.played_at || "") === newest)));
    ui.list.innerHTML = shown.map(card).join("") || "<p>Nothing of that kind.</p>";
  }

  function card(e) {
    const yours = e.saved.map((m) => m.san).join(" or ");
    const line = lineText([...e.path, e.played]);
    const title = e.who === "you" ? `You played ${e.played_san}, not ${yours}`
      : e.who === "they" ? `${e.played_san} has no answer yet` : "Your line ends here";
    const act = e.who === "you"
      ? `<a class="op-primary" href="/openings/practice?${new URLSearchParams({ mode: "all", color: s.color, fen: e.fen })}">Practise it</a>
         <a class="op-ghost" href="${buildLink(s.color, e.path)}">Change the move</a>`
      : `<a class="op-primary" href="${buildLink(s.color, e.who === "they" ? [...e.path, e.played] : e.path)}">${e.who === "they" ? "Add an answer" : "Go on from here"}</a>`;
    return `<article class="op-card op-exit is-${e.who}">
      <p class="op-note">${escapeHtml(e.opening)} · ${count(e.n, "game")}, you scored ${percent(e.score)}</p>
      <h2>${escapeHtml(title)}</h2>
      <p class="op-line">${escapeHtml(line)}</p>
      <p class="op-row">${act}
        ${e.games.slice(0, 3).map((g) => `<button type="button" class="op-link" data-game="${escapeHtml(g.game_id)}" data-ply="${g.ply}">Game against ${escapeHtml(g.opponent || "an opponent")}</button>`).join("")}</p>
    </article>`;
  }

  root.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    const { color, who, latest, game, ply } = button.dataset;
    if (color) { s.color = color; void enter(); }
    if (who) { s.who = who; draw(); }
    if (latest !== undefined) { s.latest = !s.latest; draw(); }
    if (game) void window.ChessMax.openReview(game, Number(ply));
  });

  return { enter, leave: () => { turn += 1; } };
}
