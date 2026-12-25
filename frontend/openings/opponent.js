/* What somebody else usually plays, and where they do worse than their rating. */

import { buildLink, count, escapeHtml, lineText, other, percent, post } from "./board.js";

export function opponentView(root) {
  root.innerHTML = `
    <header class="op-head"><div><h1>Prepare for an opponent</h1>
      <p>Read someone's recent games, see what they play, and get your answer ready.</p></div></header>
    <form class="op-card op-row" data-el="form">
      <label>Site <select name="source"><option value="chesscom">Chess.com</option><option value="lichess">Lichess</option></select></label>
      <label>Opponent's name <input name="name" required maxlength="60" autocomplete="off" autocapitalize="off" spellcheck="false"></label>
      <button type="submit" class="op-primary">Look them up</button>
    </form>
    <p data-el="status" role="status"></p>
    <div class="op-sides" data-el="found"></div>`;
  const ui = Object.fromEntries(Array.from(root.querySelectorAll("[data-el]"), (n) => [n.dataset.el, n]));

  ui.form.addEventListener("submit", async (event) => {
    event.preventDefault();
    const { source, name } = ui.form.elements;
    const button = ui.form.querySelector("button");
    button.disabled = true;
    ui.found.innerHTML = "";
    ui.status.textContent = `Reading ${name.value.trim()}'s games…`;
    try {
      const found = await post("/api/opening-book/opponent", { source: source.value, name: name.value.trim() });
      ui.status.textContent = found.games ? `${count(found.games, "game")} from the last ${found.days} days.`
        : `No finished games in the last ${found.days} days.`;
      if (found.games) ui.found.innerHTML = side(found, "white") + side(found, "black");
    } catch (error) {
      ui.status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  });

  function side(found, color) {
    const { games, score_pct: score, targets, lines } = found.sides[color];
    if (!games) return `<section class="op-card"><h2>When they are ${color}</h2><p>No games.</p></section>`;
    const [target] = targets;
    const hint = target
      ? `Aim for the ${target.opening}: they score ${percent(target.score_pct)} in it, where their rating predicts ${percent(target.expected_pct)}.${
        target.clear ? "" : ` Only ${target.n} games, so it may be chance.`}`
      : lines.some((l) => l.n >= found.min_games) ? "No line stands out as weak for them." : "Too few games in any one line to say which is weak.";
    return `<section class="op-card op-side"><h2>When they are ${color}</h2>
      <p>${count(games, "game")}, scoring ${percent(score)}. ${escapeHtml(hint)}</p>
      <ul class="op-list">${lines.map((l) => `<li><${l.moves.length ? `a href="${buildLink(other(color), l.moves)}"` : "span"}>
        <span class="op-list-name">${escapeHtml(l.opening)}</span><span class="op-list-pct">${percent(l.share)}</span>
        <span class="op-note">${escapeHtml(l.moves.length ? lineText(l.moves) : "Different first moves")} · ${count(l.n, "game")}, scoring ${percent(l.score_pct)}</span>
      </${l.moves.length ? "a" : "span"}></li>`).join("")}</ul></section>`;
  }

  return { enter: () => {} };
}
