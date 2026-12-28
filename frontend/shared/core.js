/* Things every tab needs: talking to the server, reading moves, choosing a
 * promotion piece, and the player's preferences. Plain script, loaded first,
 * so both modules and classic scripts can use `window.ChessMax`. */
(function () {
  "use strict";

  /** FastAPI sends `detail` as text for our errors and as a list for bad input. */
  function errorText(detail, fallback = "Something went wrong. Try again.") {
    if (typeof detail === "string" && detail) return detail;
    if (Array.isArray(detail)) {
      const text = detail.map((d) => d && d.msg).filter(Boolean).join(" · ");
      if (text) return text;
    }
    return fallback;
  }

  async function api(path, { method = "GET", body, signal, keepalive } = {}) {
    let response;
    try {
      response = await fetch(path, {
        method,
        signal,
        keepalive,
        headers: body === undefined ? undefined : { "Content-Type": "application/json" },
        body: body === undefined ? undefined : JSON.stringify(body),
      });
    } catch (error) {
      if (error.name === "AbortError") throw error;
      throw new Error("ChessMax is not answering. Check that the server is running.");
    }
    const payload = await response.json().catch(() => ({}));
    if (!response.ok) {
      const error = new Error(errorText(payload.detail));
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  const ENTITIES = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
  const escapeHtml = (text) => String(text ?? "").replace(/[&<>"']/g, (c) => ENTITIES[c]);

  // ── Moves ───────────────────────────────────────────────────────────────

  const uciOf = (move) => `${move.from}${move.to}${move.promotion || ""}`;

  function play(chess, uci) {
    try {
      return chess.move({ from: uci.slice(0, 2), to: uci.slice(2, 4), promotion: uci[4] });
    } catch {
      return null;
    }
  }

  function dests(chess) {
    const out = new Map();
    for (const move of chess.moves({ verbose: true })) {
      const targets = out.get(move.from) || [];
      if (!targets.includes(move.to)) targets.push(move.to);
      out.set(move.from, targets);
    }
    return out;
  }

  const isPromotion = (chess, from, to) =>
    chess.moves({ square: from, verbose: true }).some((m) => m.to === to && m.promotion);

  /** Accepts Nf3, nf3, e7e8q and e8=Q. Returns UCI, or null when it is no legal move. */
  function readMove(chess, text) {
    const clean = (s) => s.replace(/[+#=x\s]/g, "");
    const wanted = clean(text.trim()).replace(/^0-0-0$/, "O-O-O").replace(/^0-0$/, "O-O");
    if (!wanted) return null;
    const moves = chess.moves({ verbose: true });
    const found = moves.find((m) => clean(m.san) === wanted)
      || moves.find((m) => uciOf(m) === wanted.toLowerCase())
      || moves.filter((m) => clean(m.san).toLowerCase() === wanted.toLowerCase()).find((_, i, a) => a.length === 1);
    return found ? uciOf(found) : null;
  }

  /** A box under `boardHost` for playing a move by keyboard. `chess()` is the position now. */
  function moveBox(boardHost, chess, onMove) {
    const form = document.createElement("form");
    form.className = "cm-move-box";
    form.innerHTML = `<input type="text" placeholder="Type a move: Nf3" autocapitalize="off" spellcheck="false"
        aria-label="Type a move, for example Nf3"><button type="submit">Play</button>`;
    const input = form.firstElementChild;
    form.addEventListener("submit", (event) => {
      event.preventDefault();
      const uci = readMove(chess(), input.value);
      input.setAttribute("aria-invalid", uci ? "false" : "true");
      if (!uci) { announce("That is not a legal move here."); return; }
      input.value = "";
      onMove(uci);
    });
    boardHost.after(form);
    return form;
  }

  /** "24...Kd7 25.Rxa7+" with numbers read from the position itself. */
  function sanLine(chess, ucis) {
    const out = [];
    for (const uci of ucis) {
      const [, side, , , , number] = chess.fen().split(" ");
      const move = play(chess, uci);
      if (!move) break;
      const label = side === "w" ? `${number}.` : `${number}...`;
      out.push({ uci, san: move.san, side, number: Number(number), label, fen: chess.fen() });
    }
    return out;
  }

  const sanText = (line) =>
    line.map((m, i) => (m.side === "w" || i === 0 ? `${m.label} ${m.san}` : m.san)).join(" ");

  /** Centipawns as pawns. Mate is only shown when it is known to be mate. */
  function formatScore(cp, mate) {
    if (typeof mate === "number" && mate !== 0) return `${mate > 0 ? "+" : "−"}M${Math.abs(mate)}`;
    if (typeof cp !== "number") return "";
    if (Math.abs(cp) >= 90000) return cp > 0 ? "mate" : "mated";
    const pawns = Math.abs(cp / 100).toFixed(cp % 10 === 0 && Math.abs(cp) >= 1000 ? 0 : 2);
    return `${cp < 0 ? "−" : "+"}${pawns}`;
  }

  // ── Promotion ───────────────────────────────────────────────────────────

  const PIECES = [["q", "queen"], ["n", "knight"], ["r", "rook"], ["b", "bishop"]];

  /** Four pieces over the promotion file. Resolves to a letter, or null if cancelled. */
  function choosePromotion(boardElement, { color, square, orientation = "white" }) {
    return new Promise((resolve) => {
      const file = square.charCodeAt(0) - 97;
      const column = orientation === "white" ? file : 7 - file;
      const atTop = (square[1] === "8") === (orientation === "white");
      const box = document.createElement("div");
      box.className = `cm-promotion cg-wrap ${atTop ? "" : "is-bottom"}`;
      box.setAttribute("role", "dialog");
      box.setAttribute("aria-label", "Promote to");
      box.innerHTML = PIECES.map(([letter, name]) => (
        `<button type="button" data-piece="${letter}" style="left:${column * 12.5}%" aria-label="${name}">`
        + `<piece class="${name} ${color}"></piece></button>`
      )).join("");
      const host = boardElement;
      if (getComputedStyle(host).position === "static") host.style.position = "relative";
      const done = (piece) => {
        document.removeEventListener("keydown", onKey, true);
        box.remove();
        resolve(piece);
      };
      const onKey = (event) => {
        if (event.key === "Escape") { event.stopPropagation(); done(null); }
        else if (PIECES.some(([letter]) => letter === event.key.toLowerCase())) {
          event.preventDefault();
          event.stopPropagation();
          done(event.key.toLowerCase());
        }
      };
      box.addEventListener("click", (event) => {
        const button = event.target.closest("button");
        done(button ? button.dataset.piece : null);
      });
      document.addEventListener("keydown", onKey, true);
      host.append(box);
      box.querySelector("button").focus({ preventScroll: true });
    });
  }

  // ── Opponent ────────────────────────────────────────────────────────────

  /** Who is really playing. Maia is optional, and a stand-in has to say so. */
  function opponentName(engine, rating) {
    return engine === "maia" || !engine
      ? `Maia ${rating}`
      : `Stockfish, held back to about ${rating}`;
  }
  const STAND_IN = "Maia is not installed, so a weakened Stockfish plays instead.";

  // ── Screen readers ──────────────────────────────────────────────────────

  let live = null;
  function announce(text) {
    if (!live) {
      live = document.createElement("div");
      live.className = "cm-sr";
      live.setAttribute("aria-live", "polite");
      document.body.append(live);
    }
    live.textContent = text;
  }

  // ── Preferences: kept on the account, mirrored locally for the first paint ─

  const PREFS_KEY = "chessmax.prefs";
  const DEFAULTS = { board: "green", sound: true };
  let prefs = { ...DEFAULTS };
  try { prefs = { ...DEFAULTS, ...JSON.parse(localStorage.getItem(PREFS_KEY) || "{}") }; } catch { /* private mode */ }

  function applyPrefs() {
    document.documentElement.dataset.board = prefs.board;
    document.documentElement.dataset.arrows = prefs.arrows || "";
    try { localStorage.setItem(PREFS_KEY, JSON.stringify(prefs)); } catch { /* private mode */ }
    if (window.LichessAudio) window.LichessAudio.setEnabled(prefs.sound !== false);
  }

  async function savePrefs(changes) {
    prefs = { ...prefs, ...changes };
    applyPrefs();
    return api("/api/profile", { method: "PATCH", body: { settings: changes } });
  }

  /** After sign-in: take the account's settings and tell it our time zone. */
  async function syncProfile() {
    const profile = await api("/api/profile");
    window.ChessMax.profile = profile;
    prefs = { ...prefs, ...profile.settings };
    applyPrefs();
    const zone = Intl.DateTimeFormat().resolvedOptions().timeZone;
    if (zone && profile.timezone == null) {
      await api("/api/profile", { method: "PATCH", body: { timezone: zone } }).catch(() => {});
    }
    return profile;
  }

  applyPrefs();
  document.addEventListener("DOMContentLoaded", applyPrefs);
  // Makes the app installable. Needs https or localhost; without it, nothing is lost.
  navigator.serviceWorker?.register("/sw.js").catch(() => {});

  /** The player's own date. The server cannot know it. */
  function localDay() {
    const now = new Date();
    return [now.getFullYear(), now.getMonth() + 1, now.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
  }

  window.ChessMax = {
    api, errorText, escapeHtml, localDay,
    uciOf, play, dests, isPromotion, readMove, moveBox, sanLine, sanText, formatScore, choosePromotion,
    opponentName, STAND_IN, announce,
    get prefs() { return prefs; }, savePrefs, syncProfile,
  };
})();
