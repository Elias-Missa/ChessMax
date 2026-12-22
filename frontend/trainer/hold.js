/* Eval Hold and Defense Gym: play N moves without letting the position slip. */

import {
  api, arrow, chessAt, colorName, delay, el, escapeHtml, formatScore, lastOf, nearestRating,
  opponentName, play, ratingOptions, refresh, registerView, REPLY_DELAY_MS, sound, STAND_IN, user,
} from "./core.js";

const MODES = {
  evalhold: {
    title: "Eval Hold", start: "Start run", quit: "Give up", moves: [3, 5, 8, 12], usual: 5,
    tagline: "Play solid moves in a row. One slip ends the run.",
    about: "Play several moves in a row without giving anything away. One slip ends the run.",
    limits: { forgiving: "one move may cost 15 points", normal: "one move may cost 10 points", strict: "one move may cost 5 points" },
    active: "Your move. Keep it steady.", pass: "Held it.",
  },
  defense: {
    title: "Defense Gym", start: "Find a bad position", quit: "Resign", moves: [4, 6, 8, 12], usual: 6,
    tagline: "You start worse. Do not let it get worse still.",
    about: "You start one or two pawns worse. The aim is to survive, not to win.",
    limits: { forgiving: "you may slide 15 points in all", normal: "you may slide 10 points in all", strict: "you may slide 5 points in all" },
    active: "Hold on. Do not let it collapse.", pass: "Survived.",
  },
};
const LEVEL_NAMES = { forgiving: "Forgiving", normal: "Normal", strict: "Strict" };

