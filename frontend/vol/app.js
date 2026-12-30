/* Game Review: one game move by move, with the editor, the library and the
 * "Why" page behind the same sub-navigation. */

import { drawArrows } from "./arrows.js";
import {
  askMove, board, orientation, setBoardMode, showEval, showHumanEval, showLines,
  showPosition, showVolatility,
} from "./board.js";
import { drawChart, resizeChart, selectPoint } from "./chart.js";
import { leaveEditor, paintArrow, showEditor } from "./editor.js";
import { evalText, moveLabel } from "./format.js";
import {
  countLabels, fromStored, fromStream, parsePgn, POOR, sideFromNames, storedReview,
  streamedReview, waitForReview,
} from "./game.js";
import { showLibrary } from "./library.js";
import { isShowing, offerShows, stopShowing } from "./shows.js";
import { showWhy } from "./why.js";

const { api, escapeHtml, play, readMove } = window.ChessMax;
const Look = window.ChessReviewUI;
const byId = (id) => document.getElementById(id);
const show = (id, on) => byId(id).classList.toggle("hidden", !on);
const root = byId("vol-root");
const SIDES = ["white", "black"];
const BEST_COLOR = "var(--arrow-best)"; // the engine's move, on the board and in the panel
const HUMAN_COLOR = "var(--arrow-usual)"; // what players at this level choose

let tab = "game";
let game = null; // see game.js
let color = "white"; // the side the player had
let index = -1;
let run = null; // AbortController of the analysis being watched
let opening = 0;
let retry = null; // {index, solved} while a move is being tried again

const signedIn = () => Boolean(window.ChessMax.user);
const sideOf = (ply) => (ply.turn === "w" ? "white" : "black");
const percent = (value) => `${Math.round(value * 100)}%`;
const isMine = (ply) => sideOf(ply) === color;
const mistakes = () => (game?.plies || []).flatMap((p, i) => (isMine(p) && canRetry(p) && p.review.label !== "inaccuracy" ? [i] : []));
const canRetry = (p) => Boolean(p.review && POOR.has(p.review.label) && p.lines[0] && p.lines[0].uci !== p.uci);
const say = (text) => { byId("gameStatus").textContent = text; };

function saved(key, fallback) {
  try { return localStorage.getItem(key) ?? fallback; } catch { return fallback; }
}
function save(key, value) {
  try { localStorage.setItem(key, value); } catch { /* private mode */ }
}

// ── Pages ────────────────────────────────────────────────────────────────

window.__volShow = (name, query) => {
  const changed = tab !== name;
  if (changed) stopShowing();
  tab = name;
  document.body.dataset.tab = name;
  for (const el of root.querySelectorAll("[data-for]")) el.classList.toggle("hidden", el.dataset.for !== name);
  root.querySelector(".board-row").classList.toggle("hidden", !["game", "editor"].includes(name));
  root.querySelector("main.app").classList.toggle("app--game-wide", name === "game");
  if (name !== "editor") leaveEditor();
  syncLanding();
  if (name === "editor") {
    showHumanEval(null);
    clearOverlays();
    setBoardMode("editor");
    showEditor();
  } else if (name === "library") {
    void showLibrary({ review: reviewText });
  } else if (name === "about") {
    showWhy();
  } else if (query?.get("game")) {
    void openStored(query.get("game"), Number(query.get("ply")) || 0);
  } else if (query?.get("shared")) {
    void openShared(query.get("shared"), Number(query.get("ply")) || 0);
  } else if (query?.has("example")) {
    void openSample();
  } else if (game && changed) {
    setBoardMode("review");
    select(index);
  }
};

/** Until there is a game, the form takes the place of the board. */
function syncLanding() {
  root.classList.toggle("vol-game-empty", tab === "game" && !game);
}

/** The address always reopens what is on screen. */
function publishAddress() {
  if (tab !== "game") return;
  const [name, id] = game?.sharedAs ? ["shared", game.sharedAs] : ["game", game?.gameId];
  const query = id ? `?${name}=${encodeURIComponent(id)}&ply=${index + 1}` : "";
  history.replaceState(history.state, "", `/game-review${query}`);
}

