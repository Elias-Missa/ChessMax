/* Puzzles and Training. The shell calls `__puzzlesSwitchTab` to show a view. */

import { leaveTrainer, refresh, show } from "./core.js";
import { loadUser } from "./feed.js";
import "./playout.js";
import "./hold.js";
import "./forced.js";
import "./guess.js";
import "./practice.js";
import "./session.js";
import "./safe.js";
import "./thinking.js";
import "./twins.js";
import "./plans.js";
import "./lessons.js";
import "./debrief.js";
import "./arena.js";
import "./stats.js";
import "./hub.js";

window.__puzzlesSwitchTab = show;
window.__puzzlesDeactivate = leaveTrainer;
document.body.addEventListener("chessground.resize", refresh);

loadUser().catch((error) => { document.getElementById("status").textContent = error.message; });
