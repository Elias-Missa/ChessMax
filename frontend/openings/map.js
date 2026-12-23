/* The repertoire as a picture. Circles are positions, sized by how often you
 * reached them and coloured by how you do there. A position you never reached
 * is an empty ring: that is not the same as doing as usual, which is grey. */

import { api, buildLink, count, escapeHtml, percent } from "./board.js";

const X_GAP = 92;
const Y_GAP = 40;
const PAD = 34;
const R = [5, 14];

export function mapView(root) {
  root.innerHTML = `
    <header class="op-head"><div><h1>Your repertoire as a map</h1><p data-el="lead">Loading…</p></div>
      <span class="op-toggle" role="group" aria-label="Repertoire"><button type="button" data-color="white">White</button><button type="button" data-color="black">Black</button></span></header>
    <p class="op-row op-note"><span class="op-key is-bad"></span>worse than usual <span class="op-key"></span>as usual
      <span class="op-key is-good"></span>better <span class="op-key is-none"></span>not reached yet
      <button type="button" class="op-link" data-fit>Fit to width</button></p>
    <div class="op-map" data-el="canvas" tabindex="0" aria-label="Map, scrolls both ways"></div>
    <p class="op-tip" data-el="tip" role="status">Point at a circle to see how you do there. Press it to open the board.</p>`;
  const ui = Object.fromEntries(Array.from(root.querySelectorAll("[data-el]"), (n) => [n.dataset.el, n]));
  const s = { color: "white", data: null, zoom: 1, width: 0 };
  let turn = 0;

  async function enter(query) {
    if (query?.get("color")) s.color = query.get("color") === "black" ? "black" : "white";
    const mine = ++turn;
    for (const b of root.querySelectorAll("[data-color]")) b.setAttribute("aria-pressed", String(b.dataset.color === s.color));
    const data = await api(`/api/opening-book/graph?color=${s.color}`);
    if (mine !== turn) return;
    s.data = data;
    draw();
  }

  /** Each leaf gets a row of its own, each parent the middle of its children. */
  function layout() {
    const by = new Map(s.data.nodes.map((n) => [n.key, { ...n, kids: [] }]));
    for (const n of by.values()) by.get(n.parent)?.kids.push(n);
    let rows = 0;
    const place = (n, depth) => {
      n.depth = depth;
      n.kids.sort((a, b) => (a.role === b.role ? String(a.san).localeCompare(b.san) : a.role === "mine" ? -1 : 1));
      if (!n.kids.length) { n.y = rows; rows += 1; return n.y; }
      const ys = n.kids.map((kid) => place(kid, depth + 1));
      n.y = (ys[0] + ys[ys.length - 1]) / 2;
      return n.y;
    };
    for (const key of s.data.roots) if (by.has(key)) { place(by.get(key), 0); rows += 0.5; }
    return { by, nodes: [...by.values()].filter((n) => n.depth != null), rows: Math.max(1, rows) };
  }

  function colorOf(entry) {
    if (!entry || entry.health == null) return null;
    if (!entry.notable) return "#6b7683";
    const h = Math.max(0, Math.min(1, entry.health));
    return `hsl(${Math.round(h * 130)} 72% ${38 + h * 14}%)`;
  }

  function draw() {
    const { by, nodes, rows } = layout();
    const stats = s.data.stats?.nodes || {};
    const games = s.data.stats?.baseline?.games;
    ui.lead.textContent = !s.data.moves ? `Your ${s.color} repertoire is empty.`
      : `${count(s.data.moves, "move")}, ${s.data.decisions} yours. ${games ? `Coloured by ${count(games, "game")}.` : "No reviewed games yet, so nothing is coloured."}`;
    if (!s.data.moves) { ui.canvas.innerHTML = `<p class="op-row"><a class="op-primary" href="${buildLink(s.color)}">Add a first move</a></p>`; return; }
    const most = Math.max(1, ...nodes.map((n) => stats[n.key]?.games || 0));
    const r = (n) => R[0] + (R[1] - R[0]) * Math.sqrt((stats[n.key]?.games || 0) / most);
    const x = (n) => PAD + n.depth * X_GAP;
    const y = (n) => PAD + n.y * Y_GAP;
    s.width = PAD * 2 + Math.max(...nodes.map((n) => n.depth)) * X_GAP;
    const height = PAD * 2 + (rows - 1) * Y_GAP;
    const edges = nodes.filter((n) => by.has(n.parent)).map((n) => {
      const p = by.get(n.parent);
      const middle = (x(p) + x(n)) / 2;
      return `<path class="${n.role === "mine" ? "is-mine" : ""}" d="M${x(p)},${y(p)} C${middle},${y(p)} ${middle},${y(n)} ${x(n)},${y(n)}"/>`;
    }).join("");
    const dots = nodes.map((n) => {
      const color = colorOf(stats[n.key]);
      return `<g data-key="${escapeHtml(n.key)}" tabindex="0" role="link" aria-label="${escapeHtml(tip(n.key))}" class="${color ? "" : "is-empty"}">
        <circle class="op-hit" cx="${x(n)}" cy="${y(n)}" r="${r(n) + 9}"/>
        <circle cx="${x(n)}" cy="${y(n)}" r="${r(n).toFixed(1)}"${color ? ` fill="${color}"` : ""}/>
        <text x="${x(n)}" y="${(y(n) - r(n) - 6).toFixed(1)}">${escapeHtml(n.san || "start")}</text></g>`;
    }).join("");
    ui.canvas.innerHTML = `<svg viewBox="0 0 ${s.width} ${height}" width="${s.width * s.zoom}" height="${height * s.zoom}">${edges}${dots}</svg>`;
  }

  function tip(key) {
    const entry = s.data.stats?.nodes?.[key];
    const name = s.data.nodes.find((n) => n.key === key)?.san || "Start position";
    if (!entry?.games) return `${name}: you have not reached this yet.`;
    return [`${name}: ${count(entry.games, "game")}`,
      entry.score_pct == null ? "" : `${percent(entry.score_pct)} scored${entry.par_pct == null ? "" : `, ${percent(entry.par_pct)} expected`}`,
      entry.accuracy == null ? "" : `accuracy ${entry.accuracy.toFixed(0)}`].filter(Boolean).join(", ");
  }

  function open(key) {
    const by = new Map(s.data.nodes.map((n) => [n.key, n]));
    const path = [];
    let n = by.get(key);
    for (let left = by.size; n?.parent && by.has(n.parent) && left; left -= 1) { path.unshift(n.uci); n = by.get(n.parent); }
    void window.__shellNavigate(buildLink(s.color, path, n.fen.startsWith("rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w") ? undefined : n.fen));
  }

  const keyOf = (event) => event.target.closest?.("g[data-key]")?.dataset.key;
  for (const kind of ["mouseover", "focusin"]) {
    ui.canvas.addEventListener(kind, (event) => { const key = keyOf(event); if (key) ui.tip.textContent = tip(key); });
  }
  ui.canvas.addEventListener("click", (event) => { const key = keyOf(event); if (key) open(key); });
  ui.canvas.addEventListener("keydown", (event) => { if (event.key === "Enter" && keyOf(event)) open(keyOf(event)); });
  root.addEventListener("click", (event) => {
    const { color, fit } = event.target.closest("button")?.dataset || {};
    if (color) { s.color = color; void enter(); }
    if (fit !== undefined && s.width) {
      s.zoom = s.zoom === 1 ? Math.max(0.35, Math.min(1, (ui.canvas.clientWidth - 24) / s.width)) : 1;
      draw();
    }
  });

  return { enter, leave: () => { turn += 1; } };
}
