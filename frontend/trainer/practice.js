/* The shared practice queue. "Practice" shows everything that is due; "Your
 * Mistakes" is the same queue limited to positions from the player's games. */

import {
  api, arrow, chessAt, colorName, delay, el, escapeHtml, isShowing, lastOf, play, playLine,
  refresh, registerView, REPLY_DELAY_MS, sound, uciOf,
} from "./core.js";

const KINDS = {
  puzzle: "Missed puzzle", mistake: "From your game", repertoire: "Your repertoire", review: "Saved in review",
};

/** "in 3 days", "in 10 minutes" */
export function untilText(iso) {
  const minutes = Math.round((new Date(iso) - Date.now()) / 60000);
  if (minutes <= 1) return "now";
  const [n, unit] = minutes < 60 ? [minutes, "minute"]
    : minutes < 1440 ? [Math.round(minutes / 60), "hour"] : [Math.round(minutes / 1440), "day"];
  return `in ${n} ${unit}${n === 1 ? "" : "s"}`;
}

function queueView(name, kinds, { tagline, about, empty }) {
  const s = { card: null, chess: null, locked: true, lastMove: undefined, shapes: [], result: null, early: false };
  const root = el(`view-${name}`);
  root.innerHTML = `
    <div class="card mode-header-card">
      <div class="mode-title-row"><h3>${tagline.title}</h3><span class="streak-badge" data-el="due"></span></div>
      <p class="mode-desc">${about}</p>
    </div>
    ${kinds.length > 1 ? `<div class="card chip-row" data-el="kinds">${Object.entries(KINDS).map(([k, label]) => (
      `<label><input type="checkbox" value="${k}" checked /> ${label} <span data-count="${k}"></span></label>`)).join("")}</div>` : ""}
    <div class="card" data-el="cardBox">
      <p class="mode-kind" data-el="kind"></p>
      <p class="mode-status" data-el="status" data-status>Loading…</p>
      <div class="feedback hidden" data-el="feedback"></div>
      <button type="button" class="btn-primary btn-wide hidden" data-el="next">Next</button>
      <div class="btn-row">
        <button type="button" class="btn-ghost" data-el="skip">Skip for now</button>
        <button type="button" class="btn-ghost hidden" data-el="retry">Try again</button>
        <button type="button" class="btn-ghost hidden" data-el="replay">Show the line</button>
        <button type="button" class="btn-ghost" data-el="remove">Remove from queue</button>
      </div>
      <button type="button" class="btn-secondary btn-wide hidden" data-el="early">Practise ahead</button>
    </div>
    <p class="hint"><a href="/api/practice/export" download>Download all cards for Anki</a></p>
    <div data-el="extra"></div>`;
  const ui = Object.fromEntries(
    Array.from(root.querySelectorAll("[data-el]"), (node) => [node.dataset.el, node]),
  );
  const chosen = () => (ui.kinds
    ? Array.from(ui.kinds.querySelectorAll("input:checked"), (box) => box.value) : kinds);

  function position() {
    if (!s.chess) return null;
    const side = colorName(s.card.side_to_move);
    return {
      chess: s.chess, orientation: side, movable: s.locked ? null : side,
      lastMove: s.lastMove, shapes: s.shapes,
    };
  }

  function restart() {
    s.chess = chessAt(s.card.fen);
    Object.assign(s, { locked: false, lastMove: undefined, shapes: [], result: null });
    ui.feedback.className = "feedback hidden";
    const n = s.card.moves_to_find;
    ui.status.textContent = `${s.card.side_to_move === "w" ? "White" : "Black"} to move. ${
      s.card.kind === "repertoire" ? "Play the move from your repertoire." : n > 1 ? `Find ${n} moves.` : "Find the move."}`;
    buttons();
  }

  function buttons() {
    const done = Boolean(s.result);
    const missed = done && s.result.status !== "solved";
    ui.next.classList.toggle("hidden", !done);
    ui.skip.classList.toggle("hidden", !s.card || done);
    ui.remove.classList.toggle("hidden", !s.card);
    ui.retry.classList.toggle("hidden", !missed);
    ui.replay.classList.toggle("hidden", !missed);
    ui.early.classList.toggle("hidden", Boolean(s.card));
  }

  async function next() {
    const query = new URLSearchParams(chosen().map((k) => ["kind", k]));
    if (s.early) query.set("early", "true");
    const { card, summary } = await api(`/api/practice/next?${query}`);
    s.card = card;
    counts(summary);
    if (card) {
      ui.kind.textContent = card.title || KINDS[card.kind];
      restart();
    } else {
      const total = chosen().reduce((sum, k) => sum + summary.by_kind[k].total, 0);
      s.chess = null;
      ui.kind.textContent = "";
      ui.status.textContent = !total ? empty
        : `All caught up. ${summary.next_due_at ? `The next one is due ${untilText(summary.next_due_at)}.` : ""}`;
      ui.feedback.className = "feedback hidden";
      buttons();
      ui.early.classList.toggle("hidden", !total);
    }
    refresh();
  }

  function counts(summary) {
    const waiting = chosen().reduce((n, k) => n + summary.by_kind[k].due + summary.by_kind[k].new, 0);
    ui.due.textContent = `${waiting} to do`;
    for (const node of root.querySelectorAll("[data-count]")) {
      const k = summary.by_kind[node.dataset.count];
      node.textContent = String(k.due + k.new);
    }
  }

  async function onMove(uci) {
    if (s.locked) return;
    const played = play(s.chess, uci);
    if (!played) { refresh(); return; }
    sound(played);
    Object.assign(s, { locked: true, lastMove: lastOf(uci) });
    ui.status.textContent = "Checking…";
    refresh();
    const { card } = s;
    let r;
    try {
      r = await api(`/api/practice/${card.card_id}/attempt`, { method: "POST", body: { move: uci } });
    } catch (error) {
      // The server starts a card from its first move, so the board does too.
      await api(`/api/practice/next?kind=${card.kind}`).catch(() => {});
      restart();
      ui.status.textContent = error.message;
      refresh();
      return;
    }
    if (s.card !== card) return;
    if (r.status === "continue") {
      await delay(REPLY_DELAY_MS);
      const reply = play(s.chess, r.reply_uci);
      if (reply) sound(reply);
      Object.assign(s, { locked: false, lastMove: lastOf(r.reply_uci) });
      ui.status.textContent = "Right. Find the next move.";
    } else {
      finish(r, uci);
    }
    refresh();
  }

  function finish(r, uci) {
    const solved = r.status === "solved";
    s.result = r;
    const lines = [];
    if (solved) {
      lines.push(r.alternative
        ? `<strong>${escapeHtml(r.played_san)}</strong> is just as good. The listed move is ${escapeHtml(r.best_san)}.`
        : `<strong>${escapeHtml(r.played_san)}</strong> is right.`);
    } else {
      s.chess = chessAt(r.position);
      s.lastMove = undefined;
      s.shapes = [arrow(r.best_uci, "green"), arrow(uci, "red")];
      lines.push(`You played ${escapeHtml(r.played_san)} (red). The move was <strong>${escapeHtml(r.best_san)}</strong> (green).`);
      if (r.game_move_uci && ![r.best_uci, uci].includes(r.game_move_uci)) {
        s.shapes.push(arrow(r.game_move_uci, "yellow"));
      }
    }
    if (r.game_move_san && r.game_move_san !== r.played_san) {
      lines.push(`In the game you played ${escapeHtml(r.game_move_san)}.`);
    }
    if (r.note) lines.push(escapeHtml(r.note));
    if (/^https:\/\//.test(r.game_url || "")) {
      lines.push(`<a href="${escapeHtml(r.game_url)}" target="_blank" rel="noopener">See the game</a>`);
    }
    ui.status.textContent = solved ? "Correct." : "Missed.";
    ui.feedback.className = `feedback ${solved ? "pass" : "fail"}`;
    ui.feedback.innerHTML = lines.map((l) => `<p>${l}</p>`).join("")
      + `<p class="hint">Back ${untilText(r.due_at)}.</p>`;
    buttons();
  }

  const report = (work) => async () => {
    try { await work(); } catch (error) { ui.status.textContent = error.message; }
  };
  ui.next.addEventListener("click", report(next));
  ui.skip.addEventListener("click", report(async () => {
    await api(`/api/practice/${s.card.card_id}/skip`, { method: "POST" });
    await next();
  }));
  ui.remove.addEventListener("click", report(async () => {
    await api(`/api/practice/${s.card.card_id}`, { method: "DELETE" });
    await next();
  }));
  ui.retry.addEventListener("click", () => {
    // Practice only: the miss is already recorded and is not answered twice.
    const { result } = s;
    s.chess = chessAt(result.position);
    Object.assign(s, { locked: false, lastMove: undefined, shapes: [], retrying: result });
    ui.status.textContent = "Try it again.";
    refresh();
  });
  ui.replay.addEventListener("click", async () => {
    const { result } = s;
    s.chess = chessAt(result.position);
    Object.assign(s, { shapes: [], lastMove: undefined, locked: true });
    refresh();
    await playLine(s.chess, result.line_uci, {
      still: () => s.result === result && isShowing(name),
      onStep: (move) => { s.lastMove = lastOf(uciOf(move)); },
    });
  });
  ui.early.addEventListener("click", report(async () => { s.early = true; await next(); }));
  if (ui.kinds) ui.kinds.addEventListener("change", report(next));

  registerView(name, {
    tagline: tagline.text,
    emptyNote: "Nothing to show right now.",
    position,
    async onMove(uci) {
      if (!s.retrying) { await onMove(uci); return; }
      const { result } = s;
      const right = uci === result.best_uci;
      const played = play(s.chess, uci);
      if (played) sound(played);
      s.lastMove = lastOf(uci);
      s.locked = true;
      s.retrying = null;
      ui.status.textContent = right ? "That is the move." : "Not that one either.";
      refresh();
      if (!right) {
        await delay(REPLY_DELAY_MS);
        s.chess = chessAt(result.position);
        Object.assign(s, { lastMove: undefined, shapes: [arrow(result.best_uci, "green")] });
      }
    },
    async enter() {
      s.early = false;
      s.retrying = null;
      if (ui.extra && name === "mistakes") await scanCard(ui.extra, next);
      if (!s.card || s.result) await next();
    },
  });
}

