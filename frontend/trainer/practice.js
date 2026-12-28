/* The shared practice queue. "Practice" shows everything that is due; "Your
 * Mistakes" is the same queue limited to positions from the player's games. A
 * session (session.js) is the same board with questions the server chooses. */

import {
  api, arrow, chessAt, colorName, delay, el, escapeHtml, isShowing, lastOf, play, playLine,
  refresh, registerView, REPLY_DELAY_MS, sound, uciOf,
} from "./core.js";

const KINDS = {
  puzzle: "Missed puzzle", mistake: "From your game", repertoire: "Your repertoire", review: "Saved in review",
};

/** Parts of "Your Mistakes", each with its own address. */
const SETS = [
  ["", "All"], ["allowed", "What are they threatening?"], ["missed", "Tactics you missed"], ["other", "Other mistakes"],
];
const SET_EMPTY = {
  allowed: "No position from your games where a tactic got through yet.",
  missed: "No missed tactic from your games yet.",
  other: "Nothing here yet.",
};

/** "in 3 days", "in 10 minutes" */
export function untilText(iso) {
  const minutes = Math.round((new Date(iso) - Date.now()) / 60000);
  if (minutes <= 1) return "now";
  const [n, unit] = minutes < 60 ? [minutes, "minute"]
    : minutes < 1440 ? [Math.round(minutes / 60), "hour"] : [Math.round(minutes / 1440), "day"];
  return `in ${n} ${unit}${n === 1 ? "" : "s"}`;
}

/** Whose side of the board the player sits on. */
const seat = ({ against, side_to_move: side }) => (against ? (side === "w" ? "black" : "white") : colorName(side));

/** A new position after a remembered mistake. ``against``: the idea is the opponent's. */
function followText({ against, side_to_move: side, last_move_uci: last, moves_to_find: n, fresh }) {
  const [them, you] = side === "w" ? ["White", "Black"] : ["Black", "White"];
  const count = n > 1 ? ` Find ${n} moves.` : "";
  if (!against && fresh) return `A position you have not seen. ${them} to move. What would you play?`;
  if (!against) return `A new position with the same idea. ${them} to move.${count}`;
  return `${last ? `You are ${you} and have just moved. What does it allow?` : `You are ${you}. What can ${them} do here?`} Play ${them}'s move.${count}`;
}

/** The questions of a queue: which one is next, and where its answers go. */
function practiceQueue(query) {
  const path = (card) => (card.follow_up ? `followup/${card.follow_up}` : card.card_id);
  return {
    next: () => api(`/api/practice/next?${query()}`),
    answer: (card, uci) => api(`/api/practice/${path(card)}/attempt`, { method: "POST", body: { move: uci } }),
    again: (card) => api(`/api/practice/${card.follow_up ? path(card) : `next?${query()}`}`),
    skip: (card) => (card.follow_up ? null : api(`/api/practice/${card.card_id}/skip`, { method: "POST" })),
  };
}

