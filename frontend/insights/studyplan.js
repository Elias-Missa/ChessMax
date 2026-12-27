/* Insights study plan — the overlay that turns the report into a schedule.
 *
 * The server owns the plan (server/study_plan.py); this file renders it and
 * wires the hand-offs. It never decides what to study, how long for, or what a
 * block is worth — if a number looks wrong, it is wrong in Python.
 *
 * Three things it does own:
 *
 * - **The budget controls.** Hours-per-week and weeks re-fetch the plan from
 *   `/api/insights/:id/study-plan`, which is pure arithmetic over the stored
 *   metrics. No re-analysis, so the controls can be live.
 * - **Following a plan.** Starting one saves it as it is (`/api/study-plan`), so
 *   a newer report cannot change it under the player. Sessions are ticked by
 *   hand; answers given in the trainers are counted by the server.
 * - **The empty state.** A run too thin for a plan says so, in the server's
 *   words, rather than rendering an empty page.
 */
(function () {
  "use strict";

  const overlay = document.getElementById("studyplan");
  if (!overlay) return;

  const { api } = window.ChessMax;

  const HOURS = [2, 5, 8, 12];
  const WEEKS = [2, 4, 8, 12];
  const STORE = "chessmax.studyplan.budget";

  const KIND_LABEL = { review: "Game", trainer: "Drill", study: "Read", rule: "Rule" };

  let metrics = null;
  let meta = null;
  let plan = null;
  let budget = { hours_per_week: 5, weeks: 4 };
  let pending = 0;
  let active = null;       // the plan being followed, from /api/study-plan
  let showActive = false;  // that one on screen, rather than this report's
  let week = 1;            // which week's sessions are on screen
  let notice = "";
  const focus = { saving: false, next: null };  // one save at a time, the newest last

  try {
    const saved = JSON.parse(localStorage.getItem(STORE) || "null");
    if (saved && saved.hours_per_week && saved.weeks) budget = saved;
  } catch (_) { /* a private window has no storage; the default is fine. */ }

  // ── Helpers ─────────────────────────────────────────────────────────────

  const isNum = (v) => typeof v === "number" && Number.isFinite(v);

  function escapeHtml(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, (c) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
    })[c]);
  }

  // Hours are allocated in quarters, so go through minutes rather than
  // formatting the fraction — the direct version rendered 0.75 as "0h 45m".
  function hrs(v) {
    return isNum(v) && v > 0 ? mins(Math.round(v * 60)) : "—";
  }

  function mins(v) {
    if (!isNum(v)) return "";
    return v >= 60 && v % 60 === 0 ? `${v / 60}h` : v >= 60
      ? `${Math.floor(v / 60)}h ${v % 60}m` : `${v}m`;
  }

  function runId() {
    return (meta && (meta.run_id || meta.runId))
      || (window.__insightsActiveRunId && window.__insightsActiveRunId())
      || "";
  }

  // ── Routing ─────────────────────────────────────────────────────────────

  function planPath() {
    const id = runId();
    return id ? `/insights/${id}/study-plan` : "/insights";
  }

  function parsePath(pathname) {
    const path = String(pathname || "").replace(/\/+$/, "") || "/";
    const m = path.match(/^\/insights\/([^/]+)\/study-plan$/);
    return m ? { runId: m[1] } : null;
  }

  function pinToHeader() {
    const header = document.querySelector(".shell-header");
    const top = header ? Math.round(header.getBoundingClientRect().height) : 0;
    overlay.style.top = `${top}px`;
    document.documentElement.style.setProperty("--shell-header-h", `${top}px`);
  }

  // ── Open / close ────────────────────────────────────────────────────────

  function open({ push = true } = {}) {
    if (!metrics) return;
    // The other two full-screen surfaces own the scroll lock; close them first
    // or two overlays fight over document.body.style.overflow.
    if (window.__postmortemClose) window.__postmortemClose({ silent: true });
    if (window.__insightsCloseDeepDive) window.__insightsCloseDeepDive();
    pinToHeader();
    overlay.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    render();
    const scroll = overlay.querySelector(".sp-scroll");
    if (scroll) scroll.scrollTop = 0;
    const path = planPath();
    if (push && window.location.pathname !== path) {
      if (window.__shellNavigate) window.__shellNavigate(path);
      else history.pushState({ chessmax: true, path }, "", path);
    }
    // Fetch the plan for the stored budget if it is not the default one.
    if (budget.hours_per_week !== 5 || budget.weeks !== 4) refetch();
    loadActive(true);
  }

  function close({ silent } = {}) {
    overlay.classList.add("hidden");
    const dash = document.getElementById("insights-dashboard");
    if (!dash || dash.classList.contains("hidden")) document.body.style.overflow = "";
    if (!silent && window.location.pathname.includes("/study-plan") && window.__shellNavigate) {
      window.__shellNavigate("/insights");
    }
  }

  function adopt(nextMetrics, nextMeta) {
    metrics = nextMetrics || null;
    meta = nextMeta || {};
    plan = (metrics && metrics.study_plan) || null;
    if (!overlay.classList.contains("hidden")) render();
  }

  // ── Budget ──────────────────────────────────────────────────────────────

  /** Re-ask the server for the same plan at a different budget. */
  async function refetch() {
    const id = runId();
    if (!id) return;
    const token = ++pending;
    try {
      const body = await api(
        `/api/insights/${encodeURIComponent(id)}/study-plan`
        + `?hours_per_week=${budget.hours_per_week}&weeks=${budget.weeks}`,
      );
      // Newest wins: a slow answer must not overwrite a newer selection.
      if (token !== pending || !body.study_plan) return;
      plan = body.study_plan;
      if (!showActive) render();
    } catch (error) {
      say(error.message);
    }
  }

  // ── Following a plan ────────────────────────────────────────────────────

  function say(text) {
    notice = text;
    render();
  }

  function take(body, { switchTo = false } = {}) {
    active = body.active;
    if (!active) showActive = false;
    else if (switchTo) { showActive = true; week = active.week; }
    render();
  }

  async function loadActive(switchTo) {
    try { take(await api("/api/study-plan"), { switchTo }); } catch (_) { /* the report's own plan still works */ }
  }

  async function follow() {
    if (active && !window.confirm("You are already following a plan. Replace it with this one? Its ticks will be lost.")) return;
    try {
      take(await api("/api/study-plan", {
        method: "POST", body: { run_id: runId(), ...budget },
      }), { switchTo: true });
      const scroll = overlay.querySelector(".sp-scroll");
      if (scroll) scroll.scrollTop = 0;
    } catch (error) { say(error.message); }
  }

  async function stopFollowing() {
    if (!window.confirm("Stop this plan? Your ticks will be lost.")) return;
    try { take(await api("/api/study-plan", { method: "DELETE" })); } catch (error) { say(error.message); }
  }

  /** Turn one part up, down or off. The server keeps it for every later plan. */
  async function setFocus(part, value) {
    focus.next = { ...focus.next, [part]: value };
    if (focus.saving) return;
    focus.saving = true;
    try {
      let body;
      while (focus.next) {
        const wanted = focus.next;
        focus.next = null;
        body = await api("/api/study-plan/focus", { method: "PUT", body: { focus: wanted } });
      }
      take(body);
      await refetch();
    } catch (error) {
      focus.next = null;
      say(error.message);
    } finally {
      focus.saving = false;
    }
    // Clicked while the plan was being fetched again.
    if (focus.next) { const [[p, v]] = Object.entries(focus.next); await setFocus(p, v); }
  }

  async function tick(session, done) {
    try {
      take(await api("/api/study-plan/session", { method: "POST", body: { week, session, done } }));
    } catch (error) { say(error.message); }
  }

  function setBudget(patch) {
    budget = { ...budget, ...patch };
    try { localStorage.setItem(STORE, JSON.stringify(budget)); } catch (_) { /* no-op */ }
    render();   // paint the new selection immediately
    refetch();  // then swap in the real numbers
  }

  // ── Render ──────────────────────────────────────────────────────────────

  /** The plan on screen: the one being followed, or the one this report suggests. */
  const shown = () => (showActive && active ? active.plan : plan);

  function render() {
    const old = overlay.querySelector(".sp-scroll");
    const top = old ? old.scrollTop : 0;
    const open = [...overlay.querySelectorAll(".sp-block")].map((d) => [d.dataset.block, d.open]);
    const focused = overlay.contains(document.activeElement) && document.activeElement.dataset.focus;
    overlay.innerHTML = chromeHtml()
      + `<div class="sp-scroll">${notice ? `<p class="sp-notice" role="alert">${escapeHtml(notice)}</p>` : ""}${bodyHtml()}</div>`;
    notice = "";
    // Ticking a session redraws the page; it must not lose the player's place.
    open.forEach(([id, was]) => {
      const block = overlay.querySelector(`.sp-block[data-block="${id}"]`);
      if (block) block.open = was;
    });
    overlay.querySelector(".sp-scroll").scrollTop = top;
    if (focused) { const el = overlay.querySelector(`[data-focus="${focused}"]`); if (el) el.focus(); }
    bind();
  }

  function chromeHtml() {
    const handle = (meta && (meta.handle || meta.chesscom_handle)) || "Your games";
    const bits = [handle, meta && (meta.time_class === "all" ? "every time control" : meta.time_class), meta && meta.window_days
      ? `last ${meta.window_days} days` : ""].filter(Boolean).join(" · ");
    const seg = (name, values, current, suffix) => values.map((v) =>
      `<button type="button" data-${name}="${v}" data-focus="${name}-${v}" aria-pressed="${v === current}" class="${v === current ? "is-on" : ""}">`
      + `${v}${suffix}</button>`).join("");
    return `
      <header class="sp-top">
        <button type="button" class="sp-back" data-sp="close" aria-label="Back">
          <svg viewBox="0 0 24 24" width="18" height="18" aria-hidden="true">
            <path d="M19 12H6M12 5l-7 7 7 7" fill="none" stroke="currentColor"
                  stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/>
          </svg>
        </button>
        <div class="sp-title"><b>${showActive ? "The plan you are following" : "Your study plan"}</b><span>${escapeHtml(bits)}</span></div>
        <div class="sp-controls">
          ${showActive ? "" : `<div class="sp-ctl" role="group" aria-label="Hours a week">
            <span>Per week</span>
            <div class="sp-seg">${seg("hours", HOURS, budget.hours_per_week, "h")}</div>
          </div>
          <div class="sp-ctl" role="group" aria-label="How many weeks">
            <span>For</span>
            <div class="sp-seg">${seg("weeks", WEEKS, budget.weeks, "w")}</div>
          </div>`}
          <button type="button" class="sp-print" data-sp="print">Print</button>
        </div>
      </header>`;
  }

  function bodyHtml() {
    const plan = shown();
    if (!plan) {
      return `<div class="sp-empty"><h2>No plan yet</h2>
        <p>Make a report first. The plan is built from the games in it.</p></div>`;
    }
    if (!plan.available) {
      return `<div class="sp-empty"><h2>Not enough to plan from</h2>
        <p>${escapeHtml(plan.reason || "There are too few games to say anything specific.")}</p></div>${
          (plan.mix || []).length ? `<div class="sp-wrap">${mixHtml()}</div>` : ""}`;
    }
    const study = plan.blocks || [];
    const habits = plan.habits || [];
    return `<div class="sp-wrap">
      ${showActive ? progressHtml() + scheduleHtml() : heroHtml()}
      ${mixHtml()}
      <section>
        <div class="sp-head"><h2>What to work on</h2>
          <span>${study.length} block${study.length === 1 ? "" : "s"} ·
          ${hrs(plan.hours_per_week)} a week · what costs you most comes first</span></div>
        <div class="sp-blocks">${study.map((b) => blockHtml(b)).join("")}</div>
      </section>
      ${habits.length ? `<section>
        <div class="sp-head"><h2>Rules to play by</h2>
          <span>No study time. Keep them in mind while you play</span></div>
        <div class="sp-blocks">${habits.map((b) => blockHtml(b)).join("")}</div>
      </section>` : ""}
      ${showActive ? "" : watchingHtml()}
      ${showActive ? arcHtml() : `<div class="sp-cols">${scheduleHtml()}${arcHtml()}</div>`}
    </div>`;
  }

  const FOCUS = [["off", "Off"], ["less", "Less"], ["normal", "Normal"], ["more", "More"]];

  /** How the week is shared out, and the player's say in it. */
  function mixHtml() {
    const mix = shown().mix || [];
    if (!mix.length) return "";
    return `<section class="sp-card">
      <div class="sp-head"><h2>Your week</h2><span>Turn a part up, down or off. The rest shares the time</span></div>
      <div class="sp-mix">${mix.map((part) => `
        <div class="sp-part${part.focus === "off" ? " is-off" : ""}" role="group" aria-label="${escapeHtml(part.name)}">
          <b>${escapeHtml(part.name)}</b>
          <span>${part.hours_per_week ? `${hrs(part.hours_per_week)} a week` : part.focus === "off" ? "Off" : "Does not fit this week"}</span>
          <div class="sp-seg">${FOCUS.map(([value, label]) =>
            `<button type="button" data-part="${escapeHtml(part.id)}" data-value="${value}" data-focus="mix-${escapeHtml(part.id)}-${value}"`
            + ` aria-pressed="${value === part.focus}" class="${value === part.focus ? "is-on" : ""}">${label}</button>`).join("")}</div>
        </div>`).join("")}</div>
    </section>`;
  }

  /** "0 to 64": the honest answer, since no plan is worth one exact number. */
  function gainText(p) {
    if (!isNum(p.rating_gain_high) || p.rating_gain_high <= 0) return null;
    return p.rating_gain_low > 0 && p.rating_gain_low !== p.rating_gain_high
      ? `${p.rating_gain_low} to ${p.rating_gain_high}` : `up to ${p.rating_gain_high}`;
  }

  function heroHtml() {
    const p = plan.projection || {};
    const gain = gainText(p);
    const chips = [
      isNum(plan.total_hours) ? `<span class="sp-chip"><b>${hrs(plan.total_hours)}</b> in all</span>` : "",
      isNum(plan.games) ? `<span class="sp-chip">from <b>${plan.games}</b> games</span>` : "",
      isNum(p.current_rating) ? `<span class="sp-chip">rated <b>${Math.round(p.current_rating)}</b> now</span>` : "",
    ].filter(Boolean).join("");
    return `<section class="sp-hero">
      <div>
        <p class="eyebrow">${plan.weeks} weeks · ${hrs(plan.hours_per_week)} a week</p>
        <h1>Here is what to work on</h1>
        ${gain ? `<details><summary>Estimated rating gain</summary><p>${gain} points if the model’s assumptions hold. Check the targets in your next games.</p></details>` : ""}
        <p>Built from your own games. ${escapeHtml(p.note || "")}</p>
        <div class="sp-meta">${chips}</div>
      </div>
      <div class="sp-start">
        <p>Follow it and Daily gives you one session a day, with these exact drills. Your next report shows where the targets stand.</p>
        <button type="button" class="sp-follow" data-sp="follow" data-focus="follow">Follow this plan</button>
        ${active ? `<button type="button" class="sp-link" data-sp="mine">Back to the plan you are following</button>` : ""}
      </div>
      <p class="sp-note">${escapeHtml(plan.model || "")}</p>
    </section>`;
  }

  const STATUS = {
    waiting: ["Waiting for more examples", ""], reached: ["At the target so far", "is-good"],
    closer: ["Closer so far", "is-warm"], not_yet: ["Not yet", ""],
  };

  function progressHtml() {
    const done = active.sessions_done.length;
    const total = active.sessions_total;
    const share = total ? Math.round(100 * done / total) : 0;
    const since = new Date(`${active.started_at.replace(" ", "T")}Z`).toLocaleDateString(undefined, { day: "numeric", month: "long" });
    return `<section class="sp-hero">
      <div>
        <p class="eyebrow">Started ${escapeHtml(since)}</p>
        <h1>${active.over ? "The weeks are up" : `Week ${active.week} of ${active.plan.weeks}`}</h1>
        <div class="sp-progress" role="img" aria-label="${done} of ${total} sessions done"><i style="width:${share}%"></i></div>
        <p>${done} of ${total} sessions done. Each day in Daily is the next one.${active.over ? " Make a new report to see what changed, then start the next plan from it." : ""}</p>
      </div>
      <div class="sp-start">
        ${active.over ? "" : `<button type="button" class="sp-follow" data-sp="today">Do today's session</button>`}
        <p>${active.compared_with
          ? `Targets use only the ${active.new_games} new games played since this plan began, and a few games can go well by luck. <a href="/training/stats">Stats</a> says whether a change is more than that.`
          : `${active.new_games} of ${active.minimum_games} new games needed. Play more games, then run a report with the same settings.`}</p>
        <button type="button" class="sp-link" data-sp="report">See what the open report suggests</button>
        <button type="button" class="sp-link" data-sp="stop">Stop this plan</button>
      </div>
    </section>`;
  }

  function targetHtml(b) {
    if (!b.measure) return "";
    const state = showActive && active.blocks.find((x) => x.id === b.id);
    if (!state) return `<p class="sp-measure"><b>Target:</b> ${escapeHtml(b.measure)}</p>`;
    const [label, tone] = STATUS[state.target.status] || STATUS.waiting;
    return `<p class="sp-measure"><b>Target:</b> ${escapeHtml(b.measure)}
      <span class="sp-status ${tone}">${label}${isNum(state.target.now) ? `, now ${one(state.target.now, state.target.unit)}` : ""}</span>
      ${isNum(state.drills_done) ? `<span class="sp-count">${state.drills_done} drills answered since you started</span>` : ""}</p>`;
  }

  /** What the report is not sure of yet: no study time, but worth knowing. */
  function watchingHtml() {
    const rows = plan.watching || [];
    if (!rows.length) return "";
    return `<section class="sp-card">
      <div class="sp-head"><h2>Not sure yet</h2><span>Left out of the plan until more games settle it</span></div>
      <ul class="sp-watch">${rows.map((w) => `<li><b>${escapeHtml(w.title)}</b>
        <span>${escapeHtml(w.detail)}</span></li>`).join("")}</ul>
    </section>`;
  }

  function blockHtml(b) {
    const isHabit = b.kind !== "study";
    const tags = [
      isNum(b.rating_gain) && b.rating_gain > 0
        ? `<span class="sp-tag is-gain" title="What this block may add to your rating">up to +${b.rating_gain}</span>` : "",
      isHabit
        ? `<span class="sp-tag">No study time</span>`
        : `<span class="sp-tag is-time">${hrs(b.hours_per_week)}/wk</span>`,
    ].filter(Boolean).join("");

    return `<details class="sp-block" data-block="${escapeHtml(b.id)}" data-kind="${escapeHtml(b.kind)}" ${b.priority <= 2 ? "open" : ""}>
      <summary>
        <span class="sp-rank">${isHabit ? "!" : b.priority}</span>
        <span class="sp-sum">
          <span>${escapeHtml(b.chapter)}</span>
          <b>${escapeHtml(b.title)}</b>
        </span>
        <span class="sp-tags">${tags}</span>
      </summary>
      <div class="sp-body">
        <p class="sp-why">${escapeHtml(b.why)}</p>
        ${evidenceHtml(b)}
        <div class="sp-drills">${(b.drills || []).map(drillHtml).join("")}</div>
        ${targetHtml(b)}
      </div>
    </details>`;
  }

  const pctOf = (v) => (isNum(v) ? `${Math.round(v * 100)}%` : "—");

  function ev(label, value, tone) {
    if (value == null || value === "" || value === "—") return "";
    return `<span class="sp-ev ${tone ? `is-${tone}` : ""}">`
      + `<i>${escapeHtml(label)}</i><b>${escapeHtml(value)}</b></span>`;
  }

  /** A measured value in its own unit: scores are shares, the rest are counts. */
  function one(v, unit) {
    if (!isNum(v)) return null;
    if (unit === "score") return pctOf(v);
    return Math.abs(v) >= 100 ? String(Math.round(v)) : v.toFixed(1);
  }

  function evidenceHtml(b) {
    const e = b.evidence || {};
    let out = "";
    if (b.id === "mistakes") {
      out = ev("Positions", e.positions)
        + ev("Wrong more than once", e.repeated || null, "bad")
        + ev("Blunders per 100 moves", one(e.blunders_per_100));
    } else if (b.id === "losses") {
      out = (e.by_phase || []).map((p) => ev(`Began in the ${p.phase}`, `${p.n} of ${e.found}`)).join("");
    } else if (!e.findings) {
      out = ev("Given away a game", one(e.given_away))
        + ev("Left your moves", e.reached && isNum(e.left) ? `${e.left} of ${e.reached} games` : null)
        + ev("Lost", isNum(e.lost) ? `${e.lost} of ${e.reached}` : null);
    } else {
      // Yours next to what the rest of your play predicts, always as a pair.
      out = (e.findings || []).map((f) =>
        ev(f.title, `${one(f.value, f.unit)}, ${one(f.baseline, f.unit)} expected (${f.n} ${f.n_unit})`, "bad")).join("");
    }
    return out ? `<div class="sp-evidence">${out}</div>` : "";
  }

  function drillHtml(d) {
    const tag = KIND_LABEL[d.kind] || "Do";
    const clickable = d.kind === "review" ? !!d.game_id : d.kind === "trainer" ? !!d.route : false;
    const el = clickable ? "button" : "div";
    const attrs = clickable
      ? ` type="button" data-drill="${escapeHtml(d.kind)}"`
        + (d.game_id ? ` data-game="${escapeHtml(d.game_id)}"` : "")
        + (isNum(d.ply) ? ` data-ply="${d.ply}"` : "")
        + (d.route ? ` data-route="${escapeHtml(d.route)}"` : "")
      : "";
    return `<${el} class="sp-drill" data-kind="${escapeHtml(d.kind)}"${attrs}>
      <span class="sp-kind">${escapeHtml(tag)}</span>
      <span class="sp-drill-txt">
        <b>${escapeHtml(d.label)}</b>
        <span>${escapeHtml(d.detail)}</span>
      </span>
      <span class="sp-mins">${d.minutes ? mins(d.minutes) : ""}</span>
    </${el}>`;
  }

  /** One line of a session: the exact drill, and a way to start it. */
  function itemHtml(item, pick) {
    const block = shown().blocks.find((b) => b.id === item.block) || {};
    const d = (block.drills || [])[pick];
    const text = `<i>${escapeHtml(block.chapter || "")}</i> ${escapeHtml(d ? d.label : item.title)}`;
    if (!d || !(d.route || d.game_id)) return `<li><span class="sp-item">${text}</span><span>${mins(item.minutes)}</span></li>`;
    return `<li><button type="button" class="sp-item" data-drill="${escapeHtml(d.kind)}"${d.route ? ` data-route="${escapeHtml(d.route)}"` : ""}${
      d.game_id ? ` data-game="${escapeHtml(d.game_id)}" data-ply="${d.ply}"` : ""}>${text}</button><span>${mins(item.minutes)}</span></li>`;
  }

  function scheduleHtml() {
    const sessions = shown().schedule || [];
    if (!sessions.length) return "";
    const done = new Set(showActive ? active.sessions_done.filter((s) => s.week === week).map((s) => s.session) : []);
    const { weeks, program = [] } = shown();
    if (week > weeks) week = weeks;
    const picker = `<label class="sp-week-pick">Week
      <select data-focus="week">${Array.from({ length: weeks }, (_, i) =>
        `<option value="${i + 1}"${i + 1 === week ? " selected" : ""}>${i + 1}</option>`).join("")}</select></label>`;
    const picks = program[week - 1] || [];
    return `<section class="sp-card">
      <div class="sp-head"><h2>${showActive ? "Your sessions" : "A week of it"}</h2>
        <span>${sessions.length} sessions · ${hrs(shown().hours_per_week)}</span>${picker}</div>
      <div class="sp-sessions">${sessions.map((s, i) => {
        const head = `<b>${escapeHtml(s.label)}</b><span>${mins(s.minutes)}</span>`;
        return `<div class="sp-session${done.has(i + 1) ? " is-done" : ""}">
          ${showActive
            ? `<label class="sp-session-head"><input type="checkbox" data-tick="${i + 1}" data-focus="tick-${i + 1}"${done.has(i + 1) ? " checked" : ""}>${head}</label>`
            : `<div class="sp-session-head">${head}</div>`}
          <ul>${(s.items || []).map((x, j) => itemHtml(x, (picks[i] || [])[j])).join("")}</ul>
        </div>`;
      }).join("")}</div>
    </section>`;
  }

  function arcHtml() {
    const plan = shown();
    const weeks = plan.arc || [];
    if (!weeks.length) return "";
    return `<section class="sp-card">
      <div class="sp-head"><h2>The ${plan.weeks} weeks</h2>
        <span>What each week is mostly about</span></div>
      <div class="sp-weeks">${weeks.map((w) => `
        <div class="sp-week">
          <span class="sp-week-no">W${w.week}</span>
          <span class="sp-week-txt">
            <b>${escapeHtml(w.title || w.focus)}</b>
            <span>${escapeHtml(w.checkpoint)}</span>
          </span>
        </div>`).join("")}</div>
    </section>`;
  }

  // ── Wiring ──────────────────────────────────────────────────────────────

  function bind() {
    overlay.querySelectorAll("[data-sp]").forEach((btn) => {
      btn.onclick = {
        close: () => close(), print: () => window.print(), follow, stop: stopFollowing,
        today: () => { close({ silent: true }); window.__shellNavigate("/daily"); },
        mine: () => { showActive = true; render(); }, report: () => { showActive = false; render(); },
      }[btn.dataset.sp];
    });
    overlay.querySelectorAll("[data-hours]").forEach((btn) => {
      btn.onclick = () => setBudget({ hours_per_week: Number(btn.dataset.hours) });
    });
    overlay.querySelectorAll("[data-weeks]").forEach((btn) => {
      btn.onclick = () => setBudget({ weeks: Number(btn.dataset.weeks) });
    });
    overlay.querySelectorAll("[data-part]").forEach((btn) => {
      btn.onclick = () => setFocus(btn.dataset.part, btn.dataset.value);
    });
    overlay.querySelectorAll("[data-tick]").forEach((box) => {
      box.onchange = () => tick(Number(box.dataset.tick), box.checked);
    });
    const pick = overlay.querySelector(".sp-week-pick select");
    if (pick) pick.onchange = () => { week = Number(pick.value); render(); };
    overlay.querySelectorAll("button[data-drill]").forEach((btn) => {
      btn.onclick = () => {
        const { drill, game, ply, route } = btn.dataset;
        close({ silent: true });
        if (drill === "review" && game && window.__insightsGoReview) {
          window.__insightsGoReview(game, ply ? Number(ply) : undefined);
        } else if (route && window.__shellNavigate) {
          window.__shellNavigate(route);
        }
      };
    });
  }

  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && !overlay.classList.contains("hidden")) close();
  });

  // ── Public surface ──────────────────────────────────────────────────────

  window.__studyPlanOpen = open;
  window.__studyPlanClose = close;
  window.__studyPlanAdopt = adopt;
  window.__studyPlanRoute = parsePath;
})();
