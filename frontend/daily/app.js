// Daily check-in — five timed phases, a monthly calendar, and the repertoire
// drill that is phase one.
//
// The tab is a **conductor**. Four of its five phases hand off to modes that
// already exist (`/puzzles`, `/training/endgame`, `/training/mistakes`,
// `/game-review`), so the only thing that has to survive leaving this tab is
// the clock — which is why the HUD is appended to <body> rather than living
// inside `#daily-root`, and why the tick loop runs whether or not this app is
// the active one.
//
// Three things are load-bearing and easy to break:
//
//   * **The clock only counts a visible tab.** Ticking on a hidden tab turns
//     "left it open overnight" into eight hours of practice; the server caps
//     each heartbeat for the same reason.
//   * **Time is flushed, not inferred.** The client owns the second-by-second
//     count and posts deltas; the server never guesses from timestamps, so a
//     closed laptop costs the seconds it was closed for and nothing more.
//   * **The review phase's game is picked once** and stored on the phase row.
//     Re-entering the phase must reopen the same game, or "one loss, reviewed"
//     becomes a slot machine.
/* eslint-disable no-undef */
(function () {
  "use strict";

  const $ = (id) => document.getElementById(id);

  const { api, choosePromotion, dests, escapeHtml, isPromotion, moveBox, play, sanLine, sanText } = window.ChessMax;
  const post = (path, body) => api(path, { method: "POST", body });

  function setText(id, text) {
    const el = $(id);
    if (el) el.textContent = text;
  }

  // ── Time ──────────────────────────────────────────────────────────────── //

  const FLUSH_MS = 15000;
  const PAUSED = "chessmax.daily.paused";
  const RING_CIRCUMFERENCE = 2 * Math.PI * 52;
  const MONTHS = [
    "January", "February", "March", "April", "May", "June",
    "July", "August", "September", "October", "November", "December",
  ];
  const WEEKDAYS = ["Sun", "Mon", "Tue", "Wed", "Thu", "Fri", "Sat"];

  // The player's day, not the server's — only the browser knows the timezone.
  function localDay(date) {
    const d = date || new Date();
    const pad = (n) => String(n).padStart(2, "0");
    return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  }

  function fmtClock(seconds) {
    const s = Math.max(0, Math.round(seconds || 0));
    return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
  }

  function fmtMinutes(seconds) {
    const m = Math.round((seconds || 0) / 60);
    return m < 1 ? "under a minute" : `${m} min`;
  }

  function parseDay(day) {
    const [y, m, d] = String(day).split("-").map(Number);
    return new Date(y, (m || 1) - 1, d || 1);
  }

  // ── State ─────────────────────────────────────────────────────────────── //

  const state = {
    booted: false,
    active: false,
    path: "/daily",
    view: "home",
    day: localDay(),
    session: null,
    month: null,
    calendar: null,
    selectedDay: null,
  };

  // One clock, one phase. `pending` is what this client has counted and not yet
  // posted; `base` is what the server last confirmed.
  const clock = {
    phase: null,
    base: 0,
    target: 300,
    pending: 0,
    running: false,
    lastFlush: 0,
  };

  const drill = {
    loaded: false,
    cards: [],
    index: 0,
    current: null,
    answered: false,
    revealed: false,
    cg: null,
    repertoire: null,
  };

  function phaseByKey(key) {
    const phases = (state.session && state.session.phases) || [];
    return phases.find((p) => p.key === key) || null;
  }

  // ── Session ───────────────────────────────────────────────────────────── //

  async function loadToday() {
    state.day = localDay();
    const data = await api(`/api/daily/today?day=${state.day}`);
    applySession(data);
    return data;
  }

  function applySession(data) {
    if (!data) return;
    state.session = data;
    const active = data.active_phase ? phaseByKey(data.active_phase) : null;
    if (active) {
      // Adopt the server's count, but for the phase already on this clock never
      // go below what has been shown — a flush in flight must not make the
      // number jump backwards.
      const resuming = clock.phase === active.key;
      clock.phase = active.key;
      clock.base = resuming
        ? Math.max(clock.base, active.seconds_spent || 0)
        : active.seconds_spent || 0;
      clock.target = active.target_seconds || 300;
      if (!resuming) clock.pending = 0;
    } else if (clock.phase && !data.active_phase) {
      clock.phase = null;
      clock.pending = 0;
      clock.base = 0;
      clock.running = false;
    }
    renderHome();
    renderHud();
  }

  async function startPhase(key) {
    await flush();
    const data = await api(`/api/daily/phase/${key}/start`, {
      method: "POST",
      body: { day: state.day },
    });
    clock.phase = key;
    clock.pending = 0;
    clock.base = (phaseOf(data, key) || {}).seconds_spent || 0;
    clock.target = (phaseOf(data, key) || {}).target_seconds || 300;
    clock.running = true;
    clock.lastFlush = Date.now();
    rememberPause();
    applySession(data);
    goToPhase(key);
  }

  function phaseOf(data, key) {
    return ((data && data.phases) || []).find((p) => p.key === key) || null;
  }

  async function finishPhase(key, status) {
    const seconds = clock.phase === key ? clock.pending : 0;
    clock.pending -= seconds;
    let data;
    try {
      data = await post(`/api/daily/phase/${key}/finish`, { day: state.day, seconds, status: status || "done" });
    } catch (error) {
      // Too early to count: the server kept these seconds, and the clock goes on.
      if (clock.phase === key) {
        if (error.status === 409) clock.base += seconds;
        else clock.pending += seconds;
      }
      throw error;
    }
    clock.phase = null;
    clock.running = false;
    clock.base = 0;
    applySession(data);
    void refreshCalendar();
    return data;
  }

  async function reopenPhase(key) {
    const data = await api(`/api/daily/phase/${key}/reopen`, {
      method: "POST",
      body: { day: state.day },
    });
    applySession(data);
    void refreshCalendar();
  }

  async function flush() {
    if (!clock.phase || clock.pending <= 0) return;
    const seconds = clock.pending;
    const phase = clock.phase;
    clock.pending = 0;
    clock.lastFlush = Date.now();
    try {
      const res = await api(`/api/daily/phase/${phase}/heartbeat`, {
        method: "POST",
        body: { day: state.day, seconds },
      });
      if (res && clock.phase === phase) clock.base = res.seconds_spent || clock.base;
    } catch (_) {
      // Put the seconds back so a dropped request is not lost time.
      if (clock.phase === phase) clock.pending += seconds;
    }
  }

  // ── Handing off to the mode a phase belongs to ────────────────────────── //

  async function goToPhase(key) {
    const phase = phaseByKey(key);
    if (!phase) return;
    if (key === "openings") {
      navigate("/daily/repertoire");
      return;
    }
    if (key === "review" && phase.payload && phase.payload.game_id) {
      void window.ChessMax.openReview(phase.payload.game_id, phase.payload.ply || 1);
      return;
    }
    navigate(phase.route);
  }

  function navigate(path) {
    if (window.__shellNavigate) window.__shellNavigate(path);
    else window.location.href = path;
  }

  // ── The HUD ───────────────────────────────────────────────────────────── //

  let hud = null;

  function buildHud() {
    if (hud) return hud;
    const el = document.createElement("div");
    el.id = "daily-hud";
    el.className = "dy-hud hidden";
    el.innerHTML = `
      <button type="button" class="dy-hud-open" id="dyHudOpen" title="Back to the check-in">
        <svg class="dy-hud-ring" viewBox="0 0 44 44" aria-hidden="true">
          <circle class="dy-hud-track" cx="22" cy="22" r="18" />
          <circle class="dy-hud-fill" id="dyHudFill" cx="22" cy="22" r="18" />
        </svg>
        <span class="dy-hud-step" id="dyHudStep">1/5</span>
      </button>
      <div class="dy-hud-body">
        <strong class="dy-hud-title" id="dyHudTitle">—</strong>
        <span class="dy-hud-time" id="dyHudTime">0:00</span>
      </div>
      <div class="dy-hud-actions">
        <button type="button" class="dy-hud-btn" id="dyHudPause" title="Pause the clock">Pause</button>
        <button type="button" class="dy-hud-btn dy-hud-btn--go" id="dyHudDone">Done →</button>
      </div>`;
    document.body.appendChild(el);
    $("dyHudOpen").addEventListener("click", () => navigate("/daily"));
    $("dyHudPause").addEventListener("click", togglePause);
    $("dyHudDone").addEventListener("click", onHudDone);
    hud = el;
    return el;
  }

  /** A paused clock stays paused through a reload. */
  function rememberPause() {
    try {
      if (clock.running) localStorage.removeItem(PAUSED);
      else localStorage.setItem(PAUSED, `${state.day} ${clock.phase}`);
    } catch (_) { /* private mode: it starts running again, as before */ }
  }

  function wasPaused() {
    try { return localStorage.getItem(PAUSED) === `${state.day} ${clock.phase}`; } catch (_) { return false; }
  }

  function togglePause() {
    clock.running = !clock.running;
    rememberPause();
    if (!clock.running) void flush();
    renderHud();
  }

  async function onHudDone() {
    const key = clock.phase;
    if (!key) return;
    let data;
    try {
      data = await finishPhase(key, "done");
    } catch (error) {
      $("dyHudTitle").textContent = error.message;
      clock.message = Date.now() + 5000;
      return;
    }
    const next = (data.phases || []).find((p) => p.status === "pending");
    if (next) await startPhase(next.key);
    else navigate("/daily");
  }

  function renderHud() {
    const el = buildHud();
    const phase = clock.phase ? phaseByKey(clock.phase) : null;
    // On the check-in page the phase cards already carry the clock; a second
    // copy floating over them is just noise.
    const onHome = state.active && state.view === "home";
    const show = Boolean(phase) && !onHome;
    el.classList.toggle("hidden", !show);
    if (!show || !phase) return;

    const index = ((state.session && state.session.phases) || []).findIndex(
      (p) => p.key === phase.key,
    );
    const total = (state.session && state.session.phases_total) || 5;
    const seconds = clock.base + clock.pending;
    const pct = Math.max(0, Math.min(1, seconds / (clock.target || 300)));
    const ring = 2 * Math.PI * 18;
    $("dyHudStep").textContent = `${index + 1}/${total}`;
    if (!(clock.message > Date.now())) $("dyHudTitle").textContent = phase.title;
    $("dyHudTime").textContent = `${fmtClock(seconds)} / ${fmtClock(clock.target)}`;
    const fill = $("dyHudFill");
    fill.style.strokeDasharray = `${ring}`;
    fill.style.strokeDashoffset = `${ring * (1 - pct)}`;
    el.classList.toggle("is-full", seconds >= clock.target);
    el.classList.toggle("is-paused", !clock.running);
    $("dyHudPause").textContent = clock.running ? "Pause" : "Resume";
  }

  function tick() {
    if (clock.phase && clock.running && document.visibilityState === "visible") {
      clock.pending += 1;
      renderHud();
      if (state.active && state.view === "home") renderPhases();
      if (Date.now() - clock.lastFlush >= FLUSH_MS) void flush();
    }
  }

  // ── Check-in home ─────────────────────────────────────────────────────── //

  function renderHome() {
    if (!state.session) return;
    const s = state.session;
    const d = parseDay(s.day);
    $("dyDate").textContent = `${WEEKDAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}`;
    $("dyRingDone").textContent = String(s.phases_done);
    const fill = $("dyRingFill");
    fill.style.strokeDasharray = `${RING_CIRCUMFERENCE}`;
    fill.style.strokeDashoffset = `${RING_CIRCUMFERENCE * (1 - s.phases_done / s.phases_total)}`;
    const streak = s.streak || { current: 0, best: 0, total_days: 0 };
    $("dyStreak").textContent = String(streak.current);
    $("dyBest").textContent = String(streak.best);
    $("dyTotalDays").textContent = String(streak.total_days);
    $("dyRingTotal").textContent = `of ${s.phases_total} done`;
    $("dyFree").textContent = streak.free_day_left
      ? "You can miss one day a week without losing the streak. This week’s is unused."
      : "This week’s free day is used. The next one comes on Monday.";
    renderPlan();

    const primary = $("dyPrimary");
    if (s.complete) {
      primary.textContent = "Done for today";
      primary.disabled = true;
      $("dySub").textContent =
        `${s.phases_total === 1 ? "Your phase" : `All ${s.phases_total} phases`} in ${fmtMinutes(s.seconds_total)}. Come back tomorrow.`;
      $("dyHeroNote").textContent = streak.current
        ? `${streak.current}-day streak.`
        : "";
    } else {
      const next = s.phases.find((p) => p.status === "active")
        || s.phases.find((p) => p.status === "pending");
      primary.disabled = !next;
      primary.textContent = !next
        ? "Nothing left"
        : s.phases_done || s.seconds_total
          ? `Continue — ${next.title}`
          : "Start check-in";
      primary.dataset.phase = next ? next.key : "";
      $("dySub").textContent = `${s.phases_total} ${s.phases_total === 1 ? "phase" : "phases"}, about ${s.minutes} minutes. Stay as long as you like.`;
      $("dyHeroNote").textContent = s.seconds_total
        ? `${fmtMinutes(s.seconds_total)} logged today.`
        : "";
    }
    renderPhases();
  }

  const PHASE_STATUS_LABEL = {
    pending: "Not started",
    active: "In progress",
    done: "Done",
    skipped: "Skipped",
  };

  function renderPhases() {
    const list = $("dyPhases");
    if (!list || !state.session) return;
    const phases = state.session.phases || [];
    list.innerHTML = phases
      .map((phase, i) => {
        const live = clock.phase === phase.key;
        const seconds = live ? clock.base + clock.pending : phase.seconds_spent;
        const pct = Math.max(0, Math.min(1, seconds / (phase.target_seconds || 300)));
        const status = phase.status === "active" && !live ? "pending" : phase.status;
        return `
        <li class="dy-phase is-${escapeHtml(status)}${live ? " is-live" : ""}" data-phase="${escapeHtml(phase.key)}">
          <span class="dy-phase-num">${i + 1}</span>
          <div class="dy-phase-main">
            <h3>${escapeHtml(phase.title)}</h3>
            <p>${escapeHtml(phase.blurb)}</p>
            ${phaseNote(phase)}
            <div class="dy-phase-bar"><i style="transform: scaleX(${pct.toFixed(3)})"></i></div>
          </div>
          <div class="dy-phase-side">
            <span class="dy-phase-time">${fmtClock(seconds)}<small> / ${fmtClock(phase.target_seconds || 300)}</small></span>
            <span class="dy-phase-status">${escapeHtml(PHASE_STATUS_LABEL[status] || status)}</span>
            <div class="dy-phase-actions">${phaseActions(phase, live)}</div>
          </div>
        </li>`;
      })
      .join("");
  }

  function phaseNote(phase) {
    if (phase.key !== "review" || !phase.payload) return "";
    const p = phase.payload;
    const white = escapeHtml(p.white_name || "White");
    const black = escapeHtml(p.black_name || "Black");
    const at = p.ply ? ` · opens at ${escapeHtml(p.san || "the miss")}` : "";
    const opening = p.opening ? ` · ${escapeHtml(p.opening)}` : "";
    return `<p class="dy-phase-pick">${white} vs ${black}${opening}${at}</p>`;
  }

  function phaseActions(phase, live) {
    const button = (act, text, go) => `<button type="button" class="dy-mini${go ? " dy-mini--go" : ""}" data-act="${act}">${text}</button>`;
    if (live) return button("start", "Continue", true) + button("done", phase.status === "done" ? "Stop" : "Mark done");
    if (phase.status === "done") return button("start", "Practise more") + button("reopen", "Undo");
    if (phase.status === "skipped") return button("start", "Start", true);
    return button("start", "Start", true) + button("skip", "Skip");
  }

  // ── What the check-in is made of ──────────────────────────────────────── //

  function renderPlan() {
    const s = state.session;
    const chosen = new Set(s.phases.map((p) => p.key));
    $("dyPlanPhases").innerHTML = s.all_phases.map((p) => `<label>
      <input type="checkbox" name="phase" value="${p.key}"${chosen.has(p.key) ? " checked" : ""} />
      ${escapeHtml(p.title)}</label>`).join("");
    for (const radio of $("dyPlan").querySelectorAll("[name=minutes]")) {
      radio.checked = Number(radio.value) === s.minutes;
    }
  }

  async function onPlanChange() {
    const form = new FormData($("dyPlan"));
    const phases = form.getAll("phase");
    const note = $("dyPlanNote");
    if (!phases.length) { note.textContent = "Keep at least one phase."; renderPlan(); return; }
    note.textContent = "";
    try {
      await flush();
      applySession(await api("/api/daily/plan", {
        method: "PUT", body: { day: state.day, phases, minutes: Number(form.get("minutes")) },
      }));
      void refreshCalendar();
    } catch (error) {
      note.textContent = error.message;
    }
  }

  async function onPhaseClick(event) {
    const button = event.target.closest("button[data-act]");
    if (!button) return;
    const key = button.closest("[data-phase]").dataset.phase;
    const act = button.dataset.act;
    button.disabled = true;
    try {
      if (act === "start") await startPhase(key);
      else if (act === "done") await finishPhase(key, "done");
      else if (act === "skip") await finishPhase(key, "skipped");
      else if (act === "reopen") await reopenPhase(key);
    } catch (err) {
      $("dyHeroNote").textContent = err.message || String(err);
    } finally {
      button.disabled = false;
    }
  }

  // ── Calendar ──────────────────────────────────────────────────────────── //

  function monthOf(day) {
    return String(day).slice(0, 7);
  }

  function shiftMonth(month, delta) {
    const [y, m] = month.split("-").map(Number);
    const d = new Date(y, m - 1 + delta, 1);
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
  }

  async function loadCalendar(month) {
    state.month = month || monthOf(state.day);
    const data = await api(
      `/api/daily/calendar?month=${state.month}&day=${state.day}`,
    );
    state.calendar = data;
    renderCalendar();
  }

  async function refreshCalendar() {
    if (!state.calendar) return;
    try {
      await loadCalendar(state.month);
    } catch (_) {
      /* the calendar is a summary; a failed refresh is not worth a banner */
    }
  }

  function renderCalendar() {
    const grid = $("dyGrid");
    if (!grid || !state.calendar) return;
    const cal = state.calendar;
    const [year, month] = cal.month.split("-").map(Number);
    $("dyMonthLabel").textContent = `${MONTHS[month - 1]} ${year}`;

    const byDay = new Map((cal.days || []).map((d) => [d.day, d]));
    const first = new Date(year, month - 1, 1);
    const daysInMonth = new Date(year, month, 0).getDate();
    // Monday-first: JS gives 0 for Sunday, which would start the week in the
    // wrong column against the weekday header above the grid.
    const lead = (first.getDay() + 6) % 7;
    const cells = [];
    for (let i = 0; i < lead; i += 1) cells.push('<span class="dy-day is-blank"></span>');
    for (let day = 1; day <= daysInMonth; day += 1) {
      const iso = `${year}-${String(month).padStart(2, "0")}-${String(day).padStart(2, "0")}`;
      cells.push(dayCell(iso, day, byDay.get(iso)));
    }
    while (cells.length % 7) cells.push('<span class="dy-day is-blank"></span>');
    grid.innerHTML = cells.join("");
  }

  function dayCell(iso, day, record) {
    const forgiven = ((state.session && state.session.streak && state.session.streak.forgiven_days) || []).includes(iso);
    const done = record ? record.phases_done : 0;
    const total = record ? record.phases_total : 5;
    const classes = ["dy-day"];
    if (iso === state.day) classes.push("is-today");
    if (iso > state.day) classes.push("is-future");
    if (done >= total) classes.push("is-full");
    else if (done > 0) classes.push("is-part");
    if (iso === state.selectedDay) classes.push("is-selected");
    if (forgiven) classes.push("is-free");
    const dots = Array.from({ length: total }, (_, i) =>
      `<i class="${i < done ? "on" : ""}"></i>`,
    ).join("");
    return `<button type="button" class="${classes.join(" ")}" data-day="${iso}">
      <span class="dy-day-num">${day}</span>
      <span class="dy-day-dots">${dots}</span>
    </button>`;
  }

  function onCalendarClick(event) {
    describeDay(event);
    renderCalendar();
  }

  function describeDay(event) {
    const cell = event.target.closest("button[data-day]");
    if (!cell) return;
    state.selectedDay = cell.dataset.day;
    const record = ((state.calendar && state.calendar.days) || []).find(
      (d) => d.day === state.selectedDay,
    );
    const d = parseDay(state.selectedDay);
    const label = `${WEEKDAYS[d.getDay()]} ${d.getDate()} ${MONTHS[d.getMonth()]}`;
    if (!record) {
      $("dyCalDetail").textContent =
        state.selectedDay > state.day
          ? `${label}: still to come.`
          : cell.classList.contains("is-free")
            ? `${label}: your free day that week. The streak went on.`
            : `${label}: nothing logged.`;
      return;
    }
    const titles = (record.done_phases || [])
      .map((key) => {
        const phase = ((state.calendar && state.calendar.phases) || []).find(
          (p) => p.key === key,
        );
        return phase ? phase.title : key;
      })
      // Phase titles contain commas of their own ("One loss, reviewed"), so a
      // comma-joined list reads as one long run-on.
      .join(" · ");
    $("dyCalDetail").textContent =
      `${label}: ${record.phases_done} of ${record.phases_total}, ` +
      `${fmtMinutes(record.seconds_total)}${titles ? `. ${titles}` : "."}`;
  }

  // ── Repertoire: the drill ─────────────────────────────────────────────── //

  function setRepView(name) {
    const view = ["drill", "build", "tree", "lines", "opponent"].includes(name) ? name : "drill";
    $("dyDrill").classList.toggle("hidden", view !== "drill");
    $("dyBuild").classList.toggle("hidden", view !== "build");
    $("dyTree").classList.toggle("hidden", view !== "tree");
    $("dyLinesView").classList.toggle("hidden", view !== "lines");
    $("dyOpponent").classList.toggle("hidden", view !== "opponent");
    document.querySelectorAll("#daily-repertoire [data-rep]").forEach((btn) => {
      const on = btn.dataset.rep === view;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-selected", on ? "true" : "false");
    });
    if (view === "build" && !build.data) { void loadBuild(true); void loadPrep(); }
    // The book is rebuilt on every entry, not cached: it is edited in the
    // Build tab next door, so anything rendered once at load is stale by the
    // time the user comes back to look at it.
    if (view === "lines") void loadBook().then(renderBook);
    // Rebuilt on every entry for the same reason the book pane is: the tree is
    // edited in the Build tab next door.
    if (view === "tree") void loadTree(true);
    // Chessground measured a hidden container; both boards need a nudge.
    if (view !== "lines") window.dispatchEvent(new Event("resize"));
  }

  async function loadDrill(force) {
    if (drill.loaded && !force) return;
    drill.loaded = true;
    const [queue, repertoire] = await Promise.all([
      api("/api/repertoire/drill?limit=40"),
      api("/api/repertoire"),
    ]);
    drill.cards = queue.cards || [];
    drill.repertoire = repertoire;
    drill.index = 0;
    renderRepCounts(queue, repertoire);
    void renderLines(repertoire);
    if (!drill.cards.length) {
      $("dyRepEmpty").classList.remove("hidden");
      $("dyRepContent").classList.add("hidden");
      $("dyRepEmptyText").textContent =
        queue.reason || repertoire.reason || "Nothing to drill yet.";
      return;
    }
    $("dyRepEmpty").classList.add("hidden");
    $("dyRepContent").classList.remove("hidden");
    showCard(0);
  }

  function renderRepCounts(queue, repertoire) {
    const counts = (queue && queue.counts) || {};
    const parts = [];
    if (counts.fix) parts.push(`<span class="dy-chip dy-chip--fix">${counts.fix} to fix</span>`);
    if (counts.gap) parts.push(`<span class="dy-chip dy-chip--gap">${counts.gap} undecided</span>`);
    if (counts.book) parts.push(`<span class="dy-chip">${counts.book} from your book</span>`);
    if (counts.keep) parts.push(`<span class="dy-chip">${counts.keep} to reinforce</span>`);
    if (repertoire && repertoire.games) {
      parts.push(`<span class="dy-chip dy-chip--muted">from ${repertoire.games} games</span>`);
    }
    $("dyRepCounts").innerHTML = parts.join("");
  }

  const VERDICT_LABEL = { fix: "Fix this", gap: "Undecided", keep: "Your line", book: "Your book" };
  const PROMPT = {
    fix: "Your usual move here costs you. Find the better one.",
    gap: "You have played several different moves here. Play the one you have decided on.",
    keep: "Your own line. Play it without thinking about it.",
    book: "You chose this move in your book. Play it.",
  };

  function showCard(index) {
    if (index < 0 || index >= drill.cards.length) return;
    drill.index = index;
    drill.current = drill.cards[index];
    drill.answered = false;
    drill.revealed = false;
    const card = drill.current;

    const verdict = $("dyVerdict");
    verdict.textContent = VERDICT_LABEL[card.verdict] || card.verdict;
    verdict.className = `dy-verdict dy-verdict--${card.verdict}`;
    $("dyOpening").textContent = [card.eco, card.opening].filter(Boolean).join(" · ") || "—";
    const side = card.color === "white" ? "White" : "Black";
    $("dyPrompt").textContent = `You are ${side}. What do you play?`;
    // The reason names the move — it is the answer, so it waits until they
    // have committed to one.
    $("dyWhy").textContent = PROMPT[card.verdict] || "";
    $("dyFeedback").classList.add("hidden");
    $("dyFeedback").textContent = "";
    $("dyAltsWrap").classList.add("hidden");
    $("dyNextCard").disabled = true;
    $("dyShow").disabled = false;
    $("dyDrillProgress").textContent =
      `Card ${index + 1} of ${drill.cards.length}`;
    $("dyLineSan").textContent = formatLine(card.line_san);
    $("dyTurn").textContent = `${side} to move · move ${card.fen.split(" ")[5]}`;
    drawBoard(card, { interactive: true, shapes: [] });
  }

  function formatLine(sans) {
    if (!sans || !sans.length) return "From the start.";
    const out = [];
    sans.forEach((san, i) => {
      if (i % 2 === 0) out.push(`${i / 2 + 1}.${san}`);
      else out.push(san);
    });
    return out.join(" ");
  }

  function drawBoard(card, opts) {
    const el = $("dyBoard");
    if (!el || typeof Chessground === "undefined" || typeof Chess === "undefined") return;
    const chess = new Chess();
    if (!chess.load(card.fen)) return;
    const orientation = card.color === "black" ? "black" : "white";
    const config = {
      fen: card.fen,
      orientation,
      turnColor: chess.turn() === "w" ? "white" : "black",
      coordinates: true,
      viewOnly: false,
      animation: { enabled: true, duration: 150 },
      drawable: { enabled: false, visible: true, autoShapes: opts.shapes || [] },
      movable: {
        free: false,
        color: opts.interactive ? orientation : undefined,
        dests: opts.interactive ? dests(chess) : new Map(),
        events: { after: onDrillMove },
      },
    };
    if (drill.cg) drill.cg.set(config);
    else {
      drill.cg = Chessground(el, config);
      moveBox(el.closest(".dy-boardframe"), () => new Chess(drill.current.fen), (uci) => void answerCard(uci));
    }
  }

  /** The move with its promotion piece, or null when the choice was cancelled. */
  async function completeMove(board, fen, from, to, orientation) {
    const chess = new Chess(fen);
    if (!isPromotion(chess, from, to)) return from + to;
    const piece = await choosePromotion(board, {
      color: chess.turn() === "w" ? "white" : "black", square: to, orientation,
    });
    return piece ? from + to + piece : null;
  }

  async function onDrillMove(from, to) {
    const card = drill.current;
    if (!card) return;
    const played = await completeMove($("dyBoard"), card.fen, from, to, card.color);
    if (played) void answerCard(played);
    else drawBoard(card, { interactive: true, shapes: [] });
  }

  async function answerCard(played) {
    const card = drill.current;
    if (!card || drill.answered || drill.revealed) return;
    drill.answered = true;
    let correct = played === card.expected_uci;
    try {
      // More than one move can be right: the book may hold two for one position.
      const result = await post("/api/repertoire/attempt", {
        card_id: card.card_id, fen: card.fen, expected_uci: card.expected_uci,
        played_uci: played, verdict: card.verdict,
      });
      correct = result.correct;
    } catch (_) {
      /* the answer still stands on screen; only the record is lost */
    }
    if (drill.current === card) showResult(correct, played);
  }

  function showResult(correct, playedUci) {
    const card = drill.current;
    const box = $("dyFeedback");
    box.classList.remove("hidden");
    box.className = `dy-feedback ${correct ? "is-right" : "is-wrong"}`;
    const expected = escapeHtml(card.expected_san || card.expected_uci);
    if (correct) {
      const san = escapeHtml((playedUci && sanFor(card.fen, playedUci)) || card.expected_san);
      box.innerHTML = `Yes, <strong>${san}</strong>. ${escapeHtml(card.reason)}`;
    } else {
      const played = escapeHtml(sanFor(card.fen, playedUci) || playedUci);
      box.innerHTML =
        `<strong>${played}</strong> is not the move here. ` +
        `Play <strong>${expected}</strong>. ${escapeHtml(card.reason)}`;
    }
    renderAlternatives(card);
    $("dyNextCard").disabled = false;
    drawBoard(card, {
      interactive: false,
      shapes: [
        { orig: card.expected_uci.slice(0, 2), dest: card.expected_uci.slice(2, 4), brush: "green" },
      ].concat(
        correct || !playedUci
          ? []
          : [{ orig: playedUci.slice(0, 2), dest: playedUci.slice(2, 4), brush: "red" }],
      ),
    });
  }

  function sanFor(fen, uci) {
    const move = play(new Chess(fen), uci);
    return move ? move.san : null;
  }

  function renderAlternatives(card) {
    const alts = (card.alternatives || []).filter((a) => a.games > 0);
    if (!alts.length) return;
    $("dyAltsWrap").classList.remove("hidden");
    $("dyAlts").innerHTML = alts
      .map((alt) => {
        const score = alt.score_pct == null ? "—" : `${Math.round(alt.score_pct * 100)}%`;
        const loss = alt.mean_loss == null
          ? ""
          : `<span class="dy-alt-loss">−${alt.mean_loss.toFixed(1)} win%/game</span>`;
        const mark = alt.uci === card.expected_uci ? " is-pick" : "";
        return `<li class="dy-alt${mark}">
          <b>${escapeHtml(alt.san || alt.uci)}</b>
          <span>${alt.games} ${alt.games === 1 ? "game" : "games"} · ${score}</span>
          ${loss}
        </li>`;
      })
      .join("");
  }

  function revealAnswer() {
    const card = drill.current;
    if (!card) return;
    drill.revealed = true;
    showResult(true, null);
    $("dyFeedback").className = "dy-feedback is-shown";
    $("dyFeedback").innerHTML =
      `<strong>${escapeHtml(card.expected_san || card.expected_uci)}</strong>. ` +
      escapeHtml(card.reason);
  }

  function nextCard() {
    if (drill.index + 1 < drill.cards.length) showCard(drill.index + 1);
    else {
      $("dyFeedback").classList.remove("hidden");
      $("dyFeedback").className = "dy-feedback is-done";
      $("dyFeedback").textContent =
        "That is the whole queue. Rebuild it any time, or move on to the next phase.";
      $("dyNextCard").disabled = true;
    }
  }

  // ── Repertoire: the lines view ────────────────────────────────────────── //

  async function renderLines(repertoire) {
    const host = $("dyLines");
    if (!host) return;
    // Two repertoires share this view and they are not the same thing: the
    // book is what you CHOSE in the builder, the lines below are what you
    // actually played. Showing only the mined one made moves added in the
    // builder look like they had gone nowhere.
    renderBook(await loadBook());
    renderMined(repertoire, host);
  }

  async function loadBook() {
    try {
      const [white, black] = await Promise.all([
        api("/api/opening-book/tree?color=white"),
        api("/api/opening-book/tree?color=black"),
      ]);
      return { white, black };
    } catch (_) {
      return null;
    }
  }

  function renderBook(book) {
    const host = $("dyBook");
    if (!host) return;
    if (!book || !(book.white.moves + book.black.moves)) {
      host.innerHTML = "";
      return;
    }
    const blocks = ["white", "black"].map((color) => {
      const tree = book[color];
      if (!tree.moves) return "";
      const lines = (tree.lines || []).slice(0, 12).map(bookLine).join("");
      return `<section class="dy-linecol">
        <h2>Your book as ${color}
          <small>${tree.decisions} decision${tree.decisions === 1 ? "" : "s"}
          · ${tree.moves} moves · <a href="/api/opening-book/export?color=${color}" download>Download PGN</a></small></h2>
        ${lines || '<p class="dy-lines-empty">No complete line yet.</p>'}
      </section>`;
    });
    host.innerHTML = `<div class="dy-booklines">${blocks.join("")}</div>`;
  }

  function bookLine(line) {
    // A study chapter may start anywhere, so the numbers come from the position.
    const played = sanLine(new Chess(line.moves[0].fen), line.moves.map((m) => m.uci));
    const moves = played.map((m, i) => {
      const number = m.side === "w" || i === 0 ? `<span class="dy-ln-num">${m.label}</span>` : "";
      return `${number}<span class="dy-ln-move${line.moves[i].role === "mine" ? " is-keep" : ""}">${escapeHtml(m.san)}</span>`;
    }).join(" ");
    return `<article class="dy-linecard">
      <header><h3>${Math.ceil(line.plies / 2)} moves</h3></header>
      <p class="dy-ln">${moves}</p>
    </article>`;
  }

  function renderMined(repertoire, host) {
    if (!repertoire || !repertoire.available) {
      host.innerHTML = `<p class="dy-lines-empty">${escapeHtml(
        (repertoire && repertoire.reason) || "No repertoire yet.",
      )}</p>`;
      return;
    }
    const blocks = ["white", "black"].map((color) => {
      const lines = (repertoire.lines && repertoire.lines[color]) || [];
      if (!lines.length) {
        return `<section class="dy-linecol">
          <h2>As ${color}</h2>
          <p class="dy-lines-empty">No line repeats often enough yet.</p>
        </section>`;
      }
      return `<section class="dy-linecol">
        <h2>As ${color} <small>${(repertoire.games_by_color || {})[color] || 0} games</small></h2>
        ${lines.map(lineCard).join("")}
      </section>`;
    });
    host.innerHTML = blocks.join("");
  }

  function lineCard(line) {
    const moves = line.moves
      .map((move, i) => {
        const number = i % 2 === 0 ? `<span class="dy-ln-num">${i / 2 + 1}.</span>` : "";
        const cls = move.user_to_move ? `dy-ln-move is-${move.verdict || "keep"}` : "dy-ln-move";
        const title = move.reason ? ` title="${escapeHtml(move.reason)}"` : "";
        return `${number}<span class="${cls}"${title}>${escapeHtml(move.san)}</span>`;
      })
      .join(" ");
    const score = line.score_pct == null ? "—" : `${Math.round(line.score_pct * 100)}%`;
    const roi = line.roi_score
      ? `<span class="dy-chip dy-chip--roi">${line.roi_score.toFixed(1)} pts/100 at stake</span>`
      : "";
    return `<article class="dy-linecard">
      <header>
        <h3>${escapeHtml(line.opening || "Unnamed line")}</h3>
        <span class="dy-chip dy-chip--muted">${escapeHtml(line.eco || "")}</span>
        <span class="dy-chip dy-chip--muted">${line.games} games · ${score}</span>
        ${roi}
      </header>
      <p class="dy-ln">${moves}</p>
    </article>`;
  }

  // ── Repertoire: the builder ───────────────────────────────────────────── //
  //
  // A Chessbook-style position-by-position tree: walk the board, read the
  // evidence, pick a move. The three dots per row are the distinctive part —
  // engine / human / results — and each is TRI-state. `null` renders as a
  // hollow ring ("we did not ask"), never as an unlit dot ("we asked and the
  // answer is no"); collapsing those two is the one way this display can lie,
  // and on a box with no Maia or no network it would lie on every row.

  const START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1";
  const SIGNAL_KEYS = ["engine", "human", "results"];
  const SIGNAL_LABEL = {
    engine: "Stockfish's top move",
    human: "the move Maia plays",
    results: "best score in the Lichess database",
  };
  const COLLAPSED_ROWS = 6;

  const build = {
    color: "white",
    base: START_FEN,   // where the path starts: a study chapter may begin anywhere
    path: [],          // uci moves from there
    fen: START_FEN,
    data: null,
    cg: null,
    expanded: false,
    busy: false,
    prep: null,
  };

  async function loadBuild(force) {
    if (build.busy && !force) return;
    build.busy = true;
    setText("dyBuildStatus", "Reading the position…");
    try {
      const qs = `fen=${encodeURIComponent(build.fen)}&color=${build.color}`;
      const data = await api(`/api/opening-book/candidates?${qs}`);
      build.data = data;
      renderBuild(data);
      void loadBuildCoverage();
    } catch (err) {
      setText("dyBuildStatus", `Could not read that position: ${err.message || err}`);
    } finally {
      build.busy = false;
    }
  }

  async function loadBuildCoverage() {
    const el = $("dyBuildCoverage");
    if (!el) return;
    try {
      const qs = `fen=${encodeURIComponent(build.fen)}&color=${build.color}`;
      const cov = await api(`/api/opening-book/coverage?${qs}`);
      if (cov.coverage == null) {
        // Null, not zero: "we do not know what you face" is not "you have
        // covered nothing", and only one of those is the user's fault.
        el.textContent = "";
        el.title = "";
        return;
      }
      const pct = Math.round(cov.coverage * 100);
      el.textContent = `${pct}% covered`;
      el.className = `dy-build-cover ${pct >= 80 ? "is-good" : pct >= 40 ? "is-mid" : "is-low"}`;
      el.title = cov.uncovered.length
        ? `Biggest gap: ${cov.uncovered[0].san || cov.uncovered[0].uci} `
          + `(${Math.round(cov.uncovered[0].share * 100)}% of replies)`
        : "Every reply you meet has an answer.";
    } catch (_) {
      el.textContent = "";
    }
  }

  function signalDot(key, value) {
    // Three states, three classes. `is-off` and `is-unknown` must look
    // different or the whole display is untrustworthy.
    const state = value === true ? "is-on" : value === false ? "is-off" : "is-unknown";
    const word = value === true ? "yes" : value === false ? "no" : "not available";
    return `<i class="dy-dot dy-dot--${key} ${state}" title="${escapeHtml(
      `${SIGNAL_LABEL[key]}: ${word}`,
    )}"></i>`;
  }

  function candidateRow(c) {
    const dots = SIGNAL_KEYS.map((k) => signalDot(k, c.signals[k])).join("");
    const lit = SIGNAL_KEYS.filter((k) => c.signals[k] === true).length;
    // Share of games over the mover's score, once per database.
    const cell = (share, score, games) => (games
      ? `<span class="dy-cand-stat" title="${games.toLocaleString("en")} games">${percent(share)}<small>scores ${percent(score)}</small></span>`
      : '<span class="dy-cand-stat">–</span>');
    const flags = [];
    if (c.in_repertoire) flags.push('<span class="dy-flag is-mine">in your book</span>');
    if (c.low_sample) flags.push('<span class="dy-flag">few games</span>');
    if (c.obscure) flags.push('<span class="dy-flag is-warn">rare</span>');
    return `<div class="dy-cand${c.in_repertoire ? " is-mine" : ""}${
      lit === 3 ? " is-unanimous" : ""
    }" data-uci="${escapeHtml(c.uci)}">
      <button type="button" class="dy-cand-main" data-act="play" data-uci="${escapeHtml(c.uci)}">
        <span class="dy-cand-san">${escapeHtml(c.san)}</span>
        <span class="dy-cand-dots">${dots}</span>
        ${cell(c.master_share, c.master_score, c.master_games)}
        ${cell(c.peer_share, c.peer_score, c.peer_games)}
        <span class="dy-cand-stat dy-cand-eval">${c.eval_cp == null ? "–" : window.ChessMax.formatScore(c.eval_cp)}</span>
      </button>
      <div class="dy-cand-side">
        ${flags.join("")}
        <button type="button" class="dy-mini ${c.in_repertoire ? "" : "dy-mini--go"}"
                data-act="${c.in_repertoire ? "remove" : "add"}"
                data-uci="${escapeHtml(c.uci)}">${c.in_repertoire ? "Remove" : "Add"}</button>
      </div>
    </div>`;
  }

  const percent = (share) => `${Math.round(share * 100)}%`;

  const CAND_HEAD = `<div class="dy-cand-head" aria-hidden="true">
    <span>Move</span><span></span><span>Masters</span><span>Your level</span><span>Engine</span>
  </div>`;

  function renderBuild(data) {
    drawBuildBoard(data);
    setText("dyBuildSan", build.path.length ? sanText(sanLine(new Chess(build.base), build.path))
      : build.base === START_FEN ? "Start position" : "Set-up position");
    setText(
      "dyBuildOpening",
      data.opening_name || (data.opening_eco ? data.opening_eco : "—"),
    );
    setText(
      "dyBuildPrompt",
      data.user_to_move ? "What do you play here?" : "What do they play here?",
    );
    setText(
      "dyBuildWhy",
      data.user_to_move
        ? "Pick your move. It becomes a card you get drilled on."
        : "Cover the replies you actually meet — you are not drilled on these.",
    );

    // Say plainly which signals are live. A grey dot with no explanation is
    // worse than no dot at all.
    const src = data.sources || {};
    const missing = [];
    if (src.engine !== "engine") missing.push("engine");
    if (src.maia !== "maia") missing.push("human");
    if (src.peers !== "cache" && src.peers !== "network") missing.push("results");
    setText(
      "dyBuildLegendNote",
      missing.length
        ? `· ${missing.join(" and ")} unavailable here (hollow = not asked)`
        : `· Maia ${src.maia_rating || 1900}`,
    );

    const cands = data.candidates || [];
    const shown = build.expanded ? cands : cands.slice(0, COLLAPSED_ROWS);
    const host = $("dyBuildCands");
    if (host) {
      host.innerHTML = shown.length
        ? CAND_HEAD + shown.map(candidateRow).join("")
        : `<p class="dy-lines-empty">No candidate data for this position.
             Any legal move on the board still works.</p>`;
    }
    const more = $("dyBuildMore");
    if (more) {
      more.classList.toggle("hidden", cands.length <= COLLAPSED_ROWS);
      more.textContent = build.expanded
        ? "Show fewer"
        : `Show ${cands.length - COLLAPSED_ROWS} more`;
    }
    const chosen = (data.chosen || []).length;
    setText(
      "dyBuildStatus",
      chosen
        ? `${chosen} move${chosen === 1 ? "" : "s"} chosen here.`
        : "Nothing chosen at this position yet.",
    );
  }

  function drawBuildBoard(data) {
    const el = $("dyBuildBoard");
    if (!el || typeof Chessground === "undefined" || typeof Chess === "undefined") return;
    const chess = new Chess();
    if (!chess.load(build.fen)) return;
    const config = {
      fen: build.fen,
      orientation: build.color === "black" ? "black" : "white",
      turnColor: chess.turn() === "w" ? "white" : "black",
      coordinates: true,
      viewOnly: false,
      animation: { enabled: true, duration: 150 },
      drawable: { enabled: false, visible: true, autoShapes: [] },
      movable: {
        free: false,
        color: chess.turn() === "w" ? "white" : "black",
        dests: dests(chess),
        // The spec is explicit that an unlisted legal move must work
        // ("Something else…"), so the board is always live — the candidate
        // table ranks, it does not gate.
        events: {
          after: async (from, to) => {
            const uci = await completeMove(el, build.fen, from, to, build.color);
            if (uci) void playBuildMove(uci);
            else drawBuildBoard(data);
          },
        },
      },
    };
    if (build.cg) build.cg.set(config);
    else {
      build.cg = Chessground(el, config);
      moveBox(el.closest(".dy-boardframe"), () => new Chess(build.fen), (uci) => void playBuildMove(uci));
    }
  }

  /** Show the position after `path`, played from `base`. */
  function goBuild(base, path) {
    const line = sanLine(new Chess(base), path);
    build.base = base;
    build.path = line.map((m) => m.uci);
    build.fen = line.length ? line[line.length - 1].fen : base;
    build.expanded = false;
    return loadBuild(true);
  }

  const playBuildMove = (uci) => goBuild(build.base, [...build.path, uci]);

  async function addBuildMove(uci) {
    try {
      const cand = (build.data?.candidates || []).find((c) => c.uci === uci);
      await api("/api/opening-book/edges", {
        method: "POST",
        body: {
          color: build.color,
          fen: build.fen,
          uci,
          path: build.path,
          // Snapshot the dots as they were when the choice was made — the
          // evidence moves underneath and "I picked this when all three agreed"
          // is only interpretable against what it said then.
          signals: cand ? cand.signals : null,
          opening_name: build.data?.opening_name || null,
          opening_eco: build.data?.opening_eco || null,
        },
      });
      await loadBuild(true);
    } catch (err) {
      setText("dyBuildStatus", `Could not add that move: ${err.message || err}`);
    }
  }

  async function removeBuildMove(uci) {
    try {
      await api("/api/opening-book/edges/delete", {
        method: "POST",
        body: { color: build.color, fen: build.fen, uci },
      });
      await loadBuild(true);
    } catch (err) {
      setText("dyBuildStatus", `Could not remove that move: ${err.message || err}`);
    }
  }

  function buildBack() {
    if (build.path.length) void goBuild(build.base, build.path.slice(0, -1));
  }

  const buildReset = () => void goBuild(START_FEN, []);

  // ── Build: prep suggestions from Insights ─────────────────────────────── //
  //
  // The ROI leak board already knows which openings cost the most; this is the
  // hand-off from that answer into somewhere to act on it. The ranking is NOT
  // recomputed here — a second ranking that can disagree with the dashboard is
  // worse than one that can be wrong.

  async function loadPrep() {
    const host = $("dyPrepList");
    const wrap = $("dyPrep");
    if (!host || !wrap) return;
    try {
      const data = await api("/api/opening-book/prep");
      build.prep = data;
      renderPrep(data);
    } catch (_) {
      wrap.classList.add("hidden");
    }
  }

  function renderPrep(data) {
    const host = $("dyPrepList");
    const wrap = $("dyPrep");
    if (!host || !wrap) return;
    const rows = (data && data.suggestions) || [];
    if (!rows.length) {
      // A reason is shown only when there is something to say; "run Insights"
      // is useful, "nothing is below par" is a quiet good outcome.
      if (data && data.reason && data.available === false) {
        wrap.classList.remove("hidden");
        host.innerHTML = `<p class="dy-lines-empty">${escapeHtml(data.reason)}</p>`;
      } else {
        wrap.classList.add("hidden");
      }
      return;
    }
    wrap.classList.remove("hidden");
    host.innerHTML = rows.map(prepRow).join("");
  }

  function prepRow(s) {
    const line = s.line_san && s.line_san.length ? sanText(sanLine(new Chess(), s.line_uci)) : "from move one";
    const done = s.in_book && s.first_gap_ply == null;
    return `<article class="dy-prepcard${done ? " is-done" : ""}">
      <header>
        <h4>${escapeHtml(s.opening || "Unnamed line")}
          <small>as ${escapeHtml(s.color)}</small></h4>
        <span class="dy-chip dy-chip--roi">${(s.points_per_100_games || 0).toFixed(1)} pts/100</span>
      </header>
      <p class="dy-prep-line">${escapeHtml(line)}</p>
      <p class="dy-prep-why">${escapeHtml(s.why || "")}</p>
      <button type="button" class="dy-mini dy-mini--go" data-prep
              data-prep-color="${escapeHtml(s.color)}"
              data-prep-line="${escapeHtml((s.line_uci || []).join(" "))}">
        ${done ? "Review it" : "Prep this"}
      </button>
    </article>`;
  }

  // ── Opponent: what somebody else usually plays ────────────────────────── //

  async function scout(event) {
    event.preventDefault();
    const form = event.target;
    const button = form.querySelector("button");
    const name = form.elements.name.value.trim();
    button.disabled = true;
    $("dyScout").innerHTML = "";
    setText("dyScoutStatus", `Reading ${name}'s games…`);
    try {
      const found = await post("/api/opening-book/opponent", { source: form.elements.source.value, name });
      setText("dyScoutStatus", found.games
        ? `${found.games} games from the last ${found.days} days.`
        : `${name} has no finished games in the last ${found.days} days.`);
      if (found.games) $("dyScout").innerHTML = scoutSide(found, "white") + scoutSide(found, "black");
    } catch (error) {
      setText("dyScoutStatus", error.message);
    } finally {
      button.disabled = false;
    }
  }

  const share = (v) => `${Math.round(v * 100)}%`;

  /** Their games with one colour, which are the ones you face with the other. */
  function scoutSide(found, color) {
    const side = found.sides[color];
    const yours = color === "white" ? "black" : "white";
    if (!side.games) return `<section><h3>When they are ${color}</h3><p class="dy-lines-empty">No games.</p></section>`;
    const target = side.targets[0];
    const hint = !target ? (side.lines.some((l) => l.n >= found.min_games)
      ? "No line stands out as weak for them." : "Too few games in any one line to say which is weak.")
      : `Aim for the ${escapeHtml(target.opening)}: they score ${share(target.score_pct)} in it, where their rating predicts ${share(target.expected_pct)}.`
        + (target.clear ? "" : ` Only ${target.n} games, so it may be chance.`);
    return `<section><h3>When they are ${color}</h3>
      <p class="dy-why">${side.games} games, scoring ${share(side.score_pct)}. ${hint}</p>
      <div class="dy-prep-list">${side.lines.map((line) => `<article class="dy-prepcard">
        <header><h4>${escapeHtml(line.opening)}</h4><span class="dy-chip">${share(line.share)} of games</span></header>
        <p class="dy-prep-line">${escapeHtml(line.moves.length ? sanText(sanLine(new Chess(), line.moves)) : "Different first moves")}</p>
        <p class="dy-prep-why">Played ${line.n} time${line.n === 1 ? "" : "s"}, scoring ${share(line.score_pct)}${line.expected_pct == null ? "" : ` (${share(line.expected_pct)} predicted)`}</p>
        ${line.moves.length ? `<button type="button" class="dy-mini dy-mini--go" data-prep data-prep-color="${yours}"
          data-prep-line="${escapeHtml(line.moves.join(" "))}">Prepare for it as ${yours}</button>` : ""}
      </article>`).join("")}</div></section>`;
  }

  function setBuildColor(color) {
    build.color = color === "black" ? "black" : "white";
    $("dyBuildColor").value = build.color;
  }

  // ── Build: PGN import ─────────────────────────────────────────────────── //

  async function importPgn() {
    const box = $("dyImportText");
    const status = $("dyImportStatus");
    const button = $("dyImportGo");
    if (!box || !status) return;
    const pgn = box.value.trim();
    if (!pgn) { status.textContent = "Paste a PGN first."; return; }
    if (button) button.disabled = true;
    status.textContent = "Importing…";
    try {
      const report = await api("/api/opening-book/import", {
        method: "POST",
        body: { color: build.color, pgn },
      });
      status.textContent = report.message || "Done.";
      // A paste with none of your own moves in it is a wrong-colour import and
      // is never drilled, so it gets the warning colour rather than success.
      status.className = "dy-import-status"
        + (report.added && !report.decisions ? " is-warn" : report.added ? " is-good" : "");
      if (report.added) {
        box.value = "";
        await loadBuild(true);
      }
    } catch (err) {
      status.textContent = err.message || String(err);
      status.className = "dy-import-status is-warn";
    } finally {
      if (button) button.disabled = false;
    }
  }

  // ── Repertoire: the tree picture ──────────────────────────────────────── //
  //
  // Circles are positions, edges are moves, colour is how the player actually
  // does at that position. Three things about it are deliberate:
  //
  // * **Grey is not neutral.** `health === null` means "never been here" and
  //   renders as an empty ring; 0.5 means "exactly as usual" and renders as a
  //   filled slate dot. Collapsing them would invent data on a young book,
  //   where most nodes have never been reached.
  // * **The layout is depth-by-x, leaves-by-y.** A tidy-tree layout assigns
  //   each leaf its own row and each parent the mean of its children, which
  //   keeps siblings apart without a force simulation and is deterministic —
  //   the same book always draws the same picture.
  // * **Size is sample size.** A node reached forty times is a bigger circle
  //   than one reached twice, so a confident red reads louder than a tentative
  //   one even though shrinkage has already muted the tentative one's colour.

  const TREE = {
    xGap: 108,       // px between plies
    // Rows have to clear a full-size circle AND the move label that sits above
    // it: at 34 the labels of one row landed on the circles of the row above,
    // which made a three-branch tree unreadable.
    yGap: 58,
    rMin: 7,
    rMax: 15,
    pad: 30,
    labelGap: 7,
  };

  const tree = { data: null, color: "white", loaded: false, zoom: 1 };

  async function loadTree(force) {
    if (tree.loaded && !force) return;
    tree.loaded = true;
    const svg = $("dyTreeSvg");
    try {
      const data = await api(`/api/opening-book/graph?color=${tree.color}`);
      tree.data = data;
      renderTree(data);
    } catch (err) {
      if (svg) svg.innerHTML = "";
      setText("dyTreeCounts", `Could not load the tree: ${err.message || err}`);
    }
  }

  function layoutTree(data) {
    const byKey = new Map((data.nodes || []).map((n) => [n.key, { ...n, kids: [] }]));
    byKey.forEach((n) => {
      if (n.parent && byKey.has(n.parent)) byKey.get(n.parent).kids.push(n);
    });
    // Stable ordering: the player's own moves first, then by SAN, so the same
    // book never redraws with its branches shuffled.
    byKey.forEach((n) =>
      n.kids.sort((a, b) =>
        a.role === b.role ? String(a.san).localeCompare(String(b.san))
          : a.role === "mine" ? -1 : 1,
      ),
    );

    const roots = (data.roots || []).map((k) => byKey.get(k)).filter(Boolean);
    let row = 0;
    const place = (node, depth) => {
      node.depth = depth;
      if (!node.kids.length) {
        node.y = row++;
        return node.y;
      }
      const ys = node.kids.map((kid) => place(kid, depth + 1));
      node.y = (Math.min(...ys) + Math.max(...ys)) / 2;
      return node.y;
    };
    roots.forEach((r) => { place(r, 0); row += 1; });

    const nodes = [...byKey.values()].filter((n) => n.depth != null);
    return { nodes, rows: Math.max(1, row) };
  }

  function healthColor(entry) {
    if (!entry || entry.health == null) return null;       // never reached
    if (!entry.notable) return "#6b7683";                  // nothing to say
    const h = Math.max(0, Math.min(1, entry.health));
    // Red → amber → green through HSL hue, which keeps the midpoint readable
    // instead of passing through mud the way an RGB lerp does.
    const hue = Math.round(h * 130);
    return `hsl(${hue} 72% ${38 + h * 14}%)`;
  }

  function renderTree(data) {
    const svg = $("dyTreeSvg");
    if (!svg) return;
    const { nodes, rows } = layoutTree(data);
    const stats = (data.stats && data.stats.nodes) || {};

    if (!nodes.length) {
      svg.innerHTML = "";
      svg.setAttribute("viewBox", "0 0 10 10");
      setText(
        "dyTreeCounts",
        "Nothing in your book yet — build a line or paste a PGN.",
      );
      return;
    }

    const maxDepth = Math.max(...nodes.map((n) => n.depth));
    const width = TREE.pad * 2 + maxDepth * TREE.xGap + TREE.rMax * 2;
    const height = TREE.pad * 2 + rows * TREE.yGap;
    const X = (n) => TREE.pad + TREE.rMax + n.depth * TREE.xGap;
    const Y = (n) => TREE.pad + (n.y + 0.5) * TREE.yGap;

    const maxGames = Math.max(
      1,
      ...nodes.map((n) => (stats[n.key] && stats[n.key].games) || 0),
    );
    const radius = (n) => {
      const g = (stats[n.key] && stats[n.key].games) || 0;
      if (!g) return TREE.rMin;
      return TREE.rMin + (TREE.rMax - TREE.rMin) * Math.sqrt(g / maxGames);
    };

    const byKey = new Map(nodes.map((n) => [n.key, n]));
    const edges = nodes
      .filter((n) => n.parent && byKey.has(n.parent))
      .map((n) => {
        const p = byKey.get(n.parent);
        const x1 = X(p) + radius(p);
        const x2 = X(n) - radius(n);
        const y1 = Y(p);
        const y2 = Y(n);
        const mid = (x1 + x2) / 2;
        // A cubic with horizontal control points reads as a branch; a straight
        // line through a fanned-out layer reads as a spiderweb.
        return `<path class="dy-tw-edge${n.role === "mine" ? " is-mine" : ""}"
          d="M${x1.toFixed(1)},${y1.toFixed(1)} C${mid.toFixed(1)},${y1.toFixed(1)}
             ${mid.toFixed(1)},${y2.toFixed(1)} ${x2.toFixed(1)},${y2.toFixed(1)}" />`;
      })
      .join("");

    const circles = nodes
      .map((n) => {
        const entry = stats[n.key];
        const colour = healthColor(entry);
        const r = radius(n);
        const cls = ["dy-tw-node"];
        if (!colour) cls.push("is-empty");
        if (entry && entry.health != null && entry.notable) cls.push("is-lit");
        const fill = colour ? ` fill="${colour}"` : "";
        const glow = colour && entry.notable
          ? ` style="filter: drop-shadow(0 0 ${(r * 0.55).toFixed(1)}px ${colour})"`
          : "";
        const label = n.san
          ? `<text class="dy-tw-san" x="${X(n)}" y="${(Y(n) - r - TREE.labelGap).toFixed(1)}">${escapeHtml(n.san)}</text>`
          : `<text class="dy-tw-san" x="${X(n)}" y="${(Y(n) - r - TREE.labelGap).toFixed(1)}">start</text>`;
        // A transparent hit circle, wider than the drawn one. Without it the
        // only interactive area is the visible disc — as small as 7px on a
        // rarely-played node — and the gap between a circle and its label is
        // dead space inside the group's own bounding box.
        return `<g class="${cls.join(" ")}" data-key="${escapeHtml(n.key)}"
                   data-fen="${escapeHtml(n.fen)}" tabindex="0">
          <circle class="dy-tw-hit" cx="${X(n)}" cy="${Y(n).toFixed(1)}"
                  r="${(r + 10).toFixed(1)}" />
          <circle cx="${X(n)}" cy="${Y(n).toFixed(1)}" r="${r.toFixed(1)}"${fill}${glow} />
          ${label}
        </g>`;
      })
      .join("");

    svg.setAttribute("viewBox", `0 0 ${Math.ceil(width)} ${Math.ceil(height)}`);
    svg.style.width = `${Math.ceil(width * tree.zoom)}px`;
    svg.style.height = `${Math.ceil(height * tree.zoom)}px`;
    svg.innerHTML = edges + circles;

    const s = data.stats || {};
    const base = s.baseline || {};
    setText(
      "dyTreeCounts",
      `${data.moves} moves · ${data.decisions} yours` +
        (base.games
          ? ` · ${s.covered}/${nodes.length} positions played, from ${base.games} games`
          : " · no reviewed games yet, so nothing is coloured"),
    );
  }

  function treeTipText(key) {
    const s = (tree.data && tree.data.stats && tree.data.stats.nodes) || {};
    const entry = s[key];
    const node = (tree.data.nodes || []).find((n) => n.key === key);
    const head = node && node.san ? node.san : "Start position";
    if (!entry || !entry.games) return `${head} — you have never reached this.`;
    const bits = [`${entry.games} game${entry.games === 1 ? "" : "s"}`];
    if (entry.score_pct != null) {
      bits.push(`${Math.round(entry.score_pct * 100)}% scored`);
      if (entry.par_pct != null) bits.push(`${Math.round(entry.par_pct * 100)}% par`);
    }
    if (entry.accuracy != null) {
      bits.push(`${entry.accuracy.toFixed(0)} accuracy`);
      if (entry.accuracy_delta != null) {
        const d = entry.accuracy_delta;
        bits.push(`${d >= 0 ? "+" : ""}${d.toFixed(1)} vs your usual`);
      }
    }
    return `${head} — ${bits.join(" · ")}`;
  }

  /** Where the branch starts and the moves from there to this circle. */
  function treePathTo(key) {
    const byKey = new Map(((tree.data && tree.data.nodes) || []).map((n) => [n.key, n]));
    const path = [];
    let node = byKey.get(key);
    // Bounded by the node count: a malformed parent chain must not spin here.
    for (let left = byKey.size; node && node.parent && byKey.has(node.parent) && left > 0; left -= 1) {
      path.unshift(node.uci);
      node = byKey.get(node.parent);
    }
    return { base: node.fen, path };
  }

  function wireTree() {
    const svg = $("dyTreeSvg");
    const tip = $("dyTreeTip");
    if (svg) {
      const show = (event) => {
        const g = event.target.closest("g[data-key]");
        if (!g || !tip) return;
        tip.textContent = treeTipText(g.dataset.key);
        tip.classList.remove("hidden");
      };
      svg.addEventListener("mouseover", show);
      svg.addEventListener("focusin", show);
      svg.addEventListener("mouseleave", () => tip && tip.classList.add("hidden"));
      // Clicking a circle opens that position in the builder — the picture is
      // a way in, not just a readout.
      svg.addEventListener("click", (event) => {
        const g = event.target.closest("g[data-key]");
        if (!g) return;
        setBuildColor(tree.color);
        const { base, path } = treePathTo(g.dataset.key);
        void goBuild(base, path);
        setRepView("build");
      });
    }
    $("dyTreeColor")?.addEventListener("change", (event) => {
      tree.color = event.target.value === "black" ? "black" : "white";
      void loadTree(true);
    });
    $("dyTreeFit")?.addEventListener("click", () => {
      const canvas = $("dyTreeCanvas");
      const el = $("dyTreeSvg");
      if (!canvas || !el || !tree.data) return;
      const box = el.getAttribute("viewBox");
      if (!box) return;
      const [, , w] = box.split(" ").map(Number);
      tree.zoom = Math.max(0.35, Math.min(1, (canvas.clientWidth - 24) / w));
      renderTree(tree.data);
    });
  }

  function wireBuild() {
    const host = $("dyBuildCands");
    if (host) {
      host.addEventListener("click", (event) => {
        const btn = event.target.closest("button[data-act]");
        if (!btn) return;
        const uci = btn.dataset.uci;
        if (btn.dataset.act === "add") void addBuildMove(uci);
        else if (btn.dataset.act === "remove") void removeBuildMove(uci);
        else void playBuildMove(uci);
      });
    }
    $("dyBuildBack")?.addEventListener("click", buildBack);
    $("dyBuildStart")?.addEventListener("click", buildReset);
    $("dyBuildMore")?.addEventListener("click", () => {
      build.expanded = !build.expanded;
      if (build.data) renderBuild(build.data);
    });
    $("dyBuildColor")?.addEventListener("change", (event) => {
      build.color = event.target.value === "black" ? "black" : "white";
      buildReset();
    });
    const openPrep = (event) => {
      const btn = event.target.closest("button[data-prep]");
      if (!btn) return;
      setRepView("build");
      setBuildColor(btn.dataset.prepColor);
      void goBuild(START_FEN, btn.dataset.prepLine.split(" ").filter(Boolean));
    };
    $("dyPrepList")?.addEventListener("click", openPrep);
    $("dyScout").addEventListener("click", openPrep);
    $("dyPrepToggle")?.addEventListener("click", () => {
      const list = $("dyPrepList");
      const hidden = list.classList.toggle("hidden");
      $("dyPrepToggle").textContent = hidden ? "Show" : "Hide";
    });
    $("dyImportGo")?.addEventListener("click", () => void importPgn());
  }

  // ── Boot ──────────────────────────────────────────────────────────────── //

  function wire() {
    if (state.booted) return;
    state.booted = true;
    buildHud();

    $("dyPhases").addEventListener("click", (e) => void onPhaseClick(e));
    $("dyGrid").addEventListener("click", onCalendarClick);
    $("dyPrimary").addEventListener("click", async () => {
      const key = $("dyPrimary").dataset.phase;
      if (key) await startPhase(key);
    });
    $("dyPrevMonth").addEventListener("click", () =>
      void loadCalendar(shiftMonth(state.month, -1)),
    );
    $("dyNextMonth").addEventListener("click", () =>
      void loadCalendar(shiftMonth(state.month, 1)),
    );

    $("dyRepBack").addEventListener("click", () => navigate("/daily"));
    $("dyRepRefresh").addEventListener("click", () => void loadDrill(true));
    $("dyShow").addEventListener("click", revealAnswer);
    $("dyNextCard").addEventListener("click", nextCard);
    $("dyRepEmptyBuild").addEventListener("click", () => setRepView("build"));
    $("dyPlan").addEventListener("change", () => void onPlanChange());
    document.querySelectorAll("#daily-repertoire [data-rep]").forEach((btn) => {
      btn.addEventListener("click", () => setRepView(btn.dataset.rep));
    });
    $("dyScoutForm").addEventListener("submit", (event) => void scout(event));
    wireBuild();
    wireTree();

    setInterval(tick, 1000);
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "hidden") void flush();
    });
    window.addEventListener("pagehide", () => {
      // `keepalive` is what makes this survive the unload; a plain fetch is
      // cancelled and the last few seconds are lost.
      if (!clock.phase || clock.pending <= 0) return;
      navigator.sendBeacon?.(
        `/api/daily/phase/${clock.phase}/heartbeat`,
        new Blob(
          [JSON.stringify({ day: state.day, seconds: clock.pending })],
          { type: "application/json" },
        ),
      );
      clock.pending = 0;
    });
  }

  async function activate(path, query) {
    state.view = path === "/daily/repertoire" ? "repertoire" : "home";
    $("daily-home").classList.toggle("hidden", state.view !== "home");
    $("daily-repertoire").classList.toggle("hidden", state.view !== "repertoire");
    try {
      await loadToday();
      if (state.view === "home") {
        if (!state.calendar || state.month !== monthOf(state.day)) {
          await loadCalendar(monthOf(state.day));
        } else {
          await refreshCalendar();
        }
      } else {
        if (query && query.get("view")) setRepView(query.get("view"));
        await loadDrill(false);
        // Chessground measures on insert and the root was hidden until now.
        window.dispatchEvent(new Event("resize"));
      }
    } catch (err) {
      $("dyHeroNote").textContent = err.message || String(err);
    }
    renderHud();
  }

  window.__dailySetActive = function (isActive, path, query) {
    wire();
    state.active = !!isActive;
    state.path = path || state.path;
    if (!state.active) {
      renderHud();
      return;
    }
    void activate(state.path, query);
  };

  // The HUD has to come back after a reload even when the player lands on
  // another tab, so the session is fetched on boot rather than on activation.
  async function restore() {
    wire();
    try {
      await loadToday();
      if (clock.phase) clock.running = !wasPaused();
    } catch (_) {
      /* the check-in page asks again */
    }
    renderHud();
  }

  void restore();
})();