// ── Getting a game ───────────────────────────────────────────────────────

/** Show the game and stop watching any earlier analysis. */
function begin(next, side) {
  run?.abort();
  if (retry) closeRetry();
  game = next;
  color = side;
  index = -1;
  syncLanding();
  setBoardMode("review");
  board.orientation(color);
  paintGame();
}

/** Replace the numbers and stay on the same move. */
function update(next, side = color) {
  const turned = side !== color;
  // Sharing may have been switched while these numbers were being worked out.
  const share = game?.shareNote ? { shareNote: game.shareNote, shareToken: game.shareToken } : {};
  game = { ...next, pgn: next.pgn || game?.pgn, ...share };
  color = side;
  if (turned) board.orientation(color);
  paintGame();
  if (retry || isShowing()) return;
  select(Math.max(0, Math.min(index, game.plies.length - 1)));
}

function progress(text) {
  return (done) => {
    // Without a value the bar shows that something is going on, and no more.
    if (done === null) byId("reviewProgress").removeAttribute("value");
    else byId("reviewProgress").value = done;
    say(done === null ? "Looking for the reasons behind the mistakes…" : `${text} ${percent(done)}`);
  };
}

async function watch(job) {
  const mine = new AbortController();
  run = mine;
  show("btnStopPgn", true);
  show("reviewProgress", true);
  byId("reviewProgress").value = 0;
  try {
    await job(mine);
  } catch (error) {
    if (run === mine) say(error.name === "AbortError" ? "Stopped." : error.message);
  } finally {
    if (run === mine) {
      run = null;
      show("btnStopPgn", false);
      show("reviewProgress", false);
    }
  }
}

/** Analyse a PGN. Returns false when it cannot be read. */
function reviewText(text, side) {
  const parsed = parsePgn(text.trim());
  if (!parsed) return false;
  const mine = side || sideFromNames(parsed.meta, window.ChessMax.profile) || "white";
  begin({
    meta: parsed.meta, pgn: text.trim(), tier: null, summary: null,
    plies: parsed.plies.map((p) => ({ ...p, turn: p.fenBefore.split(" ")[1], lines: [], review: null })),
  }, mine);
  select(0);
  void watch(async (mineRun) => {
    const { signal } = mineRun;
    if (!signedIn()) {
      const done = await streamedReview(text, parsed.meta, { signal, onProgress: progress("Analyzing…") });
      update({ ...done, pgn: text });
      say("This review is not saved. Create an account to keep your games and practice from them.");
      return;
    }
    const quick = await storedReview(text, mine, "shallow", { signal, onProgress: progress("Quick look…") });
    signal.throwIfAborted();
    update(fromStored(quick));
    await upgrade(signal);
  });
  return true;
}

/** Only the full analysis has the human side, and an older one lacks the reasons. */
const isPartial = () => game.tier !== "full" || game.lacksReasons;

async function upgrade(signal) {
  if (isPartial()) {
    const full = await storedReview(game.pgn, color, "full", { signal, gameId: game.gameId, onProgress: progress("Quick result shown. Full analysis…") });
    signal.throwIfAborted();
    update(fromStored(full));
  }
  say("");
}

/** Open a game by its id, at a move when one is given (1 is the first). */
async function openStored(gameId, ply) {
  if (game?.gameId === gameId) {
    setBoardMode("review");
    select(ply ? ply - 1 : Math.max(0, index));
    return;
  }
  run?.abort();
  opening += 1;
  const turn = opening;
  say("Opening the game…");
  try {
    const { reviews } = await api(`/api/reviews?limit=1&game_id=${encodeURIComponent(gameId)}`);
    if (!reviews.length) throw new Error("This game has no finished review yet.");
    const review = await waitForReview(reviews[0].review_id, { signal: new AbortController().signal, onProgress: () => {} });
    if (turn !== opening) return; // another game was opened meanwhile
    begin(fromStored(review), review.user_color === "black" ? "black" : "white");
    select(ply ? ply - 1 : 0);
    say("");
    if (isPartial()) void watch((mine) => upgrade(mine.signal));
  } catch (error) {
    byId("reviewFormStatus").textContent = error.message;
    say(error.message);
  }
}

