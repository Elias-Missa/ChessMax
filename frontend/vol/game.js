/* One reviewed game, in one shape, wherever it came from: a stored review, a
 * live analysis without an account, or an example file. No page elements here. */

import { flip, lineMate, turnOf } from "./format.js";

const { api, play } = window.ChessMax;
export const POOR = new Set(["inaccuracy", "mistake", "miss", "blunder"]);

/** The PGN's headers and moves, or null when it cannot be read. */
export function parsePgn(text) {
  try {
    const chess = new window.Chess();
    if (!chess.load_pgn(text, { sloppy: true })) return null;
    const moves = chess.history({ verbose: true });
    if (!moves.length) return null;
    const headers = chess.header();
    // A game from a set-up position must be replayed from that position.
    const replay = headers.FEN ? new window.Chess(headers.FEN) : new window.Chess();
    const plies = moves.map((m) => {
      const fenBefore = replay.fen();
      const uci = `${m.from}${m.to}${m.promotion || ""}`;
      return { fenBefore, uci, san: play(replay, uci).san, fenAfter: replay.fen() };
    });
    return { headers, plies, meta: metaOf(headers) };
  } catch {
    return null;
  }
}

const known = (value) => (value && value !== "?" ? value : "");
const metaOf = (h) => ({
  white: known(h.White) || "White", black: known(h.Black) || "Black",
  whiteElo: known(h.WhiteElo), blackElo: known(h.BlackElo), result: h.Result || "*",
});

/** The side whose name matches one of the player's own accounts, or null. */
export function sideFromNames(meta, profile) {
  const mine = [profile?.chesscom_username, profile?.lichess_username]
    .filter(Boolean).map((name) => name.toLowerCase());
  if (mine.includes(meta.white.toLowerCase())) return "white";
  if (mine.includes(meta.black.toLowerCase())) return "black";
  return null;
}

function ply(base, { evalCp, lines, vol, note, label, loss, evalAfter, advice, human, find }) {
  return {
    ...base, turn: turnOf(base.fenBefore), evalCp, lines: lines || [], vol, advice, human, find,
    review: label ? {
      label, loss, evalAfter,
      before: note?.expected_points_before ?? null,
      after: note?.expected_points_after ?? null,
      accuracy: note?.accuracy ?? null, coach: note?.coach || "", shows: note?.shows || null,
    } : null,
  };
}

/** Fill in what depends on the next move: the evaluation after each one. */
function finish(plies) {
  return plies.map((p, i) => {
    const next = plies[i + 1];
    const line = next?.lines[0];
    const mate = line ? flip(lineMate(line), next.turn) : null;
    const after = p.review?.evalAfter ?? (next ? flip(next.evalCp, next.turn) : null);
    return { ...p, evalAfter: after, mateAfter: mate };
  });
}

export function fromStream(report, meta) {
  return {
    meta, tier: "full", summary: report.game_review || null,
    plies: finish(report.plies.map((p) => ply(
      { fenBefore: p.fen_before, fenAfter: p.fen_after, san: p.san, uci: p.move_uci },
      {
        evalCp: p.eval_cp, lines: p.volatility.top_lines, vol: p.volatility.score,
        note: p.review, label: p.review?.classification, loss: p.review && p.review.expected_points_loss * 100,
        evalAfter: p.review?.eval_after_cp_white, advice: p.vol_advice, human: p.human_eval,
        find: p.findability,
      },
    ))),
  };
}

export function fromStored(review) {
  return {
    reviewId: review.review_id, gameId: review.game_id, color: review.user_color,
    shareToken: review.share_token || null, tier: review.depth_tier, pgn: review.pgn, summary: review.detail?.summary || null,
    lacksReasons: Boolean(review.lacks_second_look),
    meta: {
      white: review.white_name || "White", black: review.black_name || "Black",
      whiteElo: review.white_rating, blackElo: review.black_rating, result: review.result || "*",
    },
    plies: finish(review.moves.map((m) => {
      const d = m.detail || {};
      return ply(
        { fenBefore: d.fen_before, fenAfter: d.fen_after, san: m.san, uci: d.move_uci },
        {
          evalCp: d.eval_cp, lines: d.top_lines, vol: m.volatility, note: m.note,
          label: m.classification, loss: m.delta_w, evalAfter: d.eval_after_cp,
          advice: d.vol_advice, human: d.human_eval,
          find: m.findability == null ? null : {
            ...m.findability_detail, score: m.findability,
            personal: m.findability_personal, r_find: m.r_find,
          },
        },
      );
    })),
  };
}

/** Accuracy and move labels per side, counted from the moves on screen. */
export function countLabels(plies) {
  const out = { white: {}, black: {} };
  for (const p of plies) {
    if (!p.review) continue;
    const side = out[p.turn === "w" ? "white" : "black"];
    side[p.review.label] = (side[p.review.label] || 0) + 1;
  }
  return out;
}

const wait = (ms) => new Promise((done) => { setTimeout(done, ms); });

/** Start (or find) a stored review and wait for it. `onProgress` gets 0 to 1, or null
 * while an older one is given the reasons it lacks: nobody can say how far that is. */
export async function storedReview(pgn, color, tier, { signal, onProgress, gameId }) {
  const started = await api("/api/review", {
    method: "POST", signal, body: { pgn, source: "pgn", user_color: color, depth_tier: tier, game_id: gameId },
  });
  return waitForReview(started.review_id, { signal, onProgress, settled: true });
}

/** A finished review can be read at once; `settled` waits until nothing is added to it. */
export async function waitForReview(id, { signal, onProgress, settled = false }) {
  let failures = 0;
  for (;;) {
    let review = null;
    try {
      review = await api(`/api/review/${encodeURIComponent(id)}`, { signal });
      failures = 0;
    } catch (error) {
      // One lost answer is not a failed review; the job runs on the server.
      failures += 1;
      if (error.name === "AbortError" || error.status === 404 || failures >= 5) throw error;
    }
    if (review?.status === "complete" && !(settled && review.busy)) return review;
    if (review?.status === "error") throw new Error("The analysis stopped with an error. Try again.");
    if (review) onProgress(review.status === "complete" ? null : review.progress || 0);
    await wait(1000);
    signal.throwIfAborted();
  }
}

/** Analyse without an account. Nothing is stored. */
export async function streamedReview(pgn, meta, { signal, onProgress }) {
  const response = await fetch("/analyze/pgn", {
    method: "POST", signal, headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ pgn, deep: false }),
  });
  if (!response.ok || !response.body) throw new Error("The analysis could not start. Try again.");
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) throw new Error("The analysis ended early. Try again.");
    const events = (buffer + value).split(/\r\n\r\n|\n\n/);
    buffer = events.pop();
    for (const event of events) {
      const name = /^event: ?(.*)$/m.exec(event)?.[1];
      const data = /^data: ?(.*)$/m.exec(event)?.[1];
      if (!data) continue;
      const payload = JSON.parse(data);
      if (name === "ply") onProgress(payload.done / payload.total);
      if (name === "error") throw new Error(payload.message || "The analysis failed.");
      if (name === "done") return fromStream(payload, meta);
    }
  }
}
