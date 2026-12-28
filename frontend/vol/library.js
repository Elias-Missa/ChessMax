/* Every reviewed game, a page at a time, and importing games from files. */

import { parsePgn, sideFromNames, storedReview } from "./game.js";

const { api, escapeHtml } = window.ChessMax;
const byId = (id) => document.getElementById(id);
const PAGE = 25;

let page = 0;
let older = []; // analyses saved before reviews were stored on the server
let importing = false;
let hooks = { review: () => false };

export async function showLibrary(given) {
  hooks = given;
  await moveOldGames();
  try { older = (await api("/api/vol/games")).games; } catch { older = []; }
  await refresh();
}

/** Split a text with many games. Each starts with its own [Event] line. */
export function splitGames(text) {
  const clean = text.replace(/\r\n?/g, "\n").trim();
  if (!clean) return [];
  return clean.split(/\n(?=\s*\[Event\s+")/).map((t) => t.trim()).filter(Boolean);
}

// ── The table ────────────────────────────────────────────────────────────

const day = (text) => {
  const date = new Date(text && text.length > 10 && !/[Z+]/.test(text) ? `${text.replace(" ", "T")}Z` : text);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleDateString(undefined, { dateStyle: "medium", ...(text.length > 10 ? {} : { timeZone: "UTC" }) });
};

function outcome(row) {
  if (row.result === "1/2-1/2") return "Draw";
  if (row.result !== "1-0" && row.result !== "0-1") return "—";
  return (row.result === "1-0") === (row.user_color === "white") ? "Won" : "Lost";
}

function curve(values) {
  if (!values || values.length < 2) return "—";
  const points = values.map((v, i) => `${((i / (values.length - 1)) * 72).toFixed(1)},${(21 - v * 20).toFixed(1)}`);
  return `<svg class="library-sparkline" viewBox="0 0 72 22" width="72" height="22" aria-hidden="true">
    <line x1="0" x2="72" y1="11" y2="11" /><polyline points="${points.join(" ")}" /></svg>`;
}

function rowHtml(row) {
  const href = `/game-review?game=${encodeURIComponent(row.game_id)}`;
  const theirs = row.user_color === "white" ? row.black_rating : row.white_rating;
  return `<tr data-href="${href}">
    <td>${day(row.played_at || row.created_at)}</td>
    <td><a href="${href}">${escapeHtml(row.opponent || "Unknown")}</a>${theirs ? ` <small>${theirs}</small>` : ""}</td>
    <td data-outcome="${outcome(row)}">${outcome(row)} <small>as ${row.user_color === "black" ? "Black" : "White"}</small></td>
    <td>${escapeHtml(row.opening_name || "—")}</td>
    <td>${row.accuracy == null ? "—" : `${Math.round(row.accuracy)}%`}</td>
    <td>${row.blunders}</td>
    <td>${curve(row.sparkline)}</td>
    <td>${row.avg_v == null ? "—" : Math.round(row.avg_v)}</td>
    <td><button type="button" class="btn" data-delete="${escapeHtml(row.review_id)}" data-name="${escapeHtml(row.opponent || "Unknown")}">Delete</button></td>
  </tr>`;
}

const oldHtml = (g) => `<tr>
  <td>${day(new Date(g.imported_at).toISOString())}</td>
  <td colspan="7">${escapeHtml(`${g.metadata.white || "White"} – ${g.metadata.black || "Black"}`)} <small>saved by an earlier version</small></td>
  <td><button type="button" class="btn" data-old="${escapeHtml(g.id)}">Review</button></td></tr>`;

async function refresh() {
  const body = byId("libraryTableBody");
  const query = new URLSearchParams({
    limit: PAGE, offset: page * PAGE, q: byId("librarySearch").value, order: byId("libraryOrder").value,
  });
  let data;
  try {
    data = await api(`/api/reviews?${query}`);
  } catch (error) {
    body.innerHTML = `<tr><td colspan="9" class="library-empty">${escapeHtml(
      error.status === 401 ? "Sign in to keep a library of your games." : error.message,
    )}</td></tr>`;
    return;
  }
  if (!data.reviews.length && page) { page = 0; await refresh(); return; }
  const last = Math.max(1, Math.ceil(data.total / PAGE));
  const searching = Boolean(byId("librarySearch").value);
  const extra = page === last - 1 && !searching ? older : [];
  body.innerHTML = data.reviews.map(rowHtml).join("") + extra.map(oldHtml).join("")
    || `<tr><td colspan="9" class="library-empty">${searching ? "No games match."
      : 'No games yet. <a href="/game-review">Review one</a>, import a file, or connect your account.'}</td></tr>`;
  byId("libraryCount").textContent = `${data.total} reviewed ${data.total === 1 ? "game" : "games"}.`;
  byId("libraryPage").textContent = `Page ${page + 1} of ${last}`;
  byId("libraryBack").disabled = page === 0;
  byId("libraryMore").disabled = page >= last - 1;
}

byId("libraryBack").addEventListener("click", () => { page -= 1; void refresh(); });
byId("libraryMore").addEventListener("click", () => { page += 1; void refresh(); });
byId("libraryOrder").addEventListener("change", () => { page = 0; void refresh(); });
let typing = null;
byId("librarySearch").addEventListener("input", () => {
  clearTimeout(typing);
  typing = setTimeout(() => { page = 0; void refresh(); }, 250);
});

byId("libraryTableBody").addEventListener("click", async (event) => {
  const { delete: review, name, old } = event.target.closest("button")?.dataset || {};
  if (review) {
    // eslint-disable-next-line no-alert
    if (!window.confirm(`Delete the review of your game against ${name}? If the game comes from a connected account, a later sync or report may add it again.`)) return;
    await api(`/api/review/${encodeURIComponent(review)}`, { method: "DELETE" }).catch(() => {});
    await refresh();
  } else if (old) {
    const saved = await api(`/api/vol/games/${encodeURIComponent(old)}`);
    await window.__shellNavigate("/game-review");
    hooks.review(saved.pgn);
  } else if (!event.target.closest("a")) {
    const href = event.target.closest("tr")?.dataset.href;
    if (href) void window.__shellNavigate(href);
  }
});

// ── Importing ────────────────────────────────────────────────────────────

function say(text) {
  const box = byId("libraryProgress");
  box.textContent = text;
  box.classList.toggle("hidden", !text);
}

async function gamesIn(files) {
  const texts = [];
  for (const file of files) {
    if (/\.zip$/i.test(file.name)) {
      const zip = await window.JSZip.loadAsync(file);
      const inside = Object.values(zip.files).filter((f) => !f.dir && /\.pgn$/i.test(f.name));
      for (const entry of inside) texts.push(await entry.async("text"));
    } else {
      texts.push(await file.text());
    }
  }
  return texts.flatMap(splitGames);
}

/** One game after the other: each review already uses several engines. */
async function importGames(games) {
  if (importing) { say("Another import is still running."); return; }
  if (!games.length) { say("No games found."); return; }
  importing = true;
  const failed = [];
  const { signal } = new AbortController();
  for (const [i, pgn] of games.entries()) {
    const parsed = parsePgn(pgn);
    const name = parsed ? `${parsed.meta.white} – ${parsed.meta.black}` : `game ${i + 1}`;
    const where = `Game ${i + 1} of ${games.length}: ${name}`;
    say(where);
    try {
      if (!parsed) throw new Error("not readable");
      const side = sideFromNames(parsed.meta, window.ChessMax.profile) || "white";
      await storedReview(pgn, side, "shallow", { signal, onProgress: (p) => say(p === null ? where : `${where}, ${Math.round(p * 100)}%`) });
    } catch (error) {
      failed.push(`${name} (${error.message})`);
    }
  }
  importing = false;
  const done = games.length - failed.length;
  say(`Imported ${done} ${done === 1 ? "game" : "games"}.${failed.length ? ` Not imported: ${failed.join(", ")}.` : ""}`);
  page = 0;
  await refresh();
}

byId("btnLibraryPaste").addEventListener("click", () => {
  const box = byId("libraryPgnInput");
  const games = splitGames(box.value);
  box.value = "";
  void importGames(games);
});
byId("libraryFileInput").addEventListener("change", async (event) => {
  const games = await gamesIn([...event.target.files]);
  event.target.value = "";
  void importGames(games);
});
const drop = byId("libraryDrop");
for (const name of ["dragenter", "dragover", "dragleave", "drop"]) {
  drop.addEventListener(name, (event) => {
    event.preventDefault();
    drop.classList.toggle("drag-over", name === "dragenter" || name === "dragover");
    if (name === "drop") void gamesIn([...event.dataTransfer.files]).then(importGames);
  });
}

// ── Games kept in the browser by the first version ───────────────────────

const MOVED = "chessvol_library_migrated";
async function moveOldGames() {
  try {
    if (localStorage.getItem(MOVED) || !window.ChessMax.user) return;
    const known = await indexedDB.databases?.();
    if (known && !known.some((d) => d.name === "chess-vol-library")) {
      localStorage.setItem(MOVED, "1");
      return;
    }
    const database = await window.idb.openDB("chess-vol-library", 1, {
      upgrade: (db) => { db.createObjectStore("games", { keyPath: "id" }); },
    });
    for (const g of await database.getAll("games")) {
      await api("/api/vol/games", {
        method: "POST",
        body: {
          id: g.id, imported_at: g.importedAt, source_name: g.sourceName, pgn: g.pgn || "",
          metadata: g.metadata || {}, report: g.report || {}, derived_stats: g.derivedStats || {},
        },
      }).catch(() => {});
    }
    localStorage.setItem(MOVED, "1");
  } catch { /* nothing to move, or no storage: try again next visit */ }
}