/** Somebody else's review, from a link. It can be read and replayed, not changed. */
async function openShared(token, ply) {
  if (game?.sharedAs === token) {
    setBoardMode("review");
    select(ply ? ply - 1 : Math.max(0, index));
    return;
  }
  say("Opening the shared review…");
  try {
    const review = await api(`/api/shared/${encodeURIComponent(token)}`);
    begin({ ...fromStored(review), sharedAs: token }, review.user_color === "black" ? "black" : "white");
    select(ply ? ply - 1 : 0);
    say("A shared review.");
  } catch (error) {
    byId("reviewFormStatus").textContent = error.message;
    say(error.message);
  }
}

/** A game of this account, rather than an example or somebody's link. */
const canKeep = () => signedIn() && Boolean(game?.gameId);

async function openSample() {
  const status = byId("reviewFormStatus");
  status.textContent = "Loading…";
  try {
    const { meta, color: side, report } = await api("/static/vol/sample.json");
    begin(fromStream(report, meta), side);
    select(0);
    status.textContent = "";
    say("An example. Paste one of your own games to review it.");
  } catch (error) {
    status.textContent = error.message;
  }
}

window.__volAnalyzePgn = (pgn, side) => reviewText(pgn, side);

byId("reviewForm").addEventListener("submit", (event) => {
  event.preventDefault();
  const text = byId("pgnInput").value;
  const side = new FormData(event.target).get("reviewColor");
  byId("reviewFormStatus").textContent = reviewText(text, side) ? ""
    : text.trim() ? "This text is not a readable game. Copy the whole PGN and try again." : "Paste a game first.";
});
byId("pgnFile").addEventListener("change", async (event) => {
  const [file] = event.target.files;
  if (file) byId("pgnInput").value = await file.text();
  event.target.value = "";
});
byId("reviewSample").addEventListener("click", () => void openSample());
byId("btnStopPgn").addEventListener("click", () => run?.abort());
byId("reviewAnother").addEventListener("click", () => {
  run?.abort();
  game = null;
  index = -1;
  say("");
  syncLanding();
  publishAddress();
  byId("pgnInput").value = "";
  byId("pgnInput").focus();
});

// ── The whole game ───────────────────────────────────────────────────────

function paintGame() {
  const { plies, meta, summary } = game;
  for (const side of SIDES) {
    const elo = meta[`${side}Elo`];
    const label = side === "white" ? "White" : "Black";
    byId(`review${label}StripName`).textContent = `${meta[side]}${elo ? ` (${elo})` : ""}`;
    byId(`review${label}Name`).textContent = meta[side];
  }
  paintMoves();
  const graded = plies.some((p) => p.review);
  show("gameStats", graded);
  if (!graded) return;
  drawChart(plies.map((p) => ({
    label: `${moveLabel(p.fenBefore)} ${p.san}`, vol: p.vol,
    white: p.review ? (p.turn === "w" ? p.review.after : 1 - p.review.after) * 100 : null,
  })), select);
  requestAnimationFrame(resizeChart);

  const worst = mistakes().sort((a, b) => plies[b].review.loss - plies[a].review.loss)[0];
  byId("reviewCoachText").textContent = worst === undefined
    ? "You made no large mistakes in this game."
    : `Your most costly move was ${moveLabel(plies[worst].fenBefore)}${plies[worst].san}. ${plies[worst].review.coach}`;
  const opening = summary?.opening;
  show("reviewOpening", Boolean(opening?.name));
  byId("reviewOpening").textContent = opening?.name ? `${opening.name}${opening.eco ? ` · ${opening.eco}` : ""}` : "";
  for (const button of byId("gameStats").querySelectorAll("[data-side]")) {
    button.classList.toggle("active", button.dataset.side === color);
    button.setAttribute("aria-pressed", String(button.dataset.side === color));
  }
  paintTable(countLabels(plies), summary?.accuracy || {});
  paintKeyMoments(summary?.key_moments || []);
  const count = mistakes().length;
  show("retryAll", count > 0);
  byId("retryAll").textContent = count === 1 ? "Try your mistake again" : `Try your ${count} mistakes again`;
  const link = byId("exportPgn");
  show("exportPgn", Boolean(game.reviewId));
  show("debriefGame", canKeep() && !game.sharedAs);
  byId("debriefGame").href = `/training/debrief?game=${encodeURIComponent(game.gameId || "")}`;
  if (game.reviewId) link.href = `/api/review/${encodeURIComponent(game.reviewId)}/pgn`;
  paintShare();
}

