/* The Training front page: what each mode is for, and which one to do now. */

import { api, el, escapeHtml, registerView } from "./core.js";
import { untilText } from "./practice.js";

const MODES = [
  ["practice", "/training/practice", "Practice", "Everything you missed, back when it is due.", 10],
  ["debrief", "/training/debrief", "Debrief", "The moves that decided your last game, and why you played them.", 2],
  ["safe", "/training/safe", "Is This Safe?", "A move is about to be played. Does it lose something? Look before you answer.", 10],
  ["mistakes", "/training/mistakes", "Your Mistakes", "Positions from your own games, as puzzles.", 10],
  ["threats", "/training/mistakes?tactics=allowed", "What Are They Threatening?", "Tactics that got through in your own games. Find them first, then stop them.", 10],
  ["plans", "/training/plans", "Middlegame Plans", "What to do with the pawns your openings give you, shown by masters.", 15],
  ["endgame", "/training/endgame", "Endgame Arena", "Hold draws, convert wins and save losses.", 15],
  ["forced", "/training/forced", "Forced Lines", "Calculate the whole line before you move.", 10],
  ["evalhold", "/training/eval-hold", "Eval Hold", "Play solid moves in a row without a slip.", 10],
  ["defense", "/training/defense", "Defense Gym", "Start worse and do not collapse.", 10],
  ["guess", "/training/guess-eval", "Guess Eval", "Judge who is better, and how sharp it is.", 5],
  ["playout", "/training/playout", "Play Out", "Play any position against a human-like opponent.", 15],
];
const DONE = { evalhold: "held", defense: "held", endgame: "passed", forced: "solved", guess: "within a pawn", playout: "won", plans: "good moves", debrief: "found at the first try" };

registerView("hub", {
  tagline: "",
  async enter() {
    const data = await api("/api/training");
    const { queue, recommended } = data;
    const due = queue.due + queue.new;
    const suggested = due ? { practice: { why: `${due} waiting` }, ...recommended } : recommended;
    const cards = MODES.map(([key, route, title, about, minutes]) => {
      const pick = suggested[key];
      const did = data.modes[key];
      return {
        rank: pick ? 0 : 1,
        html: `<a class="hub-card${pick ? " is-pick" : ""}" href="${escapeHtml((pick && pick.route) || route)}">
          <span class="hub-top"><strong>${title}</strong><span class="hint">${minutes} min</span></span>
          <span>${about}</span>
          ${pick ? `<span class="hub-pick">Recommended: ${escapeHtml(pick.why)}</span>` : ""}
          <span class="hint">${history(key, did, queue)}</span></a>`,
      };
    });
    el("hub-cards").innerHTML = cards.sort((a, b) => a.rank - b.rank).map((c) => c.html).join("");
  },
});

function history(key, did, queue) {
  if (key === "practice" && queue.total && !(queue.due + queue.new)) {
    return `Caught up. Next one due ${untilText(queue.next_due_at)}.`;
  }
  if (!did.total) return "Not tried yet";
  return `${did.passed} of ${did.total} ${DONE[key] || "right"}`;
}
