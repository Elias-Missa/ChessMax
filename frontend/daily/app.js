// Daily check-in — timed phases, and a monthly calendar.
//
// The tab is a **conductor**. All but one of its phases hand off to modes that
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

  const { api, escapeHtml } = window.ChessMax;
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
    const onHome = state.active;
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
      if (state.active) renderPhases();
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
    renderSource();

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
    if (p.label) return ""; // the study plan already names it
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
    if (choice.saving) return;  // the form is ahead of what the server last said
    const s = state.session;
    const chosen = new Set(s.chosen_phases);
    $("dyPlanPhases").innerHTML = s.all_phases.map((p) => `<label>
      <input type="checkbox" name="phase" value="${p.key}"${chosen.has(p.key) ? " checked" : ""} />
      ${escapeHtml(p.title)}</label>`).join("");
    for (const radio of $("dyPlan").querySelectorAll("[name=minutes]")) {
      radio.checked = Number(radio.value) === s.length;
    }
  }

  /** Where today comes from: the study plan, or the player's own choice. */
  function renderSource() {
    const s = state.session;
    const swap = (study, text) => `<button type="button" data-study="${study}">${text}</button>`;
    const begun = s.seconds_total > 0 || s.phases.some((p) => p.status !== "pending");
    let html;
    if (s.study) {
      html = `Session ${s.study.session} of ${s.study.sessions} in week ${s.study.week} of ${s.study.weeks} of your
        <a href="/insights">study plan</a>. Finish it and it is ticked off there. ${begun ? "" : swap(false, "Choose my own phases")}`;
    } else if (!s.has_study_plan) {
      html = 'Follow a <a href="/insights">study plan</a> and each day here is its next session, with the drills your own games call for.';
    } else if (!s.from_study_plan) {
      html = `These are your own phases. ${swap(true, "Take the days from my study plan")}`;
    } else {
      html = begun ? "Your study plan takes over from tomorrow." : "This week’s study plan sessions are all done, so this is your usual check-in.";
    }
    $("dySource").innerHTML = html;
    $("dyRules").hidden = !s.rules.length;
    $("dyRulesList").innerHTML = s.rules.map((r) =>
      `<li><b>${escapeHtml(r.label)}</b><span>${escapeHtml(r.detail)}</span></li>`).join("");
  }

  async function onSource(event) {
    const link = event.target.closest("a");
    if (link) { event.preventDefault(); navigate(link.getAttribute("href")); return; }
    const button = event.target.closest("[data-study]");
    if (!button) return;
    try {
      applySession(await api("/api/daily/source", {
        method: "PUT", body: { day: state.day, study: button.dataset.study === "true" },
      }));
    } catch (error) { $("dyHeroNote").textContent = error.message; }
  }

  // One save at a time, always of the newest choice: two on their way at once
  // can arrive in the wrong order, and the older one would stay.
  const choice = { saving: false, next: null };

  async function onPlanChange() {
    const form = new FormData($("dyPlan"));
    const phases = form.getAll("phase");
    const note = $("dyPlanNote");
    if (!phases.length) {
      note.textContent = "Keep at least one phase.";
      if (choice.saving) choice.next = null; else renderPlan();
      return;
    }
    note.textContent = "";
    choice.next = { phases, minutes: Number(form.get("minutes")) };
    if (choice.saving) return;
    choice.saving = true;
    let saved = null;
    try {
      await flush();
      while (choice.next) {
        const body = { day: state.day, ...choice.next };
        choice.next = null;
        saved = await api("/api/daily/plan", { method: "PUT", body });
      }
    } catch (error) {
      choice.next = null;
      note.textContent = error.message;
    }
    choice.saving = false;
    if (saved) {
      applySession(saved);
      if (saved.begun) note.textContent = "Saved for tomorrow. Today stays as it was.";
    } else renderPlan();
    void refreshCalendar();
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

    $("dyPlan").addEventListener("change", () => void onPlanChange());
    $("dySource").addEventListener("click", (e) => void onSource(e));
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

  async function activate() {
    try {
      await loadToday();
      if (!state.calendar || state.month !== monthOf(state.day)) {
        await loadCalendar(monthOf(state.day));
      } else {
        await refreshCalendar();
      }
    } catch (err) {
      $("dyHeroNote").textContent = err.message || String(err);
    }
    renderHud();
  }

  window.__dailySetActive = function (isActive, path) {
    wire();
    state.active = !!isActive;
    state.path = path || state.path;
    if (!state.active) {
      renderHud();
      return;
    }
    void activate();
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