queueView("practice", Object.keys(KINDS), {
  tagline: { title: "Practice", text: "Everything you missed or chose to learn, back when it is due." },
  about: "Missed puzzles, mistakes from your games, repertoire moves and positions you saved. Each comes back after a longer gap once you get it right.",
  empty: "Nothing in the queue yet. Miss a puzzle, review a game or build a repertoire, and it fills itself.",
});
queueView("mistakes", ["mistake"], {
  tagline: { title: "Your Mistakes", text: "Your own missed wins and blunders, as puzzles." },
  about: "Positions from your own games where a clearly better move was there. Find it, then compare it with what you played.",
  empty: "No positions from your games yet.",
});

// ── Finding more mistakes ────────────────────────────────────────────────

const SITES = { chesscom: "Chess.com", lichess: "Lichess" };

async function scanCard(host, reload) {
  const { accounts } = await api("/api/sync");
  if (!accounts.length) {
    host.innerHTML = `<div class="card"><h3 class="card-title">Your games</h3>
      <p class="mode-status">Link your Chess.com or Lichess name and new games are checked for you.</p>
      <a class="btn-primary btn-wide" href="/profile">Link an account</a></div>`;
    return;
  }
  host.innerHTML = `<div class="card"><h3 class="card-title">Your games</h3>
    <p class="mode-status" data-el="text">New games are checked when you open ChessMax. A full scan looks further back and takes a few minutes.</p>
    <div class="btn-row">${accounts.map((a) => (
      `<button type="button" class="btn-secondary" data-source="${a.source}">Scan ${SITES[a.source]}</button>`)).join("")}</div></div>`;
  const text = host.querySelector("[data-el=text]");
  host.querySelector(".btn-row").onclick = async (event) => {
    const button = event.target.closest("[data-source]");
    if (!button) return;
    button.disabled = true;
    text.textContent = "Starting…";
    try {
      await stream("/api/mistakes/generate", { source: button.dataset.source }, (kind, data) => {
        if (kind === "progress") {
          text.textContent = `Checked ${data.games_scanned} games, found ${data.puzzles_created} positions so far.`;
        } else if (kind === "done") {
          text.textContent = `Done. ${data.puzzles_created || 0} new positions from ${data.games_eligible} games.`;
        } else if (kind === "error") {
          throw new Error(data.message);
        }
      });
      await reload();
    } catch (error) {
      text.textContent = error.message;
    }
    button.disabled = false;
  };
}

/** POST and read the server-sent events that come back. */
async function stream(path, body, onEvent) {
  const response = await fetch(path, {
    method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body),
  });
  if (!response.ok || !response.body) {
    const problem = await response.json().catch(() => ({}));
    throw new Error(window.ChessMax.errorText(problem.detail));
  }
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    buffer += value;
    const chunks = buffer.split(/\r?\n\r?\n/);
    buffer = chunks.pop();
    for (const chunk of chunks) {
      const kind = /^event: ?(.*)$/m.exec(chunk);
      const data = Array.from(chunk.matchAll(/^data: ?(.*)$/gm), (m) => m[1].trim()).join("\n");
      if (data) onEvent(kind ? kind[1].trim() : "message", JSON.parse(data));
    }
  }
}
