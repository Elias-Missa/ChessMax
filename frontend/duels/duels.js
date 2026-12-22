// The two guessing duels. One app, mounted twice: Guess the Elo and Guess the
// Eval differ only in the config at the bottom of this file.
/* eslint-disable no-undef */
(function () {
  "use strict";

  const POLL_MS = 1500;
  const START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";

  const TEMPLATE = (cfg) => `
    <section class="du-wrap">
      <div data-el="lobby" class="du-lobby">
        <header class="du-hero">
          <h1>${cfg.title}</h1>
          <p>${cfg.intro}</p>
        </header>
        <div class="du-modes">
          <article class="du-card du-card--main">
            <h2>Find a match</h2>
            <p>Same item, one clock, closest guess wins. A practice bot steps in if nobody is around.</p>
            <button data-act="match" class="du-primary" type="button">Find a match</button>
          </article>
          <article class="du-card">
            <h2>Solo practice</h2>
            <p>Train your eye without an opponent. Doesn’t count as a win or a loss.</p>
            <button data-act="solo" class="du-ghost" type="button">Practise</button>
          </article>
          <article class="du-card">
            <h2>Daily challenge</h2>
            <p>One item a day, the same for everyone, one try.</p>
            <button data-act="daily" class="du-ghost" type="button">Play today’s</button>
          </article>
        </div>
        <div data-el="searching" class="du-searching" hidden role="status">
          <span class="du-spinner" aria-hidden="true"></span> Looking for an opponent…
          <button data-act="cancel" class="du-ghost" type="button">Cancel</button>
        </div>
        <p data-el="error" class="du-error" role="alert" hidden></p>
        <div class="du-boards">
          <section class="du-card">
            <h2>Your record</h2>
            <dl data-el="record" class="du-record"></dl>
          </section>
          <section class="du-card">
            <h2>Recent rounds</h2>
            <ol data-el="recent" class="du-list"></ol>
          </section>
          <section class="du-card">
            <h2>Today’s leaderboard</h2>
            <ol data-el="leaders" class="du-list"></ol>
          </section>
        </div>
      </div>

      <div data-el="duel" class="du-duel" hidden>
        <div class="du-board-col">
          <div data-el="board" class="du-board cg-wrap"></div>
          <div data-el="replay" class="du-replay" hidden>
            <button data-act="first" type="button" aria-label="First move">⏮</button>
            <button data-act="prev" type="button" aria-label="Previous move">◀</button>
            <button data-act="play" type="button" data-el="play" aria-label="Play or pause">▶</button>
            <button data-act="next" type="button" aria-label="Next move">▶</button>
            <button data-act="last" type="button" aria-label="Last move">⏭</button>
            <span data-el="moveLabel" class="du-move-label">Start</span>
          </div>
          <p data-el="caption" class="du-caption"></p>
        </div>
        <aside class="du-card du-panel">
          <div data-el="versus" class="du-versus"></div>
          <div data-el="timer" class="du-timer" role="timer"></div>
          <div data-el="guessBox">
            <label class="du-guess-label">${cfg.question}
              <output data-el="guessValue" class="du-guess-value"></output>
              <input data-el="slider" type="range" min="${cfg.min}" max="${cfg.max}" step="${cfg.step}" />
            </label>
            <div class="du-scale"><span>${cfg.format(cfg.min)}</span><span>${cfg.format((cfg.min + cfg.max) / 2)}</span><span>${cfg.format(cfg.max)}</span></div>
            <button data-act="lock" data-el="lock" class="du-primary" type="button">Lock in guess</button>
            <p data-el="waiting" class="du-waiting" hidden></p>
          </div>
          <div data-el="result" class="du-result" hidden aria-live="polite">
            <h2 data-el="outcome"></h2>
            <p>${cfg.answerLabel} <strong data-el="truth"></strong></p>
            <p data-el="line" class="du-caption" hidden></p>
            <div data-el="scores" class="du-scores"></div>
            <button data-act="again" class="du-primary" type="button">Back to the lobby</button>
          </div>
        </aside>
      </div>
    </section>`;

  function mount(cfg) {
    const root = document.getElementById(cfg.root);
    if (!root) return () => {};
    root.innerHTML = TEMPLATE(cfg);
    const el = {};
    root.querySelectorAll("[data-el]").forEach((node) => { el[node.dataset.el] = node; });

    let state = "lobby"; // lobby | searching | guessing | locked | result
    let visible = false;
    let duel = null;
    let deadline = 0; // performance.now() at which the clock runs out
    let ground = null;
    let frames = [];
    let frame = 0;
    let timers = {};

    const later = (name, fn, ms) => { clearTimeout(timers[name]); timers[name] = setTimeout(fn, ms); };
    const stop = (...names) => names.forEach((name) => { clearTimeout(timers[name]); delete timers[name]; });
    const show = (node, on) => { node.hidden = !on; };

    async function call(path, body) {
      const options = { credentials: "same-origin" };
      if (body !== undefined) {
        options.method = "POST";
        options.headers = { "Content-Type": "application/json" };
        options.body = JSON.stringify(body);
      }
      const response = await fetch(`/api/${cfg.key}${path}`, options);
      const data = await response.json().catch(() => ({}));
      if (!response.ok) {
        const detail = typeof data.detail === "string" ? data.detail : "Something went wrong. Try again.";
        throw Object.assign(new Error(detail), { status: response.status });
      }
      return data;
    }

    // ── Lobby ──────────────────────────────────────────────────────────────
    function lobby(message) {
      state = "lobby";
      duel = null;
      stop("poll", "tick", "autoplay");
      show(el.lobby, true);
      show(el.duel, false);
      show(el.searching, false);
      show(el.error, Boolean(message));
      el.error.textContent = message || "";
      refresh();
    }

    function item(cells, className) {
      const li = document.createElement("li");
      if (className) li.className = className;
      cells.forEach((text) => {
        const span = document.createElement("span");
        span.textContent = text;
        li.append(span);
      });
      return li;
    }

    async function refresh() {
      try {
        const [stats, daily] = await Promise.all([call("/stats"), call("/daily")]);
        const facts = [
          ["Against people", stats.played ? `${stats.wins}W ${stats.draws}D ${stats.losses}L` : "No games yet"],
          ["Against the bot", stats.bots.played ? `${stats.bots.wins}W ${stats.bots.draws}D ${stats.bots.losses}L` : "No games yet"],
          ["Average miss", stats.average_error == null ? "—" : cfg.formatError(stats.average_error)],
        ];
        el.record.replaceChildren(...facts.flatMap(([term, value]) => {
          const dt = document.createElement("dt");
          const dd = document.createElement("dd");
          dt.textContent = term;
          dd.textContent = value;
          return [dt, dd];
        }));
        el.recent.replaceChildren(...(stats.recent.length ? stats.recent.map((round) => item([
          round.mode === "duel" ? `${{ win: "Won", loss: "Lost", draw: "Drew" }[round.outcome]} vs ${round.is_bot ? "bot" : "player"}` : round.mode === "solo" ? "Solo" : "Daily",
          round.guess == null ? "No guess" : `${cfg.format(round.guess)} (was ${cfg.format(round.truth)})`,
          `${round.points} pts`,
        ], round.outcome ? `is-${round.outcome}` : "")) : [item(["Play a round and it shows up here."])]));
        el.leaders.replaceChildren(...(daily.leaderboard.length ? daily.leaderboard.map((row) => item([
          `${row.rank}. ${row.name}`, `off by ${cfg.formatError(row.error)}`, `${row.seconds}s`,
        ], row.you ? "is-you" : "")) : [item(["Nobody has played today’s yet."])]));
        root.querySelector('[data-act="daily"]').textContent = daily.played ? "See your result" : "Play today’s";
      } catch (_) { /* the lobby still works without its numbers */ }
    }

    function search() {
      state = "searching";
      show(el.searching, true);
      show(el.error, false);
      const poll = async () => {
        if (state !== "searching") return;
        try {
          const data = await call("/match", {});
          if (state !== "searching") return;
          if (data.status === "matched") { open(data.duel); return; }
        } catch (error) {
          if (error.status) { lobby(error.message); return; }
          /* offline for a moment: keep trying */
        }
        later("poll", poll, POLL_MS);
      };
      poll();
    }

    async function cancel() {
      lobby();
      await call("/leave", {}).catch(() => {});
    }

    async function start(path) {
      try { open((await call(path, {})).duel); } catch (error) { lobby(error.message); }
    }

    // ── Board ──────────────────────────────────────────────────────────────
    function buildFrames(sans) {
      const game = new Chess();
      const out = [{ fen: START_FEN, label: "Start" }];
      for (const san of sans) {
        const move = game.move(san);
        if (!move) break;
        const number = Math.ceil(out.length / 2);
        out.push({
          fen: game.fen(), from: move.from, to: move.to, san: move.san,
          label: `${number}${move.color === "w" ? "." : "…"} ${move.san}`,
        });
      }
      return out;
    }

    function render(index, sound) {
      frame = Math.max(0, Math.min(frames.length - 1, index));
      const at = frames[frame];
      if (!ground) {
        ground = Chessground(el.board, { viewOnly: true, coordinates: true, animation: { enabled: true, duration: 180 } });
      }
      ground.set({ fen: at.fen, lastMove: at.from ? [at.from, at.to] : undefined });
      el.moveLabel.textContent = frame ? `${at.label} (${frame}/${frames.length - 1})` : "Start";
      if (sound && at.san && window.LichessAudio) window.LichessAudio.playMove({ san: at.san });
    }

    function autoplay(on) {
      stop("autoplay");
      el.play.textContent = on ? "❚❚" : "▶";
      if (!on) return;
      if (frame >= frames.length - 1) render(0);
      const step = () => {
        if (frame >= frames.length - 1) { autoplay(false); return; }
        render(frame + 1, true);
        later("autoplay", step, 850);
      };
      later("autoplay", step, 850);
    }

    // ── Duel ───────────────────────────────────────────────────────────────
    function open(next) {
      duel = next;
      show(el.lobby, false);
      show(el.duel, true);
      show(el.searching, false);
      const rival = duel.opponent;
      el.versus.textContent = rival ? `You vs ${rival}` : duel.mode === "daily" ? "Daily challenge" : "Solo practice";
      frames = duel.moves ? buildFrames(duel.moves) : [{ fen: duel.fen, label: "" }];
      show(el.replay, Boolean(duel.moves));
      el.caption.textContent = cfg.caption(duel);
      render(0);
      if (duel.status === "done") { result(duel); return; }

      show(el.guessBox, true);
      show(el.result, false);
      show(el.timer, true);
      deadline = performance.now() + duel.seconds_left * 1000;
      el.slider.value = duel.your_guess ?? cfg.start;
      showGuess();
      if (duel.your_guess != null) locked(duel.your_guess);
      else {
        state = "guessing";
        el.slider.disabled = false;
        show(el.lock, true);
        show(el.waiting, false);
      }
      tick();
      if (duel.moves) autoplay(true);
    }

    function showGuess() {
      const text = cfg.format(Number(el.slider.value));
      el.guessValue.textContent = text;
      el.slider.setAttribute("aria-valuetext", text);
    }

    function locked(guess) {
      state = "locked";
      el.slider.disabled = true;
      show(el.lock, false);
      show(el.waiting, true);
      el.waiting.textContent = duel.opponent
        ? `Locked in ${cfg.format(guess)}. Waiting for your opponent…`
        : `Locked in ${cfg.format(guess)}.`;
      poll();
    }

    function tick() {
      stop("tick");
      if (state !== "guessing" && state !== "locked") return;
      const left = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
      el.timer.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
      el.timer.classList.toggle("is-low", left <= 15);
      // Lock in just before the server's deadline, or the guess arrives late.
      if (state === "guessing" && deadline - performance.now() < 700) { lock(); return; }
      later("tick", tick, 200);
    }

    async function lock() {
      if (state !== "guessing") return;
      const guess = Number(el.slider.value);
      const mine = duel.duel_id;
      locked(guess);
      try {
        const next = await call("/guess", { duel_id: mine, guess });
        if (duel && duel.duel_id === mine && next.status === "done") result(next);
      } catch (error) {
        if (!duel || duel.duel_id !== mine || error.status === 409) return;
        // Not saved. Let them try again while there is still time.
        state = "guessing";
        stop("poll");
        el.slider.disabled = false;
        show(el.lock, true);
        el.waiting.textContent = "That guess didn’t reach the server. Try again.";
        later("tick", tick, 1000);
      }
    }

    function poll() {
      const mine = duel.duel_id;
      later("poll", async () => {
        if (!duel || duel.duel_id !== mine || state !== "locked") return;
        try {
          const next = await call(`/duel/${mine}`);
          if (duel && duel.duel_id === mine && next.status === "done") { result(next); return; }
        } catch (_) { /* keep polling */ }
        if (duel && duel.duel_id === mine) poll();
      }, POLL_MS);
    }

    function result(done) {
      state = "result";
      duel = done;
      stop("tick", "poll");
      show(el.guessBox, false);
      show(el.timer, false);
      show(el.result, true);
      const missed = done.your_guess == null;
      el.outcome.textContent = done.outcome
        ? { win: "You win", loss: "You lost", draw: "Draw" }[done.outcome]
        : missed ? "Out of time" : done.error === 0 ? "Exactly right" : `Off by ${cfg.formatError(done.error)}`;
      el.outcome.dataset.outcome = done.outcome || "";
      el.truth.textContent = cfg.format(done.truth);
      show(el.line, Boolean(done.best_line));
      el.line.textContent = done.best_line ? `Best line: ${done.best_line}` : "";
      const rows = [["You", done.your_guess, done.your_points]];
      if (done.opponent) rows.push([done.opponent, done.opponent_guess, done.opponent_points]);
      el.scores.replaceChildren(...rows.map(([name, guess, pts]) => {
        const div = document.createElement("div");
        [["b", name], ["span", guess == null ? "No guess" : cfg.format(guess)], ["em", `${pts} pts`]].forEach(([tag, text]) => {
          const node = document.createElement(tag);
          node.textContent = text;
          div.append(node);
        });
        return div;
      }));
    }

    // ── Wiring ─────────────────────────────────────────────────────────────
    const jump = (index, sound) => { autoplay(false); render(index, sound); };
    const actions = {
      match: search, cancel, lock, again: () => lobby(),
      solo: () => start("/solo"), daily: () => start("/daily"),
      first: () => jump(0), prev: () => jump(frame - 1),
      next: () => jump(frame + 1, true), last: () => jump(frames.length - 1, true),
      play: () => autoplay(!timers.autoplay),
    };
    root.addEventListener("click", (event) => {
      const button = event.target.closest("[data-act]");
      if (button) actions[button.dataset.act]();
    });
    el.slider.addEventListener("input", showGuess);

    return async function setActive(on) {
      if (on === visible) return;
      visible = on;
      if (!on) {
        // The clock keeps running while the tab is hidden, on both sides: only
        // the replay and an unanswered search stop.
        if (state === "searching") cancel();
        else if (duel && duel.moves) autoplay(false);
        return;
      }
      if (duel) {
        // The board may have been laid out while hidden, with no size.
        requestAnimationFrame(() => { if (ground) ground.redrawAll(); });
        return;
      }
      lobby();
      const { duel: running } = await call("/active").catch(() => ({ duel: null }));
      if (running && visible && state === "lobby") open(running);
    };
  }

  const signed = (cp) => {
    const pawns = Math.round(cp) / 100;
    return pawns === 0 ? "0.00" : `${pawns > 0 ? "+" : "−"}${Math.abs(pawns).toFixed(2)}`;
  };

  window.__eloSetActive = mount({
    key: "elo", root: "elo-root",
    title: "Guess the Elo",
    intro: "Watch a game played by a human-like engine at a hidden rating. You have two minutes to say how strong it is.",
    question: "What rating is this game?",
    answerLabel: "Actual rating:",
    min: 600, max: 2600, step: 25, start: 1500,
    format: (value) => String(Math.round(value)),
    formatError: (value) => `${Math.round(value)} points`,
    caption: () => "Both sides play at the same rating.",
  });

  window.__evalSetActive = mount({
    key: "eval", root: "eval-root",
    title: "Guess the Eval",
    intro: "One position, one minute. Say how Stockfish scores it, in pawns: plus means White is better, minus means Black is.",
    question: "What is the evaluation?",
    answerLabel: "Stockfish says:",
    min: -1000, max: 1000, step: 10, start: 0,
    format: signed,
    formatError: (value) => `${(value / 100).toFixed(2)} pawns`,
    caption: (duel) => `${duel.fen.split(" ")[1] === "w" ? "White" : "Black"} to move`,
  });
})();