function paintShare(text = game.shareNote || "") {
  game.shareNote = text;
  show("shareReview", Boolean(game.reviewId));
  show("shareStop", Boolean(game.shareToken));
  byId("shareReview").textContent = game.shareToken ? "Copy the link again" : "Share this review";
  byId("shareStatus").textContent = text;
}

byId("shareReview").addEventListener("click", async () => {
  const mine = game;
  try {
    const { token } = await api(`/api/review/${encodeURIComponent(mine.reviewId)}/share`, { method: "POST" });
    if (game.gameId === mine.gameId) game.shareToken = token; // the full review may have arrived meanwhile
    const link = `${location.origin}/game-review?shared=${token}`;
    const copied = await navigator.clipboard?.writeText(link).then(() => true, () => false);
    if (game.gameId === mine.gameId) paintShare(copied ? "Link copied. Anyone who has it can read this review." : `Anyone with this link can read this review: ${link}`);
  } catch (error) { if (game === mine) paintShare(error.message); }
});
byId("shareStop").addEventListener("click", async () => {
  const mine = game;
  try {
    await api(`/api/review/${encodeURIComponent(mine.reviewId)}/share`, { method: "DELETE" });
    if (game.gameId !== mine.gameId) return;
    game.shareToken = null;
    paintShare("The link no longer works.");
  } catch (error) { if (game === mine) paintShare(error.message); }
});

function paintTable(counts, accuracy) {
  const row = (name, white, black, kind) => `<tr${kind ? ` data-kind="${kind}"` : ""}>
    <th scope="row">${kind ? Look.renderBadgeIcon(kind, "rs-class-badge").outerHTML : ""}${name}</th><td>${white}</td><td>${black}</td></tr>`;
  const number = (value) => (typeof value === "number" ? value.toFixed(1) : "—");
  const kinds = Object.keys(Look.CLASSIFICATION_STYLES).filter((k) => counts.white[k] || counts.black[k]);
  byId("reviewClassTable").innerHTML = row("Accuracy", number(accuracy.white), number(accuracy.black))
    + kinds.map((k) => row(Look.getClassificationStyle(k).label, counts.white[k] || 0, counts.black[k] || 0, k)).join("");
}

function paintKeyMoments(moments) {
  const box = byId("reviewKeyMoments");
  show("reviewKeyMoments", moments.length > 0);
  box.innerHTML = `<h3>Key moments</h3>${moments.map((m) => {
    const p = game.plies[m.index];
    return p ? `<button type="button" class="rs-key-moment" data-index="${m.index}">
      ${Look.renderBadgeIcon(m.classification, "rs-key-moment-badge")?.outerHTML || ""}
      ${moveLabel(p.fenBefore)}${escapeHtml(m.san)} <span>−${Math.round(m.swing_pct)}%</span></button>` : "";
  }).join("")}`;
}

function paintMoves() {
  const rows = [];
  game.plies.forEach((p, i) => {
    const number = moveLabel(p.fenBefore);
    if (p.turn === "w" || !i) rows.push({ number: parseInt(number, 10), cells: p.turn === "w" ? [] : ["<span>…</span>"] });
    const kind = p.review?.label;
    const icon = kind ? Look.renderBadgeIcon(kind, "review-badge-icon review-badge-icon--list")?.outerHTML : "";
    rows.at(-1).cells.push(`<button type="button" class="move-cell" data-index="${i}"
      aria-label="${number} ${escapeHtml(p.san)}${kind ? `, ${kind}` : ""}">${escapeHtml(p.san)} ${icon || ""}</button>`);
  });
  byId("moveList").innerHTML = rows.map((r) => `<li value="${r.number}">${r.cells.join("")}</li>`).join("");
}

for (const id of ["moveList", "reviewKeyMoments"]) {
  byId(id).addEventListener("click", (event) => {
    const button = event.target.closest("[data-index]");
    if (button) select(Number(button.dataset.index));
  });
}