/** ``session`` replaces the queue, the head of the panel and what an empty board says. */
export function queueView(name, kinds, { tagline, about, empty, session = null }) {
  const s = { card: null, chess: null, locked: true, lastMove: undefined, shapes: [], result: null, early: false, asking: null, set: "" };
  const root = el(`view-${name}`);
  root.innerHTML = `
    ${session ? '<div class="card mode-header-card" data-el="head"></div>' : `<div class="card mode-header-card">
      <div class="mode-title-row"><h3>${tagline.title}</h3><span class="streak-badge" data-el="due"></span></div>
      <p class="mode-desc">${about}</p>
    </div>`}
    ${kinds.length > 1 ? `<div class="card chip-row" data-el="kinds">${Object.entries(KINDS).map(([k, label]) => (
      `<label><input type="checkbox" value="${k}" checked /> ${label} <span data-count="${k}"></span></label>`)).join("")}</div>` : ""}
    ${name === "mistakes" ? `<nav class="set-row" aria-label="Which mistakes">${SETS.map(([key, label]) => (
      `<a href="/training/mistakes${key ? `?tactics=${key}` : ""}" data-set="${key}">${label} <span data-set-count></span></a>`)).join("")}</nav>` : ""}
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
      <button type="button" class="btn-secondary btn-wide hidden" data-el="undo">Undo last removal</button>
      <button type="button" class="btn-secondary btn-wide hidden" data-el="early">Practise ahead</button>
    </div>
    ${session ? "" : '<p class="hint"><a href="/api/practice/export" download>Download all cards for Anki</a></p>'}
    <div data-el="extra"></div>`;
  const ui = Object.fromEntries(
    Array.from(root.querySelectorAll("[data-el]"), (node) => [node.dataset.el, node]),
  );
  /** Beside the board, and above it: on a phone the panel is out of sight. */
  const say = (text) => {
    ui.status.textContent = text;
    if (isShowing(name)) el("topbar-tagline").textContent = text;
  };
  const chosen = () => (ui.kinds
    ? Array.from(ui.kinds.querySelectorAll("input:checked"), (box) => box.value) : kinds);

  const query = () => {
    const q = new URLSearchParams(chosen().map((k) => ["kind", k]));
    if (s.set) q.set("tactics", s.set);
    if (s.early) q.set("early", "true");
    return q;
  };

  const queue = session || practiceQueue(query);

  function position() {
    if (!s.chess) return null;
    // While the threat is asked, the player moves the opponent's pieces.
    return {
      chess: s.chess, orientation: seat(s.card),
      movable: s.locked ? null : colorName(s.chess.turn()),
      lastMove: s.lastMove, shapes: s.shapes,
    };
  }

  /** On a phone the buttons are far below the board, and the next thing to do is on it. */
  const toBoard = () => { if (isShowing(name)) window.scrollTo(0, 0); };

  function restart() {
    const { ask } = s.card;
    s.chess = chessAt(ask ? ask.fen : s.card.fen);
    Object.assign(s, {
      locked: false, lastMove: ask && ask.move_uci ? lastOf(ask.move_uci) : undefined,
      shapes: [], result: null, asking: ask || null, retrying: null,
    });
    ui.feedback.className = "feedback hidden";
    if (ask) {
      const them = s.card.side_to_move === "w" ? "Black" : "White";
      say(ask.form === "threat"
        ? `It is your move, but look at ${them} first. What are they threatening? Play their move.`
        : `You played ${ask.move_san} here. What does it allow? Play ${them}'s answer.`);
      buttons();
      return;
    }
    if (s.card.follow_up) {
      s.lastMove = s.card.last_move_uci ? lastOf(s.card.last_move_uci) : undefined;
      say(followText(s.card));
      buttons();
      return;
    }
    const n = s.card.moves_to_find;
    say(`${s.card.side_to_move === "w" ? "White" : "Black"} to move. ${
      s.card.kind === "repertoire" ? "Play the move from your repertoire." : n > 1 ? `Find ${n} moves.` : "Find the move."}`);
    buttons();
  }

  function buttons() {
    const done = Boolean(s.result);
    const missed = done && s.result.status !== "solved";
    const follow = done && Boolean(s.result.follow_up);
    ui.next.classList.toggle("hidden", !done);
    ui.next.textContent = follow ? "Same idea, new position" : "Next";
    ui.skip.classList.toggle("hidden", !s.card || (done && !follow));
    ui.skip.textContent = follow ? "Go to the next card" : "Skip for now";
    ui.remove.classList.toggle("hidden", !s.card || Boolean(s.card.follow_up));
    ui.retry.classList.toggle("hidden", !missed);
    ui.replay.classList.toggle("hidden", !missed);
    ui.early.classList.toggle("hidden", Boolean(s.card) || Boolean(session));
  }

  async function next() {
    const wanted = s.set;
    const { card, summary, over } = await queue.next();
    if (wanted !== s.set || !isShowing(name)) return;  // something else was opened meanwhile
    s.card = card;
    if (session) {
      ui.cardBox.classList.toggle("hidden", !card);
      if (!card) { s.chess = null; s.result = null; session.end(ui.extra, over); say(""); refresh(); return; }
      ui.extra.replaceChildren();
    } else counts(summary);
    if (card) {
      ui.kind.textContent = session ? "" : card.title || KINDS[card.kind];
      restart();
      toBoard();
    } else {
      const total = s.set ? summary.mistake_sets[s.set].total
        : chosen().reduce((sum, k) => sum + summary.by_kind[k].total, 0);
      const left = (s.set ? [summary.mistake_sets[s.set]] : chosen().map((k) => summary.by_kind[k])).reduce((n, k) => n + k.new, 0);
      s.chess = null;
      ui.kind.textContent = "";
      say(!total ? (SET_EMPTY[s.set] || empty)
        : s.set && !left ? "All caught up here. They come back when they are due."
          : left ? `Enough new ones for today. ${left} more wait and come a few a day, so that what you learn does not pile up.`
            : `All caught up. ${summary.next_due_at ? `The next one is due ${untilText(summary.next_due_at)}.` : ""}`);
      ui.feedback.className = "feedback";
      ui.feedback.innerHTML = `<a href="/?lesson=paste">Review a game</a> ·
        <a href="/?lesson=sample">Try a sample lesson</a>`;
      buttons();
      ui.early.classList.toggle("hidden", !total);
    }
    refresh();
  }

  /** Its own answer is recorded, so this is a question of its own, not a card. */
  function follow(position) {
    s.card = position;
    ui.kind.textContent = "Same idea, new position";
    restart();
    toBoard();
    refresh();
  }

  function counts(summary) {
    const all = summary.mistake_sets;
    const parts = s.set ? [all[s.set]] : chosen().map((k) => summary.by_kind[k]);
    const sum = (key) => parts.reduce((n, k) => n + k[key], 0);
    for (const link of root.querySelectorAll("[data-set]")) {
      const { set } = link.dataset;
      const part = set ? all[set] : summary.by_kind.mistake;
      link.querySelector("span").textContent = String(part.due + part.new);
      if (set === s.set) link.setAttribute("aria-current", "true"); else link.removeAttribute("aria-current");
    }
    ui.due.textContent = `${sum("due") + Math.min(sum("new"), summary.new_left)} to do today`;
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
    say("Checking…");
    refresh();
    const { card } = s;
    let r;
    try {
      r = await queue.answer(card, uci);
    } catch (error) {
      // The server starts a card from its first move, so the board does too.
      await Promise.resolve(queue.again(card)).catch(() => {});
      restart();
      say(error.message);
      refresh();
      return;
    }
    if (s.card !== card) return;
    if (r.status === "continue" && r.threat) {
      s.chess = chessAt(r.fen);
      Object.assign(s, { locked: false, lastMove: undefined, shapes: [arrow(r.best_uci, "red")], asking: null });
      say(`${r.alternative ? `That works too. The strongest was ${r.best_san}.` : "Right."} ${r.says || ""} Now play a move that stops it.`);
    } else if (r.status === "continue") {
      await delay(REPLY_DELAY_MS);
      const reply = play(s.chess, r.reply_uci);
      if (reply) sound(reply);
      Object.assign(s, { locked: false, lastMove: lastOf(r.reply_uci) });
      say("Right. Find the next move.");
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
      lines.push(r.threat
        ? `Not ${escapeHtml(r.played_san)} (red). ${r.form === "threat" ? "They were threatening" : "It allows"} <strong>${escapeHtml(r.best_san)}</strong> (green). ${escapeHtml(r.says || "")}`
        : `You played ${escapeHtml(r.played_san)} (red). The move was <strong>${escapeHtml(r.best_san)}</strong> (green).`);
      if (r.game_move_uci && !r.first_san && ![r.best_uci, uci].includes(r.game_move_uci)) {
        s.shapes.push(arrow(r.game_move_uci, "yellow"));
      }
    }
    if (session && s.card.title && s.card.kind !== "mistake") lines.push(escapeHtml(s.card.title));
    if (r.idea) lines.push(`The idea: ${escapeHtml(r.idea)}.`);
    if (r.game_move_san && (r.first_san || r.game_move_san !== r.played_san)) {
      lines.push(`In the game you played ${escapeHtml(r.game_move_san)}${r.first_san ? ` instead of ${escapeHtml(r.first_san)}` : ""}.`);
    }
    if (r.note) lines.push(escapeHtml(r.note));
    if (/^https:\/\//.test(r.game_url || "")) {
      lines.push(`<a href="${escapeHtml(r.game_url)}" target="_blank" rel="noopener">See the game</a>`);
    }
    say(solved ? "Correct." : "Missed.");
    ui.feedback.className = `feedback ${solved ? "pass" : "fail"}`;
    ui.feedback.innerHTML = lines.map((l) => `<p>${l}</p>`).join("")
      + (r.follow_up ? `<p>You remembered this one. Now see if you spot the idea on a board you have not seen.</p>` : "")
      + (r.due_at ? `<p class="hint">Back ${untilText(r.due_at)}.</p>`
        : r.queued ? `<p class="hint">It is in Practice now.</p>` : "");
    buttons();
  }

  const report = (work) => async () => {
    try { await work(); } catch (error) { say(error.message); }
  };
  ui.next.addEventListener("click", report(async () => {
    if (s.result.follow_up) follow(s.result.follow_up); else await next();
  }));
  ui.skip.addEventListener("click", report(async () => {
    if (!s.result) await queue.skip(s.card);
    await next();
  }));
  ui.remove.addEventListener("click", report(async () => {
    const id = s.card.card_id;
    await api(`/api/practice/${id}`, { method: "DELETE" });
    ui.undo.dataset.card = id;
    ui.undo.classList.remove("hidden");
    await next();
  }));
  ui.undo.addEventListener("click", report(async () => {
    await api(`/api/practice/${ui.undo.dataset.card}/restore`, { method: "POST" });
    ui.undo.classList.add("hidden");
    await next();
  }));
  ui.retry.addEventListener("click", () => {
    // Practice only: the miss is already recorded and is not answered twice.
    const { result } = s;
    s.chess = chessAt(result.position);
    Object.assign(s, { locked: false, lastMove: undefined, shapes: [], retrying: result });
    say("Try it again.");
    toBoard();
    refresh();
  });
  ui.replay.addEventListener("click", async () => {
    const { result } = s;
    s.chess = chessAt(result.position);
    Object.assign(s, { shapes: [], lastMove: undefined, locked: true });
    toBoard();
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
    emptyNote: session ? "" : "Nothing to show right now.",
    leave: session && session.leave,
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
      say(right ? "That is the move." : "Not that one either.");
      refresh();
      if (!right) {
        await delay(REPLY_DELAY_MS);
        s.chess = chessAt(result.position);
        Object.assign(s, { lastMove: undefined, shapes: [arrow(result.best_uci, "green")] });
      }
    },
    async enter(given) {
      if (session) {
        s.retrying = null;
        await session.enter(ui.head, given);
        await next();
        return;
      }
      s.early = false;
      const set = SETS.some(([key]) => key === given.get("tactics")) && name === "mistakes" ? given.get("tactics") : "";
      if (set !== s.set) Object.assign(s, { set, card: null, chess: null, locked: true });
      s.retrying = null;
      if (ui.extra && name === "mistakes") await scanCard(ui.extra, next);
      const waiting = s.card && (!s.result || s.result.follow_up);
      if (waiting) say(ui.status.textContent); else await next();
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
