/* The builder: walk through the board, see what every move is worth at your
 * level, and save the ones you want to play.
 *
 * A position is drawn twice: at once with the opening statistics, and again
 * when the engine has answered. The second pass fills cells in and never moves
 * a row, so a click always lands on what was under it. */

import {
  api, arrow, buildLink, chessAt, count, escapeHtml, formatScore, hideToast, makeBoard, often, percent, post,
  resultBar, sanLine, sound, START, toast, wait,
} from "./board.js";

const ROWS = 7;
const STAY_MS = 1200;
const DOTS = [
  ["engine", "Stockfish's first choice"], ["human", "what a strong human would play"],
  ["results", "scores best at your level"],
];

export function buildView(root) {
  root.innerHTML = `
    <div class="op-two">
      <div class="op-boardcol">
        <div data-el="board"></div>
        <div class="op-nav">
          <button type="button" data-go="start" aria-label="Back to the start">⏮</button>
          <button type="button" data-go="back" aria-label="Back one move">◀</button>
          <button type="button" data-go="forward" aria-label="Forward one move">▶</button>
          <button type="button" data-go="flip" aria-label="Turn the board">⇅</button>
          <span class="op-toggle" role="group" aria-label="Repertoire">
            <button type="button" data-color="white">White</button><button type="button" data-color="black">Black</button></span>
        </div>
      </div>
      <div class="op-panel">
        <header>
          <p class="op-line" data-el="line"></p>
          <h1 data-el="name">Start position</h1>
          <p class="op-note" data-el="where"></p>
        </header>
        <div class="op-savebar hidden" data-el="save"></div>
        <h2 class="op-ask" data-el="ask"></h2>
        <div class="op-moves" data-el="moves" aria-live="off"></div>
        <p class="op-row"><button type="button" class="op-link hidden" data-more></button>
          <button type="button" class="op-link" data-next>Next gap →</button>
          <button type="button" class="op-link" data-fill>Fill gaps from here</button>
          <button type="button" class="op-link" data-models>Master games</button></p>
        <div data-el="extra"></div>
        <p class="op-note" data-el="legend"></p>
      </div>
    </div>`;
  const ui = Object.fromEntries(Array.from(root.querySelectorAll("[data-el]"), (n) => [n.dataset.el, n]));
  const s = { color: "white", base: START, line: [], ahead: [], data: null, more: false, flipped: false };
  let asked = 0;
  let active = false;
  const board = makeBoard(ui.board, (uci) => void go([...s.line, uci]));

  // ── Where we are ─────────────────────────────────────────────────────────

  const steps = () => sanLine(chessAt(s.base), s.line);
  const fenNow = () => { const all = steps(); return all.length ? all[all.length - 1].fen : s.base; };

  async function enter(query) {
    active = true;
    s.color = query.get("color") === "black" ? "black" : "white";
    const from = query.get("from");
    s.base = from && chessAt(START).load(from) ? from : START;
    const line = (query.get("line") || "").split(",").filter(Boolean);
    s.line = sanLine(chessAt(s.base), line).map((m) => m.uci);
    s.ahead = [];
    s.flipped = false;
    await show();
  }

  /** Move to a line. What lies ahead is kept when stepping back through it. */
  function go(line) {
    const longer = line.length > s.line.length;
    if (longer) sound(true);
    const known = [...s.line, ...s.ahead];
    s.ahead = line.every((uci, i) => known[i] === uci) ? known.slice(line.length) : [];
    s.line = line;
    return show();
  }

  async function show() {
    const turn = ++asked;
    const fen = fenNow();
    s.more = false;
    history.replaceState(history.state, "", buildLink(s.color, s.line, s.base));
    ui.extra.innerHTML = "";
    drawBoard();
    drawLine();
    ui.moves.classList.add("is-stale");
    const query = new URLSearchParams({ fen, color: s.color, path: s.base === START ? s.line.join(" ") : "-" });
    try {
      for (const engine of ["off", "quick", "full"]) {
        // The long search only starts for a position the player stays on.
        if (engine === "full") await wait(STAY_MS);
        if (turn !== asked) return;
        const found = await api(`/api/opening-book/candidates?${query}&engine=${engine}`);
        if (turn !== asked) return;
        s.data = { ...(engine === "off" ? found : merge(s.data, found)), at: fen, waiting: engine === "off" };
        draw();
        if (engine === "quick") await evaluateRest(turn, fen);
      }
    } catch (error) {
      if (turn === asked) { ui.moves.classList.remove("is-stale"); filled = null; ui.moves.innerHTML = `<p>${escapeHtml(error.message)}</p>`; }
    }
  }

  /** The newer answer in the order already on screen, new moves at the end. */
  function merge(old, full) {
    if (!old.candidates.some((c) => c.peer_games || c.master_games)) return full;
    const by = new Map(full.candidates.map((c) => [c.uci, c]));
    const kept = old.candidates.map((c) => ({
      ...(by.get(c.uci) || c), eval_cp: by.get(c.uci)?.eval_cp ?? c.eval_cp,
    }));
    const shown = new Set(kept.map((c) => c.uci));
    return { ...full, candidates: [...kept, ...full.candidates.filter((c) => !shown.has(c.uci))] };
  }

  async function evaluateRest(turn, fen) {
    if (s.data.sources.engine !== "engine") return;
    const blank = rows().filter((c) => c.eval_cp == null).map((c) => c.uci).slice(0, 8);
    if (!blank.length) return;
    const { evals } = await api(`/api/opening-book/evals?${new URLSearchParams({ fen, moves: blank.join(" ") })}`)
      .catch(() => ({ evals: {} }));
    if (turn !== asked) return;
    for (const c of s.data.candidates) if (evals[c.uci] != null) c.eval_cp = evals[c.uci];
    draw();
  }

  // ── Drawing ──────────────────────────────────────────────────────────────

  function drawBoard() {
    const shapes = (s.data?.at === fenNow() ? s.data.saved : []).map((m) => arrow(m.uci, "green"));
    board.draw({
      fen: fenNow(), orientation: s.flipped === (s.color === "white") ? "black" : "white",
      last: s.line[s.line.length - 1], shapes,
    });
    for (const button of root.querySelectorAll("[data-color]")) {
      button.setAttribute("aria-pressed", String(button.dataset.color === s.color));
    }
    root.querySelector('[data-go="back"]').disabled = root.querySelector('[data-go="start"]').disabled = !s.line.length;
    root.querySelector('[data-go="forward"]').disabled = !s.ahead.length && !(s.data?.saved || []).length;
  }

  function drawLine() {
    const all = steps();
    ui.line.innerHTML = all.length ? all.map((m, i) => (
      `${m.side === "w" || !i ? `<span>${m.label}</span>` : ""}<button type="button" data-step="${i + 1}"${
        i === all.length - 1 ? ' aria-current="true"' : ""}>${escapeHtml(m.san)}</button>`)).join(" ")
      : `<span>${s.base === START ? "Start position" : "Set-up position"}</span>`;
  }

  const mine = () => s.data.user_to_move;
  /** Saved moves first, then the rest in their own order: by rank on your move, by how common on theirs. */
  function rows() {
    const list = mine() ? s.data.candidates
      : [...s.data.candidates].sort((a, b) => b.peer_share - a.peer_share || b.master_share - a.master_share);
    const listed = new Set(list.map((c) => c.uci));
    const extra = s.data.saved.filter((m) => !listed.has(m.uci)).map((m) => ({
      uci: m.uci, san: m.san, signals: {}, peer_games: 0, master_games: 0, eval_cp: null, own: null,
    }));
    const saved = new Set(s.data.saved.map((m) => m.uci));
    const all = [...extra, ...list];
    const top = [...all.filter((c) => saved.has(c.uci)), ...all.filter((c) => !saved.has(c.uci))];
    return s.more ? top : top.slice(0, Math.max(ROWS, saved.size));
  }

  function draw() {
    const { data } = s;
    drawBoard();
    ui.moves.classList.remove("is-stale");
    ui.name.textContent = data.opening_name || (s.line.length ? lastName() : s.base === START ? "Start position" : "Set-up position");
    const rare = data.chance != null && data.chance < 1 / data.settings.goal;
    ui.where.textContent = data.chance == null || !s.line.length ? ""
      : `Comes up ${often(data.chance)} as ${s.color === "white" ? "White" : "Black"}. ${
        rare ? `Rarer than your goal of once in ${data.settings.goal}, so you can stop here.` : ""}`;
    ui.where.classList.toggle("is-done", rare);
    ui.ask.textContent = mine() ? "What do you play?" : "What can they reply?";
    const shown = rows();
    fill(shown.length
      ? `<div class="op-move op-move-head" aria-hidden="true"><span>Move</span><span>Engine</span><span>At your level</span><span>Masters</span><span>You</span><span></span></div>${
        shown.map(row).join("")}`
      : "<p>No statistics here. Any move on the board still works.</p>");
    const left = data.candidates.length - shown.length;
    const more = root.querySelector("[data-more]");
    more.classList.toggle("hidden", !(left > 0 || s.more));
    more.textContent = s.more ? "Show fewer" : `Show ${left} more`;
    ui.legend.innerHTML = legend(data);
    drawSave();
  }

  /** While the position stays, rows stay: only cells that changed are written and new
   *  rows go at the end. The engine's answer must not take away the button under a
   *  click, the focus, or a note that is being typed. */
  let filled = null;
  function fill(html) {
    const next = document.createElement("div");
    next.innerHTML = html;
    const moves = (host) => [...host.querySelectorAll(".op-move[data-uci]")];
    const old = moves(ui.moves);
    const same = filled === s.data.at && old.length && old.length <= moves(next).length
      && old.every((line, i) => line.dataset.uci === moves(next)[i].dataset.uci);
    filled = s.data.at;
    if (!same) {
      ui.moves.replaceChildren(...next.childNodes);
      return;
    }
    const cells = (line) => [...line.querySelectorAll(".op-move-play > span, .op-move-side")];
    moves(next).forEach((fresh, i) => {
      if (!old[i]) { ui.moves.append(fresh); return; }
      old[i].className = fresh.className;
      const now = cells(old[i]);
      cells(fresh).forEach((cell, j) => { if (now[j].innerHTML !== cell.innerHTML) now[j].innerHTML = cell.innerHTML; });
      old[i].querySelector(":scope > .op-move-note")?.remove();
      const note = fresh.querySelector(":scope > .op-move-note");
      if (note) old[i].append(note);
    });
  }

  /** "Sicilian Defense: Najdorf" inside the Sicilian is just "Najdorf". */
  const shorter = (name) => {
    const [family, ...rest] = name.split(": ");
    return rest.length && (s.data.opening_name || "").startsWith(family) ? rest.join(": ") : name;
  };

  /** The last named position on the way here. */
  let names = new Map();
  function lastName() {
    for (let i = s.line.length; i > 0; i -= 1) {
      const name = names.get(s.line.slice(0, i).join());
      if (name) return name;
    }
    return "Unnamed line";
  }

  function row(c) {
    if (c.opening_name) names.set([...s.line, c.uci].join(), c.opening_name);
    const saved = s.data.saved.find((m) => m.uci === c.uci);
    const white = s.data.turn === "white";
    const [w, b] = white ? [c.peer_wins, c.peer_losses] : [c.peer_losses, c.peer_wins];
    const forYou = c.peer_games ? (mine() ? c.peer_wins : c.peer_losses) + c.peer_draws / 2 : 0;
    const dots = DOTS.map(([key, words]) => {
      const value = c.signals[key];
      const state = value === true ? "is-on" : value === false ? "is-off" : "is-unknown";
      return `<i class="op-dot op-dot--${key} ${state}" title="${words}: ${value === true ? "yes" : value === false ? "no" : "not known"}"></i>`;
    }).join("");
    const chance = s.data.chance != null && c.peer_games ? s.data.chance * c.peer_share : null;
    const needed = !mine() && !saved && chance != null && chance >= 1 / s.data.settings.goal;
    const note = c.opening_name && c.opening_name !== s.data.opening_name ? shorter(c.opening_name) : "";
    return `<div class="op-move${saved ? " is-saved" : ""}${needed ? " is-needed" : ""}" data-uci="${c.uci}">
      <button type="button" class="op-move-play" data-play="${c.uci}">
        <span class="op-san"><b>${escapeHtml(c.san)}${saved ? '<i class="op-check-mark" title="In your repertoire">✓</i>' : ""}</b>${mine() ? `<span class="op-dots">${dots}</span>` : ""}</span>
        <span class="op-eval">${c.eval_cp == null ? (s.data.waiting ? "…" : "–") : formatScore(white ? c.eval_cp : -c.eval_cp)}</span>
        <span class="op-level">${c.peer_games ? `${resultBar(w, c.peer_draws, b)}<small>${percent(c.peer_share)} · you score ${percent(forYou / c.peer_games)}</small>` : "<small>no games</small>"}</span>
        <span class="op-masters">${c.master_games ? percent(c.master_share) : "–"}</span>
        <span class="op-own">${c.own ? `${percent(c.own.score)}<small>${count(c.own.games, "game")}</small>` : "–"}</span>
      </button>
      <span class="op-move-side">${saved ? `<button type="button" class="op-icon" data-note="${c.uci}" aria-label="Note on ${escapeHtml(c.san)}" title="Note">✎</button>
          <button type="button" class="op-icon" data-remove="${c.uci}" aria-label="Remove ${escapeHtml(c.san)}" title="Remove">✕</button>`
    : needed ? `<span class="op-tag is-gap" title="No answer saved. Comes up ${often(chance)}">No answer</span>`
      : mine() ? `<button type="button" class="op-mini" data-add="${c.uci}">Add</button>` : ""}</span>
      ${saved?.note ? `<p class="op-move-note">${escapeHtml(saved.note)}</p>` : note ? `<p class="op-move-note is-name">${escapeHtml(note)}</p>` : ""}
    </div>`;
  }

  function legend(data) {
    const parts = [];
    if (mine()) {
      parts.push(DOTS.map(([key, words]) => `<i class="op-dot op-dot--${key} is-on"></i> ${words}`).join(" "));
      const unknown = [["engine", data.sources.engine === "engine" || data.waiting], ["human", data.sources.maia === "maia" || data.waiting]]
        .filter(([, known]) => !known).map(([name]) => name);
      if (unknown.length) parts.push(`A dashed dot means nobody was asked: no ${unknown.join(" and no ")} here.`);
    }
    if (data.problem) parts.push(escapeHtml(data.problem));
    else parts.push(`Your level: Lichess ${data.settings.band.join("–")}. Evaluations are for White.`);
    return parts.join("<br>");
  }

  // ── Saving ───────────────────────────────────────────────────────────────

  /** Moves of this line that are not in the repertoire yet. */
  let unsaved = 0;
  async function drawSave() {
    const line = s.line.join();
    if (!s.line.length) { ui.save.classList.add("hidden"); unsaved = 0; return; }
    const known = await savedKeys();
    if (line !== s.line.join()) return;
    let fen = s.base;
    unsaved = 0;
    for (const step of steps()) {
      if (!known.has(`${key(fen)} ${step.uci}`)) unsaved += 1;
      fen = step.fen;
    }
    ui.save.classList.toggle("hidden", !unsaved);
    if (!unsaved) return;
    const endsOnMine = !mine();
    const bar = `<button type="button" class="op-primary" data-save>Save ${count(unsaved, "move")}</button>
      <span>${endsOnMine ? "Then you will practise them." : "Now pick your answer, or save as it is."}</span>`;
    if (ui.save.innerHTML !== bar) ui.save.innerHTML = bar;
  }

  // chess.js writes an en-passant square after every double push, and the server only
  // when it can be used. Pieces, side and castling are enough to tell lines apart here.
  const key = (fen) => fen.split(" ").slice(0, 3).join(" ");
  let tree = null; // { color, keys }
  async function savedKeys() {
    if (!tree || tree.color !== s.color) {
      const { edges } = await api(`/api/opening-book/tree?color=${s.color}`);
      tree = { color: s.color, keys: new Set(edges.map((e) => `${key(e.fen)} ${e.uci}`)) };
    }
    return tree.keys;
  }

  /** Not waited for: the engine's part takes seconds, and "Undo" must be there at once. */
  function changed() {
    tree = null;
    void show();
  }

  async function save(line = s.line) {
    hideToast();
    const { added, yours, edge_ids: ids } = await post("/api/opening-book/line", { color: s.color, base: s.base, moves: line });
    if (line !== s.line) s.line = line;
    changed();
    if (added) {
      toast(`Saved ${count(added, "move")}${yours ? `, ${yours} to practise` : ""}.`, "Undo", async () => {
        await post("/api/opening-book/undo", { edge_ids: ids });
        changed();
      });
    }
  }

  async function remove(uci) {
    hideToast();
    const { color } = s;
    const { moves } = await post("/api/opening-book/edges/delete", { color, fen: fenNow(), uci });
    changed();
    toast(moves.length > 1 ? `Removed that move and ${count(moves.length - 1, "move")} after it.` : "Removed.", "Undo", async () => {
      await post("/api/opening-book/restore", { color, moves });
      changed();
    });
  }

  function editNote(uci) {
    const place = root.querySelector(`.op-move[data-uci="${uci}"]`);
    if (place.querySelector("form")) return;
    const form = document.createElement("form");
    form.className = "op-noteform";
    form.innerHTML = `<label>Why this move? <textarea rows="2" maxlength="2000"></textarea></label>
      <button type="submit" class="op-mini">Save note</button>`;
    const area = form.querySelector("textarea");
    area.value = s.data.saved.find((m) => m.uci === uci).note || "";
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      await post("/api/opening-book/note", { color: s.color, fen: fenNow(), uci, note: area.value });
      form.remove();
      await show();
    });
    place.append(form);
    area.focus();
  }

  async function nextGap() {
    let side = (await api("/api/opening-book/overview")).sides[s.color];
    if (side.to_ask) side = await post("/api/opening-book/look-up", { color: s.color, limit: 3 });
    const gap = side.gaps.find((g) => g.path.join() !== s.line.join()) || side.gaps[0];
    if (!gap) {
      toast(side.to_ask ? "Nobody knows which replies come next: Lichess has not answered."
        : `No gap is left at once in ${side.settings.goal} games. Set a deeper goal to go on.`);
      return;
    }
    s.base = START;
    s.ahead = [];
    s.line = gap.path;
    await show();
    toast(gap.path.length ? `Comes up ${often(gap.chance)}${gap.faced ? `, and ${count(gap.faced, "time")} in your games` : ""}.` : "Start with your first move.");
  }

  async function fillHere() {
    hideToast();
    const button = root.querySelector("[data-fill]");
    button.disabled = true;
    const ids = [];
    let last = null;
    for (let i = 0; i < 5; i += 1) {
      last = await post("/api/opening-book/fill", { color: s.color, fen: fenNow() }).catch((e) => ({ message: e.message }));
      if (!last.added) break;
      ids.push(...last.edge_ids);
      button.textContent = `Added ${last.added.san}…`;
    }
    button.disabled = false;
    button.textContent = "Fill gaps from here";
    changed();
    if (ids.length) {
      toast(`Added ${count(ids.length, "move")} below this position.`, "Undo", async () => {
        await post("/api/opening-book/undo", { edge_ids: ids });
        changed();
      });
    } else toast(last.stopped === "complete" && !s.data.saved.length && s.line.length ? "Save this line first, then its gaps can be filled." : last.message);
  }

  async function models() {
    ui.extra.innerHTML = "<p class=\"op-note\">Looking for master games…</p>";
    const { games, problem } = await api(`/api/opening-book/models?fen=${encodeURIComponent(fenNow())}`);
    ui.extra.innerHTML = !games ? `<p class="op-note">${escapeHtml(problem || "Lichess did not answer.")}</p>`
      : !games.length ? '<p class="op-note">No master game reached this position.</p>'
        : `<ul class="op-list">${games.map((g) => `<li><button type="button" data-model="${escapeHtml(g.id)}">
          <span class="op-list-name">${escapeHtml(g.white)} – ${escapeHtml(g.black)}</span>
          <span class="op-list-pct">${g.winner === "white" ? "1–0" : g.winner === "black" ? "0–1" : "½–½"}</span>
          <span class="op-note">${escapeHtml(g.year || "")} · ${escapeHtml(g.white_rating || "?")} – ${escapeHtml(g.black_rating || "?")}</span></button></li>`).join("")}</ul>`;
  }

  // ── Input ────────────────────────────────────────────────────────────────

  function step(where) {
    if (where === "start") return go([]);
    if (where === "back" && s.line.length) return go(s.line.slice(0, -1));
    if (where === "forward") {
      const next = s.ahead[0] || s.data?.saved[0]?.uci;
      if (next) return go([...s.line, next]);
    }
    if (where === "flip") { s.flipped = !s.flipped; drawBoard(); }
    return null;
  }

  root.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (!button) return;
    const d = button.dataset;
    if (d.play) void go([...s.line, d.play]);
    if (d.add) void save([...s.line, d.add]);
    if (d.remove) void remove(d.remove);
    if (d.note) editNote(d.note);
    if (d.step) void go(s.line.slice(0, Number(d.step)));
    if (d.go) void step(d.go);
    if (d.save !== undefined) void save();
    if (d.next !== undefined) void nextGap();
    if (d.fill !== undefined) void fillHere();
    if (d.models !== undefined) void models();
    if (d.model) {
      void api(`/api/opening-book/models/${d.model}`)
        .then(({ pgn }) => window.ChessMax.reviewPgn(pgn, s.color)).catch((e) => toast(e.message));
    }
    if (d.more !== undefined) { s.more = !s.more; draw(); }
    if (d.color && d.color !== s.color) { s.color = d.color; s.flipped = false; tree = null; void show(); }
  });
  document.addEventListener("keydown", (event) => {
    if (!active || event.target.closest("input, textarea, select") || event.ctrlKey || event.metaKey || event.altKey) return;
    const where = { ArrowLeft: "back", ArrowRight: "forward", ArrowUp: "start", f: "flip" }[event.key];
    if (where) { event.preventDefault(); void step(where); }
    if (event.key === "n") void nextGap();
    if (event.key === "s" && unsaved) void save();
  });

  return { enter, leave: () => { active = false; asked += 1; } };
}