byId("gameStats").addEventListener("click", (event) => {
  const side = event.target.closest("[data-side]")?.dataset.side;
  if (!side || side === color) return;
  if (!game.reviewId) { update(game, side); return; }
  // The engine work stands; the server only counts the other side's mistakes.
  void watch(async ({ signal }) => {
    update(fromStored(await storedReview(game.pgn, side, game.tier, { signal, gameId: game.gameId, onProgress: progress("Switching sides…") })), side);
    say("");
  });
});

// ── One move ─────────────────────────────────────────────────────────────

function select(next) {
  if (!game || next < 0 || next >= game.plies.length) return;
  const forward = next === index + 1;
  if (retry) closeRetry();
  index = next;
  const ply = game.plies[index];
  showPosition(ply.fenAfter, ply.uci);
  showEval(ply.evalAfter, ply.mateAfter);
  showVolatility(ply.vol);
  showHumanEval(ply.human);
  showLines(byId("topLinesListGame"), ply.lines, ply.turn);
  selectPoint(index);
  paintCard(ply);
  paintOverlays();
  paintNavigation();
  publishAddress();
  if (forward && window.LichessAudio) window.LichessAudio.playMove({ san: ply.san });
}

function paintNavigation() {
  byId("reviewMoveCounter").textContent = `${index + 1} / ${game.plies.length}`;
  for (const id of ["reviewFirst", "reviewPrevious"]) byId(id).disabled = index <= 0;
  for (const id of ["reviewNext", "reviewLast"]) byId(id).disabled = index >= game.plies.length - 1;
  const list = byId("moveListWrap");
  for (const cell of list.querySelectorAll(".move-cell")) {
    const active = Number(cell.dataset.index) === index;
    cell.classList.toggle("active", active);
    cell.toggleAttribute("aria-current", active);
    if (!active) continue;
    // Scroll the list only; scrollIntoView would also move the page off the board.
    const box = list.getBoundingClientRect();
    const at = cell.getBoundingClientRect();
    if (at.top < box.top) list.scrollTop -= box.top - at.top;
    else if (at.bottom > box.bottom) list.scrollTop += at.bottom - box.bottom;
  }
}

/** The panel can be limited to moves where something better was missed. */
function wantsFindability(ply) {
  const least = Number(byId("findModeSelect").value);
  return Boolean(ply.find) && (!least || (ply.review?.loss ?? least) >= least);
}

function paintCard(ply) {
  const { review } = ply;
  byId("reviewMoveSan").textContent = `${moveLabel(ply.fenBefore)}${ply.san}`;
  const badge = byId("reviewMoveBadge");
  badge.classList.toggle("hidden", !review);
  if (review) {
    const style = Look.getClassificationStyle(review.label);
    badge.style.backgroundColor = style?.backgroundColor || "";
    badge.textContent = style?.label || review.label;
  }
  byId("reviewMoveCoach").textContent = review?.coach || "";
  offerShows(ply, color, leaveGame, () => select(index));
  byId("reviewMoveEval").textContent = ply.san.endsWith("#") ? "Checkmate" : evalText(ply.evalAfter, ply.mateAfter);
  byId("reviewMoveWin").textContent = review?.before == null ? "—" : `${percent(review.before)} → ${percent(review.after)}`;
  byId("reviewMoveAccuracy").textContent = review?.accuracy == null ? "—" : `${Math.round(review.accuracy)}%`;
  byId("reviewMoveVol").textContent = ply.vol == null ? "—" : String(Math.round(ply.vol));
  paintNotes(ply);

  const best = ply.lines[0];
  const findable = wantsFindability(ply);
  // The findability panel names the best move itself, so it is said only once.
  show("reviewBestMoveRow", Boolean(best && best.uci !== ply.uci && !findable));
  byId("reviewBestMove").textContent = best?.san || "";
  Look.renderFindability(byId("reviewFindability"), findable ? ply.find : null, best?.san, { playedSan: ply.san });

  show("retryStart", canRetry(ply));
  show("saveCard", canKeep() && Boolean(best && best.uci !== ply.uci));
  byId("playFromHere").href = `/training/playout?fen=${encodeURIComponent(ply.fenBefore)}`;
  byId("actionStatus").textContent = "";
}

