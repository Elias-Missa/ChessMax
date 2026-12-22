/* Turning engine numbers into what is shown. Centipawns are from the side to
 * move unless a name says `White`. */

const { formatScore } = window.ChessMax;

/** Moves to mate from the side to move, or null. Older reviews did not store it,
 * so there it is read from a line that ends in mate. */
export function lineMate(line) {
  if (!line) return null;
  if (line.mate != null) return line.mate;
  const pv = line.pv_san || [];
  if (!pv.length || !pv[pv.length - 1].endsWith("#")) return null;
  const moves = Math.ceil(pv.length / 2);
  return pv.length % 2 ? moves : -moves;
}

export const flip = (value, turn) => (value == null ? value : turn === "b" ? -value : value);

/** "+1.25" or "+M3", from White's side. */
export const evalText = (cpWhite, mateWhite) =>
  cpWhite == null && mateWhite == null ? "—" : formatScore(cpWhite, mateWhite);

/** How much of the bar is White's. */
export const evalFill = (cpWhite) =>
  cpWhite == null ? 0.5 : 1 / (1 + Math.exp(-0.00368208 * Math.max(-10000, Math.min(10000, cpWhite))));

export const volColor = (score) => (score < 25 ? "low" : score < 60 ? "medium" : "high");

export const turnOf = (fen) => fen.split(" ")[1] || "w";
export const numberOf = (fen) => Number(fen.split(" ")[5]) || 1;
/** "12." or "12..." for the move about to be played. */
export const moveLabel = (fen) => `${numberOf(fen)}${turnOf(fen) === "w" ? "." : "..."}`;
