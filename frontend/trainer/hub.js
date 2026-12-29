/* Every exercise on its own. What to do now is Today's business, not this page's. */

import { api, el, registerView } from "./core.js";
import { untilText } from "./practice.js";

const MODES = [
  ["practice", "/training/practice", "Practice", "Everything you missed, back when it is due.", 10],
  ["debrief", "/training/debrief", "Debrief", "The moves that decided your last game, and why you played them.", 2],
  ["safe", "/training/safe", "Is This Safe?", "A move is about to be played. Does it lose something? Look before you answer.", 10],
  ["twins", "/training/twins", "Twins", "The same tempting move on two boards. On one it wins, on the other it loses.", 5],
  ["thinking", "/training/thinking", "Show Your Thinking", "Your moves, your choice, the answer you expect. See which step breaks.", 10],
  ["mistakes", "/training/mistakes", "Your Mistakes", "Positions from your own games, as puzzles.", 10],
  ["threats", "/training/mistakes?tactics=allowed", "What Are They Threatening?", "Tactics that got through in your own games. Find them first, then stop them.", 10],
  ["plans", "/training/plans", "Middlegame Plans", "What to do with the pawns your openings give you, shown by masters.", 15],
  ["lessons", "/training/lessons", "Lessons", "Pawn structures, attacks, tactics and endings, first the ones your openings lead to.", 10],
  ["endgame", "/training/endgame", "Endgame Arena", "Hold draws, convert wins and save losses.", 15],
  ["forced", "/training/forced", "Forced Lines", "Calculate the whole line before you move.", 10],
  ["evalhold", "/training/eval-hold", "Eval Hold", "Play solid moves in a row without a slip.", 10],
  ["defense", "/training/defense", "Defense Gym", "Start worse and do not collapse.", 10],
  ["guess", "/training/guess-eval", "Guess Eval", "Judge who is better, and how sharp it is.", 5],
  ["playout", "/training/playout", "Play Out", "Play any position against a human-like opponent.", 15],
];
const DONE = { evalhold: "held", defense: "held", endgame: "passed", forced: "solved", guess: "within a pawn", playout: "won", plans: "good moves", lessons: "right after the lesson", debrief: "found at the first try" };

registerView("hub", {
  tagline: "",
  async enter() {
    const { modes, queue } = await api("/api/training");
    el("hub-cards").innerHTML = MODES.map(([key, route, title, about, minutes]) => (
      `<a class="hub-card" href="${route}">
        <span class="hub-top"><strong>${title}</strong><span class="hint">${minutes} min</span></span>
        <span>${about}</span><span class="hint">${history(key, modes[key], queue)}</span></a>`)).join("")
      + `<a class="hub-card" href="/puzzles"><span class="hub-top"><strong>Puzzles</strong></span>
        <span>One after another, rated, or on one theme.</span></a>`;
  },
});

function history(key, did, queue) {
  if (key === "practice" && queue.total && !queue.waiting) {
    return `Caught up. Next one due ${untilText(queue.next_due_at)}.`;
  }
  if (key === "practice" && queue.waiting) return `${queue.waiting} waiting today`;
  if (!did.total) return "Not tried yet";
  return `${did.passed} of ${did.total} ${DONE[key] || "right"}`;
}