function paintNotes(ply) {
  const notes = [];
  if (ply.advice) notes.push(ply.advice);
  const best = ply.lines[0]?.uci;
  if (ply.human?.top_move_uci === ply.uci && best !== ply.uci && POOR.has(ply.review?.label)) {
    notes.push({
      kind: "level", severity: "info", headline: "The usual move at your level",
      detail: `Players around ${ply.human.rating} choose this most often here. The better move is one few of them find.`,
    });
  }
  const box = byId("reviewNotes");
  box.classList.toggle("hidden", !notes.length);
  box.innerHTML = notes.map((n) => `<div class="review-note" data-kind="${escapeHtml(n.kind)}" data-severity="${escapeHtml(n.severity)}">
    <b>${escapeHtml(n.headline)}</b><span>${escapeHtml(n.detail)}</span></div>`).join("");
}

// ── On the board ─────────────────────────────────────────────────────────

/** Arrows appear only on a mistake: after a good move they answer nothing. */
function arrowsFor(ply) {
  if (!byId("arrowToggleGame").checked || !POOR.has(ply.review?.label)) return [];
  const best = ply.lines[0];
  const arrows = [];
  if (best) {
    const found = ply.find;
    arrows.push({
      uci: best.uci, color: BEST_COLOR,
      tip: `<strong>Best move: ${escapeHtml(best.san)}</strong>${found
        ? `<span>${escapeHtml(found.band || "")}: ${found.score} in 100 players find it</span>` : ""}`,
    });
  }
  if (ply.human?.top_move_uci && ply.human.top_move_uci !== best?.uci) {
    arrows.push({
      uci: ply.human.top_move_uci, color: HUMAN_COLOR,
      tip: `<strong>The usual move at this level</strong><span>${percent(ply.human.top_move_p || 0)} of players around ${ply.human.rating} choose it</span>`,
    });
  }
  return arrows;
}

/** The large board shows something else for a while, so nothing about the game's
 * position may stay beside it. */
function leaveGame() {
  clearOverlays();
  showEval(null, null);
  showHumanEval(null);
  showVolatility(null);
}

function paintOverlays() {
  const ply = game?.plies[index];
  if (!ply || retry || isShowing()) { clearOverlays(); return; }
  drawArrows(arrowsFor(ply), orientation());
  const badge = byId("reviewBoardOverlay");
  if (ply.review) Look.renderBoardOverlay(badge, ply.review.label, ply.uci.slice(2, 4), orientation());
  else Look.clearBoardOverlay(badge);
  const white = orientation() === "white";
  // Each name stands beside its own pieces.
  byId("stripBlack").style.order = white ? 0 : 2;
  root.querySelector(".board-stage").style.order = 1;
  byId("stripWhite").style.order = white ? 2 : 0;
  root.querySelector(".review-navigation").style.order = 3;
  void paintPieceValues(ply.fenAfter);
}

function clearOverlays() {
  drawArrows([], orientation());
  Look.clearBoardOverlay(byId("reviewBoardOverlay"));
  byId("pieceValueOverlay").replaceChildren();
}

// What each piece is worth here costs about one search per piece, so it is off
// until asked for, and a quick walk through the game never waits for it.
const pieceValues = new Map();
async function paintPieceValues(fen) {
  const layer = byId("pieceValueOverlay");
  layer.replaceChildren();
  if (!byId("pieceValuesToggle").checked) return;
  if (!pieceValues.has(fen)) {
    say("Measuring the pieces…");
    try {
      pieceValues.set(fen, await api("/api/dev/piece-values", { method: "POST", body: { fen, depth: 12 } }));
      say("");
    } catch (error) {
      say(error.message);
      return;
    }
  }
  if (game?.plies[index]?.fenAfter !== fen || retry || isShowing() || tab !== "game") return;
  layer.classList.remove("hidden");
  layer.innerHTML = pieceValues.get(fen).pieces.map((piece) => {
    const at = Look.squareToOverlayPosition(piece.square, orientation());
    const strength = 0.25 + 0.6 * Math.min(1, Math.abs(piece.premium_cp) / 300);
    const ink = piece.premium_cp >= 0 ? "80, 220, 90" : "235, 90, 90";
    return `<div class="pv-cell" style="top:${at.top};left:${at.left}"><span class="pv-chip"
      style="background:rgba(${ink}, ${strength})">${(piece.anchored_cp / 100).toFixed(1)}</span></div>`;
  }).join("");
}