for (const [mode, text] of Object.entries(MODES)) {
  const s = { id: null, active: false, busy: false, chess: null, color: "w", lastMove: undefined, shapes: [] };
  const root = el(`view-${mode}`);
  root.innerHTML = `
    <div class="card mode-header-card">
      <div class="mode-title-row"><h3>${text.title}</h3><span class="streak-badge" data-el="badge"></span></div>
      <p class="mode-desc">${text.about}</p>
    </div>
    <form class="card" data-el="setup">
      <label class="field-row"><span>Moves</span><select data-el="moves">${text.moves.map(
        (n) => `<option${n === text.usual ? " selected" : ""}>${n}</option>`).join("")}</select></label>
      <label class="field-row"><span>How strict</span><select data-el="strictness">${Object.keys(LEVEL_NAMES).map(
        (k) => `<option value="${k}"${k === "normal" ? " selected" : ""}>${LEVEL_NAMES[k]}</option>`).join("")}</select></label>
      <p class="hint" data-el="limit"></p>
      <label class="field-row"><span>Opponent rating</span><select data-el="opponent">${ratingOptions(1500)}</select></label>
      <button type="submit" class="btn-primary btn-wide">${text.start}</button>
    </form>
    <div class="card hidden" data-el="live">
      <div class="hold-progress">
        <div class="hold-progress-track"><div class="hold-progress-fill" data-el="bar"></div></div>
        <span class="hold-progress-label" data-el="counter"></span>
      </div>
      <div class="meta-row"><span>Your score at the start</span><strong data-el="baseline"></strong></div>
      <div class="meta-row"><span>Your score now</span><strong data-el="now"></strong></div>
      <div class="meta-row"><span>Opponent</span><strong data-el="who"></strong></div>
      <button type="button" class="btn-ghost btn-wide" data-el="quit">${text.quit}</button>
    </div>
    <p class="mode-status" data-el="status" data-status></p>
    <div class="feedback hidden" data-el="feedback"></div>
    <div class="card stats-grid" data-el="totals"></div>`;
  const ui = Object.fromEntries(
    Array.from(root.querySelectorAll("[data-el]"), (node) => [node.dataset.el, node]),
  );

  registerView(mode, {
    tagline: text.tagline,
    emptyNote: `Press “${text.start}” to get a position.`,
    position: () => s.chess && {
      chess: s.chess,
      orientation: colorName(s.color),
      movable: s.active && !s.busy && s.chess.turn() === s.color ? colorName(s.color) : null,
      lastMove: s.lastMove,
      shapes: s.shapes,
    },
    onMove,
    enter() {
      if (!s.active) ui.opponent.value = nearestRating(user.rating);
      describeLimit();
      return loadTotals();
    },
  });

  const describeLimit = () => {
    ui.limit.textContent = `${LEVEL_NAMES[ui.strictness.value]}: ${text.limits[ui.strictness.value]} of winning chances.`;
  };
  ui.strictness.addEventListener("change", describeLimit);

  ui.setup.addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = ui.setup.querySelector("button");
    button.disabled = true;
    ui.status.textContent = "Looking for a position…";
    ui.feedback.className = "feedback hidden";
    try {
      const game = await api(`/api/${mode}/start`, {
        method: "POST",
        body: {
          target_moves: Number(ui.moves.value), strictness: ui.strictness.value,
          maia_rating: Number(ui.opponent.value),
        },
      });
      Object.assign(s, {
        id: game.session_id, active: true, busy: false, chess: chessAt(game.fen),
        color: game.user_color, lastMove: undefined, shapes: [],
      });
      ui.baseline.textContent = formatScore(game.baseline_eval_cp);
      ui.now.textContent = formatScore(game.baseline_eval_cp);
      ui.who.textContent = opponentName("maia", game.maia_rating);
      progress(0, game.target_moves);
      ui.status.textContent = text.active;
      toggle(true);
    } catch (error) {
      ui.status.textContent = error.message;
    }
    button.disabled = false;
    refresh();
  });

  ui.quit.addEventListener("click", async () => {
    await api(`/api/${mode}/${s.id}/end`, { method: "POST" }).catch(() => {});
    s.active = false;
    toggle(false);
    ui.status.textContent = "Stopped. The streak starts over.";
    refresh();
    await loadTotals();
  });

  function toggle(live) {
    ui.live.classList.toggle("hidden", !live);
    ui.setup.classList.toggle("hidden", live);
  }

  function progress(done, target) {
    ui.counter.textContent = `${done} / ${target}`;
    ui.bar.style.width = `${Math.min(100, (done / target) * 100)}%`;
  }

  async function onMove(uci) {
    if (!s.active || s.busy) return;
    const before = s.chess.fen();
    const played = play(s.chess, uci);
    if (!played) { refresh(); return; }
    sound(played);
    Object.assign(s, { busy: true, lastMove: lastOf(uci) });
    ui.status.textContent = "Checking the move…";
    refresh();
    try {
      const r = await api(`/api/${mode}/${s.id}/move`, { method: "POST", body: { move: uci } });
      progress(r.moves_survived, r.target_moves);
      ui.now.textContent = formatScore(r.played_eval_cp);
      ui.who.textContent = opponentName(r.engine, ui.opponent.value);
      if (r.reply_uci) {
        await delay(REPLY_DELAY_MS);
        const reply = play(s.chess, r.reply_uci);
        if (reply) sound(reply);
        s.lastMove = lastOf(r.reply_uci);
      }
      s.active = r.status === "active";
      ui.status.textContent = s.active
        ? `${r.win_loss < 1 ? "Nothing lost." : `That cost ${Math.round(r.win_loss)} points of winning chances.`} ${text.active}`
        : "";
      if (!s.active) await finish(r, before);
      if (r.reply_uci && r.engine !== "maia") ui.who.title = STAND_IN;
    } catch (error) {
      s.chess = chessAt(before);
      s.lastMove = undefined;
      ui.status.textContent = error.message;
    }
    s.busy = false;
    refresh();
  }

  async function finish(r, before) {
    const passed = r.status === "passed";
    if (!passed && r.best_move_uci) {
      // Show the position where it went wrong, with the better move on it.
      s.chess = chessAt(before);
      s.lastMove = undefined;
      s.shapes = [arrow(r.best_move_uci, "green")];
    }
    ui.feedback.className = `feedback ${passed ? "pass" : "fail"}`;
    ui.feedback.innerHTML = `<p><strong>${passed ? text.pass : "Run over."}</strong> ${escapeHtml(r.detail || "")}</p>`
      + `<p>${r.moves_survived} of ${r.target_moves} moves.</p>`
      + (!passed && r.best_move_san ? `<p>Better was <strong>${escapeHtml(r.best_move_san)}</strong> (green arrow).</p>` : "");
    toggle(false);
    await loadTotals();
  }

  async function loadTotals() {
    const t = await api(`/api/${mode}/summary`);
    ui.badge.textContent = `streak ${t.streak}`;
    ui.badge.classList.toggle("hot", t.streak >= 3);
    ui.totals.innerHTML = [["Runs", t.total], ["Passed", t.passed], ["Streak", t.streak], ["Best streak", t.best_streak]]
      .map(([label, value]) => `<div><span class="label">${label}</span><strong>${value}</strong></div>`).join("");
  }
}