// ── Try again ────────────────────────────────────────────────────────────

function startRetry(at) {
  const ply = game.plies[at];
  if (index !== at) select(at);
  stopShowing();
  retry = { index: at, done: false, missed: false };
  clearOverlays();
  root.classList.add("is-retrying"); // the summary names the answer
  show("moveView", false);
  show("retryView", true);
  show("retryNext", false);
  show("retryShow", true);
  show("retryForm", true);
  // The bars and lines describe the position after the move, or give it away.
  showEval(null, null);
  showHumanEval(null);
  showLines(byId("topLinesListGame"), []);
  byId("retryTitle").textContent = `Find a better move than ${ply.san}`;
  byId("retryText").textContent = `${ply.turn === "w" ? "White" : "Black"} to move.`;
  byId("retryMove").value = "";
  askMove(new window.Chess(ply.fenBefore), tryMove);
}

async function tryMove(uci) {
  const attempt = retry;
  const ply = game.plies[attempt.index];
  const best = ply.lines[0];
  const chess = new window.Chess(ply.fenBefore);
  const san = play(chess, uci).san;
  showPosition(chess.fen(), uci);
  byId("retryText").textContent = "Checking…";
  const again = (text) => {
    byId("retryText").textContent = `${text} Try again, or show the answer.`;
    byId("retryMove").value = "";
    if (!attempt.missed) { attempt.missed = true; void keep(ply, true); }
    setTimeout(() => { if (retry === attempt && !attempt.done) askMove(new window.Chess(ply.fenBefore), tryMove); }, 700);
  };
  if (uci === ply.uci) { again(`${san} is the move from the game.`); return; }
  const listed = ply.lines.find((line) => line.uci === uci);
  let solved = uci === best.uci || chess.in_checkmate();
  let checked = true;
  if (!solved && canKeep()) {
    try {
      const answer = await api("/api/practice/check", { method: "POST", body: { fen: ply.fenBefore, move: uci, best: best.uci } });
      solved = answer.solved;
      checked = answer.checked;
    } catch { checked = false; }
  } else if (!solved) {
    checked = Boolean(listed);
    solved = checked && Math.abs(listed.eval_cp - best.eval_cp) <= 30;
  }
  if (retry !== attempt) return;
  if (!solved) { again(checked ? `${san} is not good enough.` : `${san} is not the best move.`); return; }
  finishRetry(uci === best.uci ? `Yes, ${san} is the best move.` : `Yes, ${san} is also good. The engine’s first choice is ${best.san}.`);
}

function finishRetry(text) {
  const ply = game.plies[retry.index];
  retry.done = true;
  show("retryShow", false);
  show("retryForm", false);
  show("retryNext", mistakes().some((i) => i > retry.index));
  setBoardMode("review");
  byId("retryText").textContent = `${text} Line: ${(ply.lines[0].pv_san || []).join(" ")}${retry.missed && canKeep() ? ". It will come back in Practice." : ""}`;
}

/** The engine's line as coordinates, as far as it can be replayed. */
function lineUci(fen, line) {
  const chess = new window.Chess(fen);
  const out = [];
  for (const san of (line.pv_san || []).slice(0, 12)) {
    let move = null;
    try { move = chess.move(san); } catch { /* the line ends here */ }
    if (!move) break;
    out.push(move.from + move.to + (move.promotion || ""));
  }
  return out[0] === line.uci ? out : [line.uci];
}

/** Put the position in the practice queue. */
function keep(ply, missed) {
  if (!canKeep()) return Promise.resolve();
  const { white, black } = game.meta;
  return api("/api/practice", {
    method: "POST",
    body: {
      fen: ply.fenBefore, line: lineUci(ply.fenBefore, ply.lines[0]), missed,
      ref: `${game.gameId}:${game.plies.indexOf(ply) + 1}`,
      title: `${white} – ${black}, move ${parseInt(moveLabel(ply.fenBefore), 10)}`.slice(0, 120),
      note: `You played ${ply.san}. ${ply.review?.coach || ""}`.trim().slice(0, 500),
    },
  });
}

function closeRetry() {
  retry = null;
  root.classList.remove("is-retrying");
  show("moveView", true);
  show("retryView", false);
  setBoardMode("review");
}

byId("retryStart").addEventListener("click", () => startRetry(index));
byId("retryAll").addEventListener("click", () => startRetry(mistakes()[0]));
byId("retryNext").addEventListener("click", () => startRetry(mistakes().find((i) => i > retry.index)));
byId("retryClose").addEventListener("click", () => select(retry.index));
byId("retryShow").addEventListener("click", () => {
  const ply = game.plies[retry.index];
  if (!retry.missed) { retry.missed = true; void keep(ply, true); }
  const chess = new window.Chess(ply.fenBefore);
  play(chess, ply.lines[0].uci);
  finishRetry(`The best move is ${ply.lines[0].san}.`);
  showPosition(chess.fen(), ply.lines[0].uci);
});
byId("retryForm").addEventListener("submit", (event) => {
  event.preventDefault();
  const uci = readMove(new window.Chess(game.plies[retry.index].fenBefore), byId("retryMove").value);
  if (uci) void tryMove(uci);
  else byId("retryText").textContent = "That is not a legal move here. Write it like Nf3 or e8=Q.";
});
byId("saveCard").addEventListener("click", async () => {
  const status = byId("actionStatus");
  try {
    await keep(game.plies[index], false);
    status.innerHTML = 'Saved. It is waiting in <a href="/training/practice">Practice</a>.';
  } catch (error) {
    status.textContent = error.message;
  }
});

// ── Moving around, and display options ───────────────────────────────────

const last = () => game.plies.length - 1;
byId("reviewFirst").addEventListener("click", () => select(0));
byId("reviewPrevious").addEventListener("click", () => select(index - 1));
byId("reviewNext").addEventListener("click", () => select(index + 1));
byId("reviewLast").addEventListener("click", () => select(last()));
byId("reviewFlip").addEventListener("click", () => {
  board.flip();
  setTimeout(paintOverlays);
});

window.addEventListener("keydown", (event) => {
  if (tab !== "game" || !game || root.classList.contains("hidden") || retry) return;
  if (event.ctrlKey || event.metaKey || event.altKey || event.target.closest?.("input, textarea, select")) return;
  const next = { ArrowRight: index + 1, ArrowLeft: index - 1, Home: 0, End: last() }[event.key];
  if (next === undefined) return;
  event.preventDefault();
  select(next);
});

window.addEventListener("resize", () => {
  if (root.classList.contains("hidden")) return;
  board.resize();
  if (tab === "editor") paintArrow();
  if (tab === "game" && game) { paintOverlays(); resizeChart(); }
});

const repaint = () => { if (game && index >= 0 && !retry) select(index); };
byId("findModeSelect").value = saved("cvb.findability.mode", "always");
byId("findModeSelect").addEventListener("change", (event) => { save("cvb.findability.mode", event.target.value); repaint(); });
byId("arrowToggleGame").checked = saved("chessmax.review.arrows", "1") === "1";
byId("arrowToggleGame").addEventListener("change", (event) => { save("chessmax.review.arrows", event.target.checked ? "1" : "0"); repaint(); });
byId("pieceValuesToggle").checked = saved("chessmax.review.pieceValues", "0") === "1";
byId("pieceValuesToggle").addEventListener("change", (event) => { save("chessmax.review.pieceValues", event.target.checked ? "1" : "0"); repaint(); });

api("/api/health").then(({ stockfish, maia }) => {
  byId("engineNote").textContent = !stockfish ? "Stockfish is not installed, so games cannot be analyzed."
    : maia ? "Moves are judged by Stockfish. The human view comes from Maia."
      : "Moves are judged by Stockfish. Maia is not installed, so there is no human evaluation and no “how hard to find”.";
}).catch(() => {});
