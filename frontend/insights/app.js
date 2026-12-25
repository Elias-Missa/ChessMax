/* Insights — ChessMax performance intelligence.
 *
 * Two surfaces share one state:
 *   • the launcher — run form, prior runs, and the "Open Insights" gateway
 *   • the full-screen report — seven sections over one metrics payload
 *
 * Filters re-aggregate the dashboard client-side from `metrics.game_explorer`,
 * the per-game fact table the server builds for exactly this purpose. Panels
 * whose inputs only exist per move (loss taxonomy, scramble decay, session
 * tilt…) carry an "All games" badge instead of silently ignoring the filter.
 */
(function () {
  const root = document.getElementById("insights-root");
  if (!root) return;

  const { api, escapeHtml, openReview } = window.ChessMax;

  // ── Element refs ────────────────────────────────────────────────────────
  const $ = (id) => document.getElementById(id);

  const form = $("insights-form");
  const sourceEl = $("insights-source");
  const usernameEl = $("insights-username");
  const windowEl = $("insights-window");
  const timeClassEl = $("insights-time-class");
  const ratedEl = $("insights-rated");
  const generateBtn = $("insights-generate");
  const refreshBtn = $("insights-refresh");
  const statusEl = $("insights-status");
  const capNote = $("insights-cap-note");
  const runList = $("insights-run-list");
  const runCountEl = $("insights-run-count");
  const progressBar = $("insights-progress-bar");
  const readyCard = $("insights-ready");
  const readyTitle = $("insights-ready-title");
  const readySub = $("insights-ready-sub");
  const readyStats = $("insights-ready-stats");
  const readyLeak = $("insights-ready-leak");
  const openBtn = $("insights-open");
  const deepBtn = $("insights-open-deep");
  const playBtn = $("insights-play");
  const planBtn = $("insights-plan");
  const firstBtn = $("insights-first");
  const historyMetric = $("insights-history-metric");

  const dashboard = $("insights-dashboard");
  const dashClose = $("dash-close");
  const dashHandle = $("dash-handle");
  const dashChips = $("dash-chips");
  const dashRail = $("dash-rail");
  const dashContent = $("dash-content");
  const dashPractice = $("dash-practice");
  const dashFilterCount = $("dash-filter-count");

  const modalOverlay = $("insights-modal-overlay");

  // ── State ───────────────────────────────────────────────────────────────
  let generating = false;
  let activeRunId = null;
  let currentMetrics = null;
  let currentRunMeta = {};
  let activeSection = "overview";
  const NO_FILTERS = { color: "all", outcome: "all", band: "all", opening: "all", time: "all", days: "all" };
  let filters = { ...NO_FILTERS };
  let reports = [];
  let openingColor = "all";
  let gamesSearch = "";
  let gamesSort = { key: "played_at", dir: "desc" };
  let modalGround = null;
  const charts = {};

  // ── Formatting ──────────────────────────────────────────────────────────



  const isNum = (v) => v !== null && v !== undefined && Number.isFinite(Number(v));
  const num = (v, digits = 0) => (isNum(v) ? Number(v).toFixed(digits) : "—");
  const pct = (v, digits = 0) => (isNum(v) ? `${(Number(v) * 100).toFixed(digits)}%` : "—");
  const signed = (v, digits = 0) =>
    isNum(v) ? `${Number(v) > 0 ? "+" : ""}${Number(v).toFixed(digits)}` : "—";

  function titleCase(s) {
    return String(s || "").replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());
  }

  function dateShort(value) {
    if (!value) return "—";
    const text = String(value).slice(0, 10);
    return text.replace(/\./g, "-");
  }

  // ── API ─────────────────────────────────────────────────────────────────

  const sourceLabel = (s) => (s === "lichess" ? "Lichess" : "Chess.com");

  const PRACTICE = {
    openings: "/openings", mistakes: "/training/mistakes",
    endgame: "/training/endgame", convert: "/training/endgame?bucket=winning",
    forced: "/training/forced", puzzles: "/puzzles", evalhold: "/training/eval-hold",
    defense: "/training/defense", guess: "/training/guess-eval",
  };

  function goPractice(kind) {
    closeDashboard();
    void window.__shellNavigate(PRACTICE[kind] || "/training/practice");
  }

  /** Open a game in Game Review, at a move when one is known (1 is the first). */
  function goReview(gameId, ply) {
    if (!gameId) return;
    closeDashboard();
    void window.ChessMax.openReview(gameId, isNum(ply) ? ply : undefined);
  }

  // ── Launcher status ─────────────────────────────────────────────────────

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function setProgress(p) {
    if (!progressBar) return;
    const v = Math.max(4, Math.min(100, Number(p) || 0));
    progressBar.style.width = `${v}%`;
  }

  function setBusy(busy) {
    generating = busy;
    if (generateBtn) generateBtn.disabled = busy;
    if (refreshBtn) refreshBtn.disabled = busy || !activeRunId;
    root.classList.toggle("is-busy", !!busy);
    setProgress(busy ? 4 : 100);
  }

  // ── Client-side aggregation over the per-game fact table ────────────────

  const facts = () => (currentMetrics && currentMetrics.game_explorer) || [];

  const filtersActive = () => Object.values(filters).some((v) => v !== "all");

  function filteredFacts() {
    // "Last 7 days" counts back from the report, not from today: an old report
    // would otherwise answer every period with nothing.
    const newest = Math.max(...facts().map((f) => Date.parse(f.timestamp || f.played_at) || 0));
    const since = filters.days === "all" ? null : newest - Number(filters.days) * 864e5;
    return facts().filter((f) =>
      (filters.color === "all" || f.user_color === filters.color)
      && (filters.outcome === "all" || f.outcome === filters.outcome)
      && (filters.band === "all" || f.rating_band === filters.band)
      && (filters.opening === "all" || f.opening_name === filters.opening)
      && (filters.time === "all" || f.time_class === filters.time)
      && (since === null || Date.parse(f.timestamp || f.played_at) > since));
  }

  /** The openings and time controls to choose from are the ones in the report. */
  function fillFilters() {
    const fill = (key, label, values) => {
      const select = document.querySelector(`[data-filter="${key}"]`);
      if (!values.some(([v]) => v === filters[key])) filters[key] = "all";
      select.innerHTML = [["all", label], ...values].map(([v, text]) =>
        `<option value="${escapeHtml(v)}">${escapeHtml(text)}</option>`).join("");
      select.value = filters[key];
      select.closest("label").classList.toggle("hidden", values.length < 2);
    };
    const count = (key) => {
      const n = {};
      facts().forEach((f) => { if (f[key]) n[f[key]] = (n[f[key]] || 0) + 1; });
      return Object.entries(n).sort((a, b) => b[1] - a[1]);
    };
    fill("opening", "Any", count("opening_name").map(([k, n]) => [k, `${k} (${n})`]));
    fill("time", "Any", count("time_class").map(([k]) => [k, titleCase(k)]));
  }

  /** FIDE score-to-rating-difference, mirroring server/insights_pro.py. */
  function ratingDifference(scoreFraction) {
    const p = Math.min(0.999, Math.max(0.001, scoreFraction));
    return Math.max(-800, Math.min(800, -400 * Math.log10(1 / p - 1)));
  }

  function mean(xs) {
    return xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : null;
  }

  function stdev(xs) {
    if (xs.length < 2) return null;
    const m = mean(xs);
    return Math.sqrt(mean(xs.map((x) => (x - m) ** 2)));
  }

  /** Mirrors server/insights_pro.py:_elo_left_on_board so filters move it too. */
  function eloOnTable(rows) {
    const decided = rows.filter((f) => isNum(f.points));
    if (!decided.length) return null;
    let recovered = 0;
    let fullTier = 0;
    for (const f of decided) {
      const hasFull = isNum(f.findable_delta_w);
      if (hasFull) fullTier += 1;
      const dropped = 1 - f.points;
      if (dropped <= 0) continue;
      const pool = hasFull ? f.findable_delta_w : f.blunder_delta_w;
      recovered += Math.min(dropped, (pool || 0) / 100);
    }
    const actual = decided.reduce((a, f) => a + f.points, 0) / decided.length;
    const potential = Math.min(0.999, actual + recovered / decided.length);
    return {
      points: Math.round(ratingDifference(potential) - ratingDifference(actual)),
      basis: fullTier === decided.length ? "findability" : fullTier === 0 ? "blunders" : "mixed",
      full_tier_games: fullTier,
      games: decided.length,
      recoverable_score: recovered,
      actual_score_pct: actual,
      potential_score_pct: potential,
    };
  }

  function consistencyLabel(spread) {
    if (!isNum(spread)) return null;
    if (spread < 6) return "Very consistent";
    if (spread < 10) return "Consistent";
    if (spread < 15) return "Streaky";
    return "Up and down";
  }

  /** Everything the dashboard can honestly recompute at game granularity. */
  function aggregate(rows) {
    const decided = rows.filter((f) => isNum(f.points));
    const score = decided.reduce((a, f) => a + f.points, 0);
    const accuracies = rows.map((f) => f.accuracy).filter(isNum);
    const oppRatings = rows.map((f) => f.opponent_rating).filter(isNum);
    const chrono = rows.slice().reverse();
    const userRatings = chrono.map((f) => f.user_rating).filter(isNum);

    const phases = {};
    const counts = {};
    let userMoves = 0, blunders = 0, mistakes = 0, inaccuracies = 0;
    let totalDeltaW = 0, findableDeltaW = 0, findableMoves = 0;
    let critMoves = 0, critLoss = 0, critHandled = 0, critAccSum = 0, critAccN = 0;
    let quietMoves = 0, quietAccSum = 0, quietAccN = 0;
    let critTime = [], quietTime = [];
    let scrambleMoves = 0, scrambleLoss = 0;
    let cleanGames = 0;
    const byHour = {};
    const castling = {};

    for (const f of rows) {
      userMoves += f.user_moves || 0;
      blunders += f.blunders || 0;
      mistakes += f.mistakes || 0;
      inaccuracies += f.inaccuracies || 0;
      totalDeltaW += f.total_delta_w || 0;
      if (isNum(f.findable_delta_w)) {
        findableDeltaW += f.findable_delta_w;
        findableMoves += f.findable_moves || 0;
      }
      if (!f.blunders) cleanGames += 1;

      for (const [k, v] of Object.entries(f.classification_counts || {})) {
        counts[k] = (counts[k] || 0) + v;
      }
      for (const [phase, moves] of Object.entries(f.phase_moves || {})) {
        const b = (phases[phase] = phases[phase] || { moves: 0, loss: 0, accSum: 0 });
        b.moves += moves;
        b.loss += (f.phase_delta_w || {})[phase] || 0;
        const acc = (f.phase_accuracy || {})[phase];
        if (isNum(acc)) b.accSum += acc * moves;
      }

      critMoves += f.critical_moves || 0;
      critLoss += f.critical_delta_w || 0;
      critHandled += f.critical_handled || 0;
      if (isNum(f.critical_accuracy)) {
        critAccSum += f.critical_accuracy * (f.critical_moves || 0);
        critAccN += f.critical_moves || 0;
      }
      quietMoves += f.quiet_moves || 0;
      if (isNum(f.quiet_accuracy)) {
        quietAccSum += f.quiet_accuracy * (f.quiet_moves || 0);
        quietAccN += f.quiet_moves || 0;
      }
      if (isNum(f.critical_time)) critTime.push(f.critical_time);
      if (isNum(f.quiet_time)) quietTime.push(f.quiet_time);

      scrambleMoves += f.scramble_moves || 0;
      scrambleLoss += f.scramble_delta_w || 0;

      if (isNum(f.hour)) {
        const h = (byHour[f.hour] = byHour[f.hour] || { n: 0, wins: 0, accSum: 0, accN: 0 });
        h.n += 1;
        if (f.outcome === "win") h.wins += 1;
        if (isNum(f.accuracy)) { h.accSum += f.accuracy; h.accN += 1; }
      }

      const key = f.castle_side || "never";
      const c = (castling[key] = castling[key] || { n: 0, score: 0, decided: 0 });
      c.n += 1;
      if (isNum(f.points)) { c.score += f.points; c.decided += 1; }
      if (f.castle_relation) {
        const r = (castling[f.castle_relation] =
          castling[f.castle_relation] || { n: 0, score: 0, decided: 0 });
        r.n += 1;
        if (isNum(f.points)) { r.score += f.points; r.decided += 1; }
      }
    }

    const critAcc = critAccN ? critAccSum / critAccN : null;
    const quietAcc = quietAccN ? quietAccSum / quietAccN : null;

    return {
      games: rows.length,
      decided: decided.length,
      wins: decided.filter((f) => f.points === 1).length,
      draws: decided.filter((f) => f.points === 0.5).length,
      losses: decided.filter((f) => f.points === 0).length,
      score,
      scorePct: decided.length ? score / decided.length : null,
      expectedScore: decided.reduce((a, f) => a + (f.expected_points || 0), 0),
      hasExpected: decided.some((f) => isNum(f.expected_points)),
      accuracy: {
        mean: mean(accuracies),
        best: accuracies.length ? Math.max(...accuracies) : null,
        worst: accuracies.length ? Math.min(...accuracies) : null,
        stdev: stdev(accuracies),
      },
      rating: {
        start: userRatings[0] ?? null,
        end: userRatings[userRatings.length - 1] ?? null,
        delta: userRatings.length >= 2 ? userRatings[userRatings.length - 1] - userRatings[0] : null,
        perf: oppRatings.length && decided.length
          ? Math.round(mean(oppRatings) + ratingDifference(score / decided.length))
          : null,
        meanOpponent: mean(oppRatings),
      },
      userMoves, blunders, mistakes, inaccuracies, cleanGames,
      totalDeltaW,
      findableDeltaW: findableMoves ? findableDeltaW : null,
      findableMoves,
      counts,
      phases,
      critical: {
        moves: critMoves,
        loss: critLoss,
        handled: critHandled,
        accuracy: critAcc,
        time: mean(critTime),
      },
      quiet: { moves: quietMoves, accuracy: quietAcc, time: mean(quietTime) },
      criticalityGap: isNum(critAcc) && isNum(quietAcc) ? quietAcc - critAcc : null,
      scrambleMoves,
      scrambleLoss,
      byHour,
      castling,
      rows,
    };
  }

  // ── Charts ──────────────────────────────────────────────────────────────

  const C = {
    green: "#57e83f",
    greenDim: "rgba(87, 232, 63, 0.16)",
    warn: "#e8a53d",
    bad: "#e0443a",
    info: "#3db8c5",
    mute: "#8b95a3",
    dim: "#98a0aa",
    grid: "rgba(255,255,255,0.06)",
    ink: "#14171b",
  };

  const CLASS_COLORS = {
    brilliant: "#1BACA6", great: "#5C8BB0", best: "#7DB249", excellent: "#96BC4B",
    good: "#A4BA65", book: "#A88865", inaccuracy: "#E3AF35", mistake: "#CA6830",
    miss: "#FF7769", blunder: "#B33430", unclassified: "#3a4048",
  };

  function baseOptions(opts) {
    const o = opts || {};
    return {
      responsive: true,
      maintainAspectRatio: false,
      indexAxis: o.indexAxis || "x",
      // Short enough that switching sections never shows a half-grown chart.
      animation: { duration: 380 },
      interaction: { mode: "index", intersect: false },
      plugins: {
        legend: o.legend
          ? { position: "top", labels: { color: C.dim, boxWidth: 10, font: { size: 11 } } }
          : { display: false },
        tooltip: {
          backgroundColor: "#0f1114",
          borderColor: "rgba(255,255,255,0.12)",
          borderWidth: 1,
          titleColor: "#eef1f3",
          bodyColor: "#98a0aa",
          padding: 10,
          callbacks: o.tooltip || {},
        },
      },
      // With indexAxis "y" the category axis *is* y, so the value formatting has
      // to move to x — otherwise the tick callback prints bar indices as labels.
      scales: o.scales || (o.indexAxis === "y"
        ? {
            x: {
              min: o.xMin ?? 0,
              grid: { color: C.grid },
              ticks: { color: C.mute, font: { size: 10 } },
            },
            y: { grid: { display: false }, ticks: { color: C.dim, font: { size: 11 } } },
          }
        : {
            x: { grid: { color: C.grid }, ticks: { color: C.mute, font: { size: 10 } } },
            y: {
              min: o.yMin,
              max: o.yMax,
              grid: { color: C.grid },
              ticks: {
                color: C.mute,
                font: { size: 10 },
                callback: (v) => `${v}${o.ySuffix || ""}`,
              },
            },
          }),
    };
  }

  function renderChart(id, config) {
    const canvas = $(id);
    if (!canvas || !window.Chart) return;
    if (charts[id]) charts[id].destroy();
    charts[id] = new window.Chart(canvas, config);
  }

  function emptyChart(id, message) {
    const canvas = $(id);
    if (!canvas) return true;
    if (charts[id]) { charts[id].destroy(); delete charts[id]; }
    const holder = canvas.parentElement;
    if (holder) holder.classList.add("is-empty");
    if (holder && !holder.querySelector(".dash-empty")) {
      const p = document.createElement("p");
      p.className = "dash-empty";
      p.textContent = message;
      holder.appendChild(p);
    }
    return true;
  }

  function clearEmpty(id) {
    const canvas = $(id);
    const holder = canvas && canvas.parentElement;
    if (!holder) return;
    holder.classList.remove("is-empty");
    holder.querySelectorAll(".dash-empty").forEach((n) => n.remove());
  }

  function setHtml(id, html) {
    const el = $(id);
    if (el) el.innerHTML = html;
  }

  const emptyBlock = (msg) => `<p class="dash-empty">${escapeHtml(msg)}</p>`;

  /** Labelled progress row: "Kingside … 58% n=12" over a filled track. */
  function barRow(label, rate, n, { bad = false } = {}) {
    return (
      `<div class="bar-row">` +
      `<div class="bar-row-head">` +
        `<span>${escapeHtml(label)}</span>` +
        `<span class="bar-row-value"><b>${pct(rate)}</b><small>${n} game${n === 1 ? "" : "s"}</small></span>` +
      `</div>` +
      `<div class="bar-cell"><div class="track${bad ? " is-bad" : ""}">` +
      `<i style="width:${Math.round(Math.max(0, Math.min(1, rate || 0)) * 100)}%"></i></div></div>` +
      `</div>`
    );
  }

  // ── Dashboard shell ─────────────────────────────────────────────────────

  function openDashboard(section) {
    if (!dashboard || !currentMetrics) return;
    if (isStale(currentMetrics)) { rebuildRun(); return; }
    if (window.__postmortemClose) window.__postmortemClose({ silent: true });
    dashboard.classList.remove("hidden");
    document.body.style.overflow = "hidden";
    // Force layout so Chart.js measures real container boxes, then render
    // synchronously — a rAF here never fires in a backgrounded tab, which left
    // the report blank until the next interaction.
    void dashboard.offsetWidth;
    if (typeof section === "string") selectSection(section);
    renderDashboard();
  }

  /** Roll the film. Falls back to the written story if cinema.js is absent. */
  function playReport(opts) {
    if (!currentMetrics) return;
    if (isStale(currentMetrics)) { rebuildRun(); return; }
    if (!window.__insightsCinema) { openStory("verdict"); return; }
    closeDashboard();
    if (window.__postmortemClose) window.__postmortemClose({ silent: true });
    window.__insightsCinema.open(currentMetrics, currentRunMeta, opts);
  }

  function openStory(tab) {
    if (!currentMetrics) return;
    if (isStale(currentMetrics)) { rebuildRun(); return; }
    closeDashboard();
    if (window.__postmortemAdopt) window.__postmortemAdopt(currentMetrics, currentRunMeta);
    if (window.__postmortemOpen) window.__postmortemOpen(tab || "verdict");
  }

  /** Open the study plan. Same guards as the story: stale runs rebuild first. */
  function openPlan() {
    if (!currentMetrics) return;
    if (isStale(currentMetrics)) { rebuildRun(); return; }
    closeDashboard();
    if (window.__postmortemClose) window.__postmortemClose({ silent: true });
    if (window.__studyPlanAdopt) window.__studyPlanAdopt(currentMetrics, currentRunMeta);
    if (window.__studyPlanOpen) window.__studyPlanOpen();
  }

  function closeDashboard() {
    if (!dashboard) return;
    dashboard.classList.add("hidden");
    document.body.style.overflow = "";
  }

  function selectSection(section) {
    activeSection = section;
    dashRail.querySelectorAll(".dash-rail-btn").forEach((b) => {
      const on = b.dataset.section === section;
      b.classList.toggle("active", on);
      b.setAttribute("aria-selected", on ? "true" : "false");
    });
    document.querySelectorAll(".dash-section").forEach((s) => {
      s.classList.toggle("hidden", s.id !== `dash-section-${section}`);
    });
    if (dashContent) dashContent.scrollTop = 0;
    renderSection(section);
  }

  if (dashRail) {
    dashRail.addEventListener("click", (e) => {
      const btn = e.target.closest(".dash-rail-btn");
      if (btn && btn.dataset.section !== activeSection) selectSection(btn.dataset.section);
    });
  }

  // The handler is assigned per-run (open vs rebuild) in updateLauncher.
  if (openBtn) openBtn.onclick = () => openStory("verdict");
  if (planBtn) planBtn.onclick = openPlan;
  if (deepBtn) deepBtn.onclick = () => openDashboard();
  if (dashClose) dashClose.addEventListener("click", closeDashboard);
  $("insights-again").addEventListener("click", () => {
    form.scrollIntoView({ block: "center" });
    $("insights-username").focus({ preventScroll: true });
  });

  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (modalOverlay && !modalOverlay.classList.contains("hidden")) hideModal();
    else if (dashboard && !dashboard.classList.contains("hidden")) closeDashboard();
  });

  // Filters
  const filterSelects = document.querySelectorAll("[data-filter]");
  filterSelects.forEach((select) => select.addEventListener("change", () => {
    filters[select.dataset.filter] = select.value;
    renderDashboard();
  }));
  $("dash-filter-toggle").addEventListener("click", (e) => {
    const open = $("dash-filters").classList.toggle("is-open");
    e.currentTarget.setAttribute("aria-expanded", String(open));
  });
  $("dash-filter-clear").addEventListener("click", () => {
    filters = { ...NO_FILTERS };
    filterSelects.forEach((select) => { select.value = "all"; });
    renderDashboard();
  });

  document.querySelectorAll("[data-opening-color]").forEach((btn) => {
    btn.addEventListener("click", () => {
      openingColor = btn.dataset.openingColor;
      btn.parentElement.querySelectorAll(".dash-seg-btn").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      renderOpenings();
    });
  });

  const gamesSearchEl = $("dash-games-search");
  if (gamesSearchEl) {
    gamesSearchEl.addEventListener("input", () => {
      gamesSearch = gamesSearchEl.value.trim().toLowerCase();
      renderGames();
    });
  }

  const gamesTable = $("dash-games-table");
  if (gamesTable) {
    gamesTable.querySelectorAll("th[data-sort]").forEach((th) => {
      th.addEventListener("click", () => {
        const key = th.dataset.sort;
        gamesSort = key === gamesSort.key
          ? { key, dir: gamesSort.dir === "asc" ? "desc" : "asc" }
          : { key, dir: "desc" };
        renderGames();
      });
    });
  }

  if (dashPractice) dashPractice.addEventListener("click", () => goPractice("mistakes"));
  const practiceAllBtn = $("dash-practice-all");
  if (practiceAllBtn) practiceAllBtn.addEventListener("click", () => goPractice("mistakes"));

  // ── Render orchestration ────────────────────────────────────────────────

  function renderDashboard() {
    if (!currentMetrics) return;
    const rows = filteredFacts();
    if (dashFilterCount) {
      dashFilterCount.textContent = filtersActive()
        ? `${rows.length} of ${facts().length} games`
        : "";
    }
    $("dash-filter-clear").classList.toggle("hidden", !filtersActive());
    renderSection(activeSection);
  }

  function renderSection(section) {
    // The rail is reachable before a run has loaded (and every renderer below
    // reads `currentMetrics` directly), so this guard is what keeps a stray
    // click from throwing and leaving the report half-drawn.
    if (!currentMetrics) return;
    const rows = filteredFacts();
    const agg = aggregate(rows);
    if (section === "overview") renderOverview(agg);
    else if (section === "quality") renderQuality(agg);
    else if (section === "critical") renderCritical(agg);
    else if (section === "openings") renderOpenings(agg);
    else if (section === "time") renderTime(agg);
    else if (section === "games") renderGames();
    else if (section === "practice") renderPractice();
  }

  const pro = () => (currentMetrics && currentMetrics.pro) || {};

  // ── Section: Overview ───────────────────────────────────────────────────

  function kpi(label, value, sub, cls) {
    return (
      `<div class="kpi${cls ? ` ${cls.card || ""}` : ""}">` +
      `<span class="kpi-label">${escapeHtml(label)}</span>` +
      `<span class="kpi-value${cls && cls.value ? ` ${cls.value}` : ""}">${value}</span>` +
      (sub ? `<span class="kpi-sub">${sub}</span>` : "") +
      `</div>`
    );
  }

  function renderOverview(agg) {
    const recordSub =
      `${agg.wins}W · ${agg.draws}D · ${agg.losses}L`;
    const expectDelta = agg.hasExpected ? agg.score - agg.expectedScore : null;
    const perfSub = isNum(agg.rating.meanOpponent)
      ? `vs ${num(agg.rating.meanOpponent)} avg opposition`
      : "";
    const ratingSub = isNum(agg.rating.start) && isNum(agg.rating.end)
      ? `${agg.rating.start} → ${agg.rating.end}`
      : "no rating data";

    setHtml("dash-kpis",
      kpi("Games", agg.games, recordSub) +
      kpi("Score", pct(agg.scorePct, 1),
        expectDelta === null ? "" :
          `<span class="${expectDelta >= 0 ? "up" : "down"}">${signed(expectDelta, 1)} points against what the ratings predict</span>`,
        { value: agg.scorePct >= 0.5 ? "accent" : "" }) +
      kpi("Performance rating", agg.rating.perf ?? "—", perfSub) +
      kpi("Rating change", isNum(agg.rating.delta) ? signed(agg.rating.delta) : "—", ratingSub,
        { value: isNum(agg.rating.delta) ? (agg.rating.delta >= 0 ? "accent" : "bad") : "" }) +
      kpi("Accuracy", isNum(agg.accuracy.mean) ? `${num(agg.accuracy.mean, 1)}%` : "—",
        isNum(agg.accuracy.stdev)
          ? `±${num(agg.accuracy.stdev, 1)} · ${escapeHtml(consistencyLabel(agg.accuracy.stdev))}`
          : "") +
      kpi("Blunders per 100 moves", num(100 * (agg.blunders / (agg.userMoves || 1)), 1),
        `${agg.blunders} across ${agg.userMoves} moves`,
        { value: "bad", card: "is-bad" })
    );

    renderLeaks();
    renderStrengths();
    renderElo(agg);
    renderTimelineChart(agg);
    renderTrend();
  }

  const LEVEL = {
    clear: ["Clear", "Chance is a very unlikely explanation."],
    maybe: ["Likely", "Probably real, but these games cannot settle it."],
    early: ["Too early", "This could easily be chance."],
  };

  function findingHtml(f, rank, top) {
    const [label, meaning] = LEVEL[f.level] || LEVEL.early;
    const impact = f.impact_win_pct_per_game || 0;
    const range = isNum(f.cost_at_most) && f.cost_at_most > 0
      ? `Between ${num(f.cost_at_least, 1)} and ${num(f.cost_at_most, 1)} win% a game.` : "";
    const more = f.more_games ? ` About ${f.more_games} more ${f.n_unit === "games" ? "games" : "moves like this"} would settle it.` : "";
    return (
      `<div class="leak sev-${escapeHtml(f.severity)}">` +
        `<div class="leak-rank">${rank}</div>` +
        `<div>` +
          `<p class="leak-title">${escapeHtml(f.title)}${f.level === "early" ? "?" : ""} ` +
            `<span class="level is-${escapeHtml(f.level)}" title="${escapeHtml(meaning)}">${label}</span></p>` +
          `<p class="leak-detail">${escapeHtml(f.detail)}${escapeHtml(more)}</p>` +
          `<button type="button" class="leak-more" data-leak-section="${escapeHtml(f.section || "")}">See the numbers</button>` +
        `</div>` +
        `<div class="leak-impact">` +
          (impact > 0
            ? `<span title="${escapeHtml(range)}"><b>${num(impact, 1)}</b> <small>win% a game</small></span>` +
              `<div class="leak-bar"><i style="width:${Math.round(100 * impact / top)}%"></i></div>`
            : "") +
          `<button type="button" class="leak-practice" data-leak-practice="${escapeHtml(f.practice || "mistakes")}">${f.level === "early" ? "Practise" : "Fix this"} →</button>` +
        `</div>` +
      `</div>`
    );
  }

  function renderLeaks() {
    const leaks = (pro().findings || []).filter((f) => f.kind === "leak");
    const known = leaks.filter((f) => f.level !== "early").slice(0, 6);
    const early = leaks.filter((f) => f.level === "early" && f.impact_win_pct_per_game > 0).slice(0, 5);
    const top = Math.max(1, ...leaks.map((l) => l.impact_win_pct_per_game));
    const games = facts().length;
    setHtml("body-leaks",
      (known.length ? known.map((f, i) => findingHtml(f, i + 1, top)).join("")
        : `<p>Nothing here is certain yet. With ${games} game${games === 1 ? "" : "s"}, every weak spot ` +
          `could still be chance. A longer period or more games will settle it.</p>`) +
      (early.length
        ? `<details class="leak-early"${known.length ? "" : " open"}><summary>Too early to say: ${early.length} to keep an eye on</summary>` +
          early.map((f, i) => findingHtml(f, known.length + i + 1, top)).join("") + `</details>`
        : "") +
      (known.length || early.length
        ? `<p class="card-note">Win% a game is what each one costs beyond your usual play. The same move can ` +
          `count in more than one, so do not add them up.</p>` : ""));
    $("body-leaks").querySelectorAll("[data-leak-practice]").forEach((btn) =>
      btn.addEventListener("click", () => goPractice(btn.dataset.leakPractice)));
    $("body-leaks").querySelectorAll("[data-leak-section]").forEach((btn) =>
      btn.addEventListener("click", () => selectSection(btn.dataset.leakSection || "quality")));
  }

  function renderStrengths() {
    const found = (pro().findings || []).filter((f) => f.kind === "strength" && f.level !== "early");
    setHtml("body-strengths", found.length
      ? found.slice(0, 5).map((s) => (
        `<div class="strength"><span class="strength-mark" aria-hidden="true">✓</span>` +
        `<div><b>${escapeHtml(s.title)} <span class="level is-${s.level}">${LEVEL[s.level][0]}</span></b>` +
        `<span>${escapeHtml(s.detail)}</span></div></div>`)).join("")
      : emptyBlock("Nothing stands out from the rest of your play yet."));
  }

  function renderElo(agg) {
    const elo = eloOnTable(agg.rows) || {};
    if (!isNum(elo.points)) {
      setHtml("body-elo", emptyBlock("Needs a completed run with decided games."));
      return;
    }
    const basisCopy = {
      findability: "moves a player at your level would realistically have found",
      mixed: `moves you could realistically have found (${elo.full_tier_games || 0} of ` +
        `${elo.games || 0} games were checked that closely; the rest count outright blunders)`,
      blunders: "outright blunders",
    }[elo.basis] || "recoverable mistakes";

    setHtml("body-elo",
      `<div class="stat-row">` +
        `<div class="stat"><b>+${elo.points}</b><span>Rating</span></div>` +
        `<div class="stat"><b>${pct(elo.actual_score_pct, 1)}</b><span>Your score</span></div>` +
        `<div class="stat"><b>${pct(elo.potential_score_pct, 1)}</b><span>Without them</span></div>` +
      `</div>` +
      `<p>Recovering the win% you lost on ${basisCopy} would have been worth ` +
      `<strong>${num(elo.recoverable_score, 1)}</strong> extra game points across ${elo.games || 0} games.</p>` +
      `<p class="card-note">A game can only give back what it lost. The points become rating with the ` +
      `standard FIDE table.</p>`
    );
  }

  function renderTimelineChart(agg) {
    const rows = agg.rows.slice().reverse();
    if (rows.length < 2) {
      emptyChart("chart-timeline", "At least two games are needed to draw a trend.");
      return;
    }
    clearEmpty("chart-timeline");
    const hasRating = rows.some((r) => isNum(r.user_rating));
    const datasets = [
      {
        label: "Accuracy %",
        data: rows.map((r) => (isNum(r.accuracy) ? Number(r.accuracy.toFixed(1)) : null)),
        borderColor: C.green,
        backgroundColor: C.greenDim,
        fill: true,
        tension: 0.32,
        pointRadius: 2,
        pointHoverRadius: 5,
        yAxisID: "y",
        spanGaps: true,
      },
    ];
    if (hasRating) {
      datasets.push({
        label: "Rating",
        data: rows.map((r) => (isNum(r.user_rating) ? r.user_rating : null)),
        borderColor: C.info,
        backgroundColor: "transparent",
        borderDash: [5, 4],
        tension: 0.25,
        pointRadius: 0,
        yAxisID: "y1",
        spanGaps: true,
      });
    }
    renderChart("chart-timeline", {
      type: "line",
      data: {
        labels: rows.map((r, i) => dateShort(r.played_at) || `#${i + 1}`),
        datasets,
      },
      options: {
        ...baseOptions({ legend: true }),
        scales: {
          x: { grid: { color: C.grid }, ticks: { color: C.mute, maxTicksLimit: 12, font: { size: 10 } } },
          y: {
            position: "left",
            grid: { color: C.grid },
            ticks: { color: C.mute, font: { size: 10 }, callback: (v) => `${v}%` },
            suggestedMin: 40,
            suggestedMax: 100,
          },
          y1: {
            position: "right",
            display: hasRating,
            grid: { display: false },
            ticks: { color: C.info, font: { size: 10 } },
          },
        },
      },
    });
  }

  function renderTrend() {
    const trend = currentMetrics.trend;
    if (!trend || !(trend.rows || []).length) {
      setHtml("body-trend", emptyBlock(
        "Your next report on the same games and time control is compared with this one here."));
      return;
    }
    const show = (v, unit) => (unit === "%" ? `${num(v, 1)}%` : num(v, 1));
    setHtml("body-trend",
      (trend.highlights || []).map((h) => `<p><strong>${escapeHtml(h)}</strong></p>`).join("") +
      `<table class="dash-table trend-table"><thead><tr><th></th><th class="num">Before</th><th class="num">Now</th></tr></thead><tbody>` +
      trend.rows.map((r) => {
        const sure = r.level && r.level !== "early";
        return `<tr><td>${escapeHtml(r.label)}</td><td class="num">${show(r.previous, r.unit)}</td>` +
          `<td class="num"><b class="${sure ? (r.better ? "up" : "down") : ""}"` +
          ` title="${sure ? "Larger than the usual ups and downs" : "Within the usual ups and downs"}">` +
          `${show(r.current, r.unit)}</b></td></tr>`;
      }).join("") + `</tbody></table>` +
      `<p class="card-note">Coloured when the change is larger than your usual ups and downs. ` +
      `${trend.new_games ?? 0} new games since your report of ${escapeHtml(dateShort(trend.previous_created_at))}.</p>`);
  }

  // ── Section: Move quality ───────────────────────────────────────────────

  const QUALITY_ORDER = [
    "brilliant", "great", "best", "excellent", "good", "book",
    "inaccuracy", "mistake", "miss", "blunder", "unclassified",
  ];

  function renderQuality(agg) {
    const entries = QUALITY_ORDER
      .map((k) => [k, agg.counts[k] || 0])
      .filter(([, v]) => v > 0);
    const total = entries.reduce((a, [, v]) => a + v, 0);

    if (!total) {
      setHtml("body-quality-mix", emptyBlock("No classified moves in this selection."));
    } else {
      setHtml("body-quality-mix",
        `<div class="quality-bar">` +
        entries.map(([k, v]) =>
          `<i style="width:${(100 * v / total).toFixed(2)}%;background:${CLASS_COLORS[k] || C.mute}" title="${escapeHtml(titleCase(k))}: ${v}"></i>`
        ).join("") +
        `</div>` +
        `<div class="quality-legend">` +
        entries.map(([k, v]) =>
          `<span class="ql"><i style="background:${CLASS_COLORS[k] || C.mute}"></i>` +
          `${escapeHtml(titleCase(k))} <b>${v} · ${((100 * v) / total).toFixed(1)}%</b></span>`
        ).join("") +
        `</div>`
      );
    }

    // Accuracy and Δw/move are the same signal through different transforms, so
    // one chart carries both: bars for accuracy, the per-move loss in the
    // tooltip and the line beneath.
    const phaseKeys = ["opening", "middlegame", "endgame"].filter((p) => agg.phases[p]);
    if (!phaseKeys.length) {
      emptyChart("chart-phase-accuracy", "No phase data.");
      setHtml("body-phase-detail", "");
    } else {
      clearEmpty("chart-phase-accuracy");
      const perMove = phaseKeys.map((p) => {
        const b = agg.phases[p];
        return b.moves ? b.loss / b.moves : 0;
      });
      renderChart("chart-phase-accuracy", {
        type: "bar",
        data: {
          labels: phaseKeys.map(titleCase),
          datasets: [{
            data: phaseKeys.map((p) => {
              const b = agg.phases[p];
              return b.moves ? Number((b.accSum / b.moves).toFixed(1)) : 0;
            }),
            backgroundColor: C.info,
            borderRadius: 6,
          }],
        },
        options: baseOptions({
          yMin: 0,
          yMax: 100,
          ySuffix: "%",
          tooltip: {
            afterLabel: (ctx) => `${perMove[ctx.dataIndex].toFixed(2)} win% lost per move`,
          },
        }),
      });
      setHtml("body-phase-detail",
        `<div class="phase-detail">` +
        phaseKeys.map((p, i) =>
          `<span><b>${num(perMove[i], 2)}</b><small>win% lost a move, ${escapeHtml(p)}</small></span>`
        ).join("") +
        `</div>`
      );
    }

    const perBlunder = agg.blunders ? agg.userMoves / agg.blunders : null;
    setHtml("body-error-rates",
      `<div class="stat-row">` +
        `<div class="stat"><b class="bad">${num(100 * agg.blunders / (agg.userMoves || 1), 1)}</b><span>Blunders/100</span></div>` +
        `<div class="stat"><b class="warn">${num(100 * agg.mistakes / (agg.userMoves || 1), 1)}</b><span>Mistakes/100</span></div>` +
        `<div class="stat"><b>${num(100 * agg.inaccuracies / (agg.userMoves || 1), 1)}</b><span>Inacc./100</span></div>` +
      `</div>` +
      `<p>One blunder every <strong>${perBlunder ? num(perBlunder) : "—"}</strong> moves. ` +
      `<strong>${pct(agg.games ? agg.cleanGames / agg.games : null)}</strong> of games contain no blunder at all.</p>` +
      // It is a sum over moves, so it runs past 100 per game — say so, or it
      // reads as an impossible percentage.
      `<p>Win% given away, summed over every move you played: ` +
      `<strong>${num(agg.totalDeltaW)}</strong> ` +
      `(${num(agg.games ? agg.totalDeltaW / agg.games : null, 1)} per game, across all its moves).</p>`
    );

    const timing = (pro().blunder_timing || {}).buckets || [];
    if (!timing.some((b) => b.moves)) {
      emptyChart("chart-blunder-timing", "No move-number data.");
    } else {
      clearEmpty("chart-blunder-timing");
      renderChart("chart-blunder-timing", {
        type: "bar",
        data: {
          labels: timing.map((b) => b.key),
          datasets: [
            {
              type: "bar",
              label: "Blunder rate %",
              data: timing.map((b) => Number((b.blunder_rate * 100).toFixed(2))),
              backgroundColor: "rgba(224, 68, 58, 0.7)",
              borderRadius: 5,
              yAxisID: "y",
            },
            {
              type: "line",
              label: "Win% lost per move",
              data: timing.map((b) => Number(b.delta_w_per_move.toFixed(2))),
              borderColor: C.warn,
              backgroundColor: "transparent",
              tension: 0.3,
              pointRadius: 3,
              yAxisID: "y1",
            },
          ],
        },
        options: {
          ...baseOptions({ legend: true }),
          scales: {
            x: { grid: { color: C.grid }, ticks: { color: C.mute, font: { size: 10 } } },
            y: { position: "left", min: 0, grid: { color: C.grid }, ticks: { color: C.mute, font: { size: 10 }, callback: (v) => `${v}%` } },
            y1: { position: "right", min: 0, grid: { display: false }, ticks: { color: C.warn, font: { size: 10 } } },
          },
        },
      });
      const first = pro().blunder_timing || {};
      if (isNum(first.mean_first_error_move)) {
        const holder = $("chart-blunder-timing").closest(".dash-card");
        const head = holder && holder.querySelector(".dash-card-head .eyebrow");
        if (head) {
          head.textContent = `First serious error lands on move ${num(first.mean_first_error_move, 1)} on average`;
        }
      }
    }

    renderFirstSlips();
    renderPieces();

    const tax = (currentMetrics.loss_taxonomy || {}).counts || {};
    const taxKeys = Object.keys(tax);
    if (!taxKeys.length) {
      emptyChart("chart-loss-taxonomy", "No lost games in this report.");
    } else {
      clearEmpty("chart-loss-taxonomy");
      renderChart("chart-loss-taxonomy", {
        type: "doughnut",
        data: {
          labels: taxKeys.map((k) => LOSS_SHAPE[k] || titleCase(k)),
          datasets: [{
            data: taxKeys.map((k) => tax[k]),
            backgroundColor: [C.bad, C.warn, C.info, C.mute, C.green, "#8a6fd1"],
            borderWidth: 1,
            borderColor: C.ink,
          }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          cutout: "58%",
          plugins: {
            legend: { position: "right", labels: { color: C.dim, boxWidth: 10, font: { size: 11 } } },
          },
        },
      });
    }
  }

  const LOSS_SHAPE = {
    cliff: "Even, then one blunder", converted_then_lost: "Winning, then blundered",
    never_in_it: "Never in the game", bleed: "Lost slowly", scramble: "Fell apart short of time",
  };
  const view = () => currentMetrics.games_view || {};

  /** A short list of positions that open the game at the move. */
  function spotList(id, spots, text) {
    $(id).insertAdjacentHTML("beforeend", `<ul class="spot-list">${spots.map((s) => (
      `<li><a href="/game-review?game=${encodeURIComponent(s.game_id)}&ply=${s.ply}" data-spot-game="${escapeHtml(s.game_id)}" data-spot-ply="${s.ply}">` +
      `<b>${escapeHtml(s.san)}</b>${s.best_san ? ` <span>instead of ${escapeHtml(s.best_san)}</span>` : ""}</a>` +
      `<span>${escapeHtml(text(s))}</span></li>`)).join("")}</ul>`);
    $(id).querySelectorAll("[data-spot-game]").forEach((a) => a.addEventListener("click", (e) => {
      if (e.metaKey || e.ctrlKey || e.shiftKey) return;
      e.preventDefault();
      goReview(a.dataset.spotGame, a.dataset.spotPly);
    }));
  }
  const against = (s) => `vs ${s.opponent}, move ${s.move_no}`;

  function renderFirstSlips() {
    const slips = view().first_slips || {};
    if (!slips.found) { setHtml("body-first-slips", emptyBlock("No lost games in this report.")); return; }
    const phases = Object.entries(slips.by_phase || {}).sort((a, b) => b[1] - a[1]);
    setHtml("body-first-slips",
      `<div class="stat-row"><div class="stat"><b>move ${num(slips.median_move)}</b><span>Typical start</span></div>` +
      phases.map(([p, n]) => `<div class="stat"><b>${n}</b><span>${escapeHtml(titleCase(p))}</span></div>`).join("") +
      `</div><p>The move where each lost game turned, before the damage was done.</p>`);
    spotList("body-first-slips", slips.games.slice(0, 8), (s) => `${against(s)} · −${num(s.cost)} win%`);
  }

  function renderPieces() {
    const rows = (view().pieces || []).filter((r) => r.moves);
    setHtml("body-pieces", rows.length
      ? `<table class="dash-table"><thead><tr><th>Piece</th><th class="num">Moves</th><th class="num">Mistakes</th><th class="num">Theirs</th></tr></thead><tbody>` +
        rows.map((r) => `<tr><td class="strong">${escapeHtml(titleCase(r.key))}</td><td class="num">${r.moves}</td>` +
          `<td class="num">${pct(r.mistake_rate)}</td><td class="num">${pct(r.opponent_mistake_rate)}</td></tr>`).join("") +
        `</tbody></table><p class="card-note">How often a move with that piece was a mistake or worse.</p>`
      : emptyBlock("No moves to split."));
  }

  // ── Section: Critical moments ───────────────────────────────────────────

  const BUCKET = { critical: "Sharp", tense: "Tense", quiet: "Quiet" };

  function renderMissedChances() {
    const c = view().missed_chances || {};
    if (!c.chances) { setHtml("body-missed-chances", emptyBlock("Your opponents gave you no clear chances in these games.")); return; }
    setHtml("body-missed-chances",
      `<div class="stat-row"><div class="stat"><b>${c.chances}</b><span>Chances</span></div>` +
      `<div class="stat"><b class="${c.miss_rate > (c.opponent_miss_rate || 0) + 0.1 ? "bad" : "neutral"}">${pct(c.miss_rate)}</b><span>You missed</span></div>` +
      `<div class="stat"><b>${pct(c.opponent_miss_rate)}</b><span>They missed</span></div></div>` +
      `<p>How often a mistake went unpunished: theirs by you, and yours by them.</p>`);
    spotList("body-missed-chances", (c.examples || []).slice(0, 6),
      (s) => `${against(s)}, after ${s.their_move} · −${num(s.cost)} win%`);
  }

  function renderCritical(agg) {
    const crit = pro().critical_moments || {};
    const sharp = (pro().findings || []).find((f) => f.id === "critical" && f.level !== "early");
    const callout = $("critical-callout");
    callout.textContent = sharp ? `${sharp.title}. ${sharp.detail}` : "";
    callout.classList.toggle("is-warn", Boolean(sharp && sharp.kind === "leak"));
    renderMissedChances();

    const buckets = crit.buckets || [];
    if (!buckets.some((b) => b.moves)) {
      setHtml("body-critical-table", emptyBlock("No positions to split yet."));
    } else {
      setHtml("body-critical-table",
        `<div class="table-scroll"><table class="dash-table">` +
        `<thead><tr><th>Position type</th><th class="num">Moves</th><th class="num">Accuracy</th>` +
        `<th class="num">Win% lost / move</th><th class="num">Blunder rate</th>` +
        `<th class="num">Avg time</th></tr></thead><tbody>` +
        buckets.map((b) => (
          `<tr>` +
          `<td class="strong">${escapeHtml(BUCKET[b.key] || b.label)}</td>` +
          `<td class="num">${b.moves}</td>` +
          `<td class="num">${isNum(b.accuracy) ? `${num(b.accuracy, 1)}%` : "—"}</td>` +
          `<td class="num">${num(b.delta_w_per_move, 2)}</td>` +
          `<td class="num">${pct(b.blunder_rate, 1)}</td>` +
          `<td class="num">${isNum(b.mean_time) ? `${num(b.mean_time, 1)}s` : "—"}</td>` +
          `</tr>`
        )).join("") +
        `</tbody></table></div>` +
        // The filtered restatement is only worth a sentence when a filter is
        // actually on; unfiltered it just repeated the same number back.
        (isNum(crit.criticality_gap)
          ? `<p style="margin-top:12px">You are <strong>${num(Math.abs(crit.criticality_gap), 1)} accuracy points</strong> ` +
            `${crit.criticality_gap >= 0 ? "less" : "more"} accurate in sharp positions than in quiet ones. Most players are less accurate there.` +
            (filtersActive()
              ? ` With the filters on, the difference is ` +
                `<strong>${isNum(agg.criticalityGap) ? num(agg.criticalityGap, 1) : "—"}</strong>.`
              : "") +
            `</p>`
          : "")
      );
    }

    // Think time per bucket is already a column in the table above — a second
    // chart of the same three numbers was pure noise.

    // Only a full review scores how findable a move was, and only with a human
    // model installed. Without either, nothing here is known, which is not zero.
    const scored = agg.rows.filter((f) => f.findable_moves > 0);
    const lost = scored.reduce((a, f) => a + (f.total_delta_w || 0), 0);
    const within = scored.reduce((a, f) => a + (f.findable_delta_w || 0), 0);
    setHtml("body-fixable-loss", scored.length && lost
      ? `<div class="stat-row"><div class="stat"><b>${pct(within / lost)}</b><span>Within reach</span></div>` +
        `<div class="stat"><b>${num(within / scored.length)}</b><span>Win% a game</span></div></div>` +
        `<p>The share of your lost winning chances that went on moves players of your rating usually find. ` +
        `Based on the ${scored.length} game${scored.length === 1 ? "" : "s"} checked that closely.</p>`
      : emptyBlock("Needs full reviews of these games, with the human move model (Maia) installed."));

    const nat = currentMetrics.maia_naturalness || {};
    setHtml("body-maia-intuition", nat.sample_size
      ? `<div class="stat-row"><div class="stat"><b>${pct(nat.naturalness_rate)}</b><span>Findable</span></div></div>` +
        `<p>The share of your positions where players of your rating would usually find the right move, ` +
        `from ${nat.sample_size} positions.</p>`
      : emptyBlock("Needs full reviews of these games, with the human move model (Maia) installed."));

    const steer = currentMetrics.volatility_steering || {};
    const move = (v) => (!isNum(v) || Math.abs(v) < 0.5 ? "no change" : `${v > 0 ? "+" : "−"}${num(Math.abs(v), 1)}`);
    setHtml("body-steering", isNum(steer.mean_change)
      ? `<div class="stat-row"><div class="stat"><b>${move(steer.mean_change)}</b><span>Your moves</span></div>` +
        `<div class="stat"><b>${move(steer.opponent_mean_change)}</b><span>Theirs</span></div></div>` +
        `<p>${Math.abs(steer.mean_change - (steer.opponent_mean_change || 0)) < 1
          ? "You and your opponents push the game the same way."
          : steer.mean_change > (steer.opponent_mean_change || 0)
            ? "Your moves leave the position sharper than theirs do."
            : "Your moves leave the position calmer than theirs do."}</p>` +
        `<p class="card-note">Change in sharpness, on a scale of 0 to 100, from ${steer.n} moves.</p>`
      : emptyBlock("Not enough moves to tell."));

    const tags = (currentMetrics.missed_tactics || {}).tags || [];
    if (!tags.length) {
      emptyChart("chart-missed-tactics", "No tagged tactical misses in this window.");
    } else {
      clearEmpty("chart-missed-tactics");
      const top = tags.slice(0, 8);
      renderChart("chart-missed-tactics", {
        type: "bar",
        data: {
          labels: top.map((t) => t.label || titleCase(t.tag)),
          datasets: [
            {
              label: "Missed",
              data: top.map((t) => t.n),
              backgroundColor: "rgba(224, 68, 58, 0.72)",
              borderRadius: 5,
            },
            {
              label: "Within reach at your level",
              data: top.map((t) => t.high_findability_n || 0),
              backgroundColor: "rgba(87, 232, 63, 0.6)",
              borderRadius: 5,
            },
          ],
        },
        options: baseOptions({ indexAxis: "y", legend: true }),
      });
    }

    const profile = (currentMetrics.volatility_profile || {}).buckets || [];
    if (!profile.some((b) => b.n)) {
      setHtml("body-vol-profile", emptyBlock("No games to split yet."));
    } else {
      setHtml("body-vol-profile",
        profile.filter((b) => b.n).map((b) => barRow(b.label, b.win_rate, b.n)).join("") +
        `<p style="font-size:0.82rem;color:var(--ins-mute)">Win rate by how sharp your games were on average, from 0 to 100.</p>`
      );
    }
  }

  // ── Section: Openings & endgames ────────────────────────────────────────

  // The practice-priority board. Ranking on win rate alone promotes whatever
  // line you happen to meet strong opponents in, and a disaster you meet twice
  // a year over one you meet weekly — so the server ranks on exposure x deficit
  // below par x attribution (see ``compute_opening_roi``) and we render that.
  function renderOpeningRoi() {
    const roi = (pro().openings || {}).roi || {};
    let rows = roi.rows || [];
    if (openingColor !== "all") rows = rows.filter((r) => r.color === openingColor);
    rows = rows.filter((r) => r.roi_score > 0 && r.points_per_100_games >= 0.05).slice(0, 8);

    if (!rows.length) {
      setHtml("body-opening-roi", emptyBlock(
        roi.n_games
          ? "Nothing in your repertoire is scoring below par for the opponents you met."
          : "No opening data in this window."
      ));
      return;
    }

    const peak = rows[0].roi_score || 1;
    setHtml("body-opening-roi",
      rows.map((r, i) => {
        const width = Math.max(4, Math.round((r.roi_score / peak) * 100));
        const gap = isNum(r.accuracy_gap) ? r.accuracy_gap : null;
        return (
          `<div class="bar-row">` +
          `<div class="bar-row-head">` +
            `<span><b style="color:var(--ins-mute);font-variant-numeric:tabular-nums">` +
            `${i + 1}.</b> ${escapeHtml(r.opening)} ` +
            `<small style="color:var(--ins-mute)">as ${escapeHtml(r.color)}</small>` +
            `${r.level === "clear" || r.level === "maybe" ? "" : ` <span class="level">Too early</span>`}</span>` +
            `<span class="bar-row-value"><b>${num(r.points_per_100_games, 1)}</b>` +
            `<small>points in 100 games</small></span>` +
          `</div>` +
          `<div class="bar-cell"><div class="track is-bad">` +
          `<i style="width:${width}%"></i></div></div>` +
          `</div>` +
          `<p style="margin:3px 0 12px;font-size:0.78rem;color:var(--ins-mute)">` +
          `You score ${pct(r.score_pct)}; ${pct(r.par_pct)} would be normal for you · ` +
          `${pct(r.share)} of your games (${r.n})` +
          (gap !== null && Math.abs(gap) >= 1
            ? ` · you play it ${num(Math.abs(gap), 1)} accuracy points ` +
              `${gap > 0 ? "worse" : "better"} than usual`
            : "") +
          `</p>`
        );
      }).join("") +
      `<p style="margin-top:4px;font-size:0.82rem;color:var(--ins-mute)">` +
      `Normal is what the ratings of these opponents and your other games predict. The number is what ` +
      `getting back to normal would bring in 100 games, held down where there are few games. Lines you ` +
      `also play less accurately come first, because study helps those most.` +
      `</p>`
    );
  }

  function renderOpenings(aggIn) {
    const agg = aggIn || aggregate(filteredFacts());
    renderOpeningRoi();
    let rows = (pro().openings || {}).rows || [];
    if (openingColor !== "all") rows = rows.filter((r) => r.color === openingColor);

    if (!rows.length) {
      setHtml("body-opening-tree", emptyBlock("No opening data in this selection."));
    } else {
      setHtml("body-opening-tree",
        `<div class="table-scroll"><table class="dash-table">` +
        `<thead><tr><th>Opening</th><th>ECO</th><th>Side</th><th class="num">Games</th>` +
        `<th>Score</th><th class="num">Accuracy</th><th class="num">Win% lost / move</th>` +
        `<th class="num">Leaves theory</th><th class="num">Blunders/100</th></tr></thead><tbody>` +
        rows.slice(0, 40).map((r) => {
          const scorePct = isNum(r.score_pct) ? r.score_pct : null;
          return (
            `<tr>` +
            `<td class="strong">${escapeHtml(r.opening)}</td>` +
            `<td class="dim">${escapeHtml(r.eco || "—")}</td>` +
            `<td class="dim">${escapeHtml(titleCase(r.color))}</td>` +
            `<td class="num">${r.n}</td>` +
            `<td><div class="bar-cell"><div class="track${scorePct !== null && scorePct < 0.45 ? " is-bad" : ""}">` +
            `<i style="width:${Math.round((scorePct || 0) * 100)}%"></i></div><b>${pct(scorePct)}</b></div></td>` +
            `<td class="num">${isNum(r.mean_accuracy) ? `${num(r.mean_accuracy, 1)}%` : "—"}</td>` +
            `<td class="num">${num(r.opening_delta_w_per_move, 2)}</td>` +
            `<td class="num">${isNum(r.mean_deviation_ply) ? `move ${num((r.mean_deviation_ply + 1) / 2)}` : "—"}</td>` +
            `<td class="num">${num(r.blunders_per_100, 1)}</td>` +
            `</tr>`
          );
        }).join("") +
        `</tbody></table></div>` +
        `<p style="margin-top:10px;font-size:0.82rem;color:var(--ins-mute)">` +
        `Score is your points per game. "Leaves theory" is the usual move where the game stops ` +
        `following known openings.</p>`
      );
    }

    const rep = (currentMetrics.tier2 || {}).repertoire_depth || {};
    setHtml("body-repertoire-depth",
      `<div class="stat-row">` +
        `<div class="stat"><b>${isNum(rep.mean_leave_book_ply) ? `move ${num((rep.mean_leave_book_ply + 1) / 2)}` : "—"}</b><span>Leave theory</span></div>` +
        `<div class="stat"><b class="${(rep.mean_delta_w_next_5 || 0) > 5 ? "bad" : ""}">${num(rep.mean_delta_w_next_5, 1)}</b><span>Win% lost in the next 5</span></div>` +
      `</div>` +
      `<p>How long you follow known moves, and what the five moves after that cost. ` +
      `If that is a lot, study the plans of the opening rather than more moves.</p>` +
      (rep.n ? `<p class="card-note">From ${rep.n} games.</p>` : "")
    );

    const castling = agg.castling || {};
    const order = ["kingside", "queenside", "never", "same_side", "opposite_side"];
    const castleRows = order.filter((k) => castling[k] && castling[k].n);
    setHtml("body-castling",
      castleRows.length
        ? castleRows.map((k) => {
            const c = castling[k];
            return barRow(titleCase(k), c.decided ? c.score / c.decided : null, c.n);
          }).join("") +
          `<p style="font-size:0.82rem;color:var(--ins-mute)">Points per game by where your king went, ` +
          `and whether the kings ended up on the same side.</p>`
        : emptyBlock("No castling data.")
    );

    const eg = pro().endgame || {};
    setHtml("body-endgame",
      `<div class="stat-row">` +
        `<div class="stat"><b>${pct(eg.reach_rate)}</b><span>Reach endgame</span></div>` +
        `<div class="stat"><b class="${(eg.delta_w_per_move || 0) > 4 ? "bad" : ""}">${num(eg.delta_w_per_move, 2)}</b><span>Win% lost / move</span></div>` +
      `</div>` +
      ((eg.entry || []).some((e) => e.n)
        ? (eg.entry || []).filter((e) => e.n).map((e) => (
            `<div style="display:flex;justify-content:space-between;font-size:0.84rem;padding:3px 0">` +
            `<span style="color:var(--ins-dim)">${escapeHtml(e.label)}</span>` +
            `<strong>${pct(e.score_pct)} <span style="color:var(--ins-mute);font-weight:600">${e.n} games</span></strong></div>`
          )).join("")
        : `<p>${eg.reached ? "Not enough decided endgames to split by entry evaluation." : "No endgames reached in this window."}</p>`)
    );

    const res = pro().resilience || {};
    const conv = res.conversion || {};
    const come = res.comeback || {};
    setHtml("body-resilience",
      `<div class="stat-row">` +
        `<div class="stat"><b class="${(conv.score_pct || 0) < 0.8 ? "bad" : ""}">${pct(conv.score_pct)}</b><span>From winning</span></div>` +
        `<div class="stat"><b>${num(conv.points_dropped, 1)}</b><span>Points dropped</span></div>` +
        `<div class="stat"><b>${pct(come.score_pct)}</b><span>From losing</span></div>` +
        `<div class="stat"><b>${num(come.points_rescued, 1)}</b><span>Points rescued</span></div>` +
      `</div>` +
      `<p>You reached a winning position (>${pct(conv.threshold)} win chance) in <strong>${conv.n || 0}</strong> games ` +
      `and a losing one (<${pct(come.threshold)}) in <strong>${come.n || 0}</strong>. ` +
      `</p>`
    );

    renderBook();

    const missed = res.missed_wins || {};
    setHtml("body-missed-wins",
      missed.n
        ? `<div class="stat-row"><div class="stat"><b class="bad">${missed.n}</b><span>of ${missed.of} won positions</span></div></div>` +
          (missed.games || []).slice(0, 5).map((g) => (
            `<div style="display:flex;justify-content:space-between;gap:10px;font-size:0.82rem;padding:5px 0;border-top:1px solid var(--ins-line)">` +
            `<span style="color:var(--ins-dim)">vs ${escapeHtml(g.opponent || "—")}` +
            (g.biggest_miss && g.biggest_miss.san ? ` · ${escapeHtml(g.biggest_miss.san)}` : "") + `</span>` +
            `<button type="button" class="row-btn" data-missed-game="${escapeHtml(g.game_id)}">Review</button>` +
            `</div>`
          )).join("")
        : emptyBlock("No wins slipped away in this window.")
    );
    $("body-missed-wins").querySelectorAll("[data-missed-game]").forEach((b) => {
      b.addEventListener("click", () => {
        const g = (missed.games || []).find((x) => x.game_id === b.dataset.missedGame);
        goReview(b.dataset.missedGame, g && g.biggest_miss && g.biggest_miss.ply);
      });
    });
  }

  function renderBook() {
    const book = view().repertoire;
    if (!book) {
      setHtml("body-book", `<p>Save the moves you mean to play, and your reports will show where you leave them. ` +
        `<a href="/openings">Build your openings</a></p>`);
      return;
    }
    if (!book.games_reached) { setHtml("body-book", emptyBlock("None of these games reached a position you have saved.")); return; }
    setHtml("body-book",
      `<div class="stat-row"><div class="stat"><b>${book.games_reached}</b><span>Games in your book</span></div>` +
      `<div class="stat"><b class="${book.games_left ? "warn" : ""}">${book.games_left}</b><span>You left it</span></div>` +
      (isNum(book.cost_per_game) ? `<div class="stat"><b>${num(book.cost_per_game, 1)}</b><span>Win% it cost each time</span></div>` : "") +
      `</div>` + (book.games_left ? "" : `<p>You played your saved move every time.</p>`));
    if (book.games_left) {
      spotList("body-book", book.examples.slice(0, 8).map((s) => ({ ...s, best_san: (s.saved || []).join(" or ") })),
        (s) => `${against(s)} · ${s.opening || "Unknown opening"} · −${num(s.cost)} win%`);
    }
  }

  // ── Section: Time & mind ────────────────────────────────────────────────

  /** Whether the drop is real is the server's call, not a rule of thumb here. */
  function tiltText() {
    const f = (pro().findings || []).find((x) => x.id === "tilt");
    if (!f || f.level === "early") return "Too few to say whether a loss changes how you play.";
    return `${f.title}. ${f.detail}`;
  }

  const PACE = { fast: "Much faster than usual", usual: "Your usual pace", slow: "Much slower than usual" };

  function renderTimeUse() {
    const use = view().time_use || {};
    const rows = (use.rows || []).filter((r) => r.moves);
    if (!rows.length) { setHtml("body-time-use", emptyBlock("These games came without clock times.")); return; }
    setHtml("body-time-use",
      `<div class="table-scroll"><table class="dash-table"><thead><tr><th>Position</th><th>Pace</th><th class="num">Moves</th>` +
      `<th class="num">Seconds</th><th class="num">Mistakes</th><th class="num">Win% lost / move</th></tr></thead><tbody>` +
      rows.map((r) => `<tr><td class="strong">${escapeHtml(titleCase(r.position))}</td><td>${PACE[r.pace] || escapeHtml(r.pace)}</td>` +
        `<td class="num">${r.moves}</td><td class="num">${num(r.mean_seconds, 1)}</td><td class="num">${pct(r.mistake_rate)}</td>` +
        `<td class="num">${num(r.loss_per_move, 2)}</td></tr>`).join("") + `</tbody></table></div>` +
      (use.too_fast && use.too_fast.n
        ? `<p style="margin-top:14px"><strong>${use.too_fast.n}</strong> mistakes were played much faster than your usual pace, with time on the clock.</p>` : "") +
      (use.too_slow && use.too_slow.n
        ? `<p><strong>${use.too_slow.n}</strong> easy moves took ${Math.round(use.too_slow.seconds / 60)} minutes in all that you may have needed later.</p>` : ""));
    if (use.too_fast && use.too_fast.examples.length) {
      spotList("body-time-use", use.too_fast.examples.slice(0, 6),
        (s) => `${against(s)} · ${num(s.seconds)}s, usually ${num(s.usual_seconds)}s · −${num(s.cost)} win%`);
    }
  }

  function renderTime(agg) {
    renderTimeUse();
    const scramble = (currentMetrics.time_scramble_decay || {}).buckets || [];
    if (!scramble.some((b) => b.moves)) {
      emptyChart("chart-scramble-decay", "These games carry no clock annotations.");
    } else {
      clearEmpty("chart-scramble-decay");
      renderChart("chart-scramble-decay", {
        type: "line",
        data: {
          labels: scramble.map((b) => b.label),
          datasets: [
            {
              label: "Win% lost per move",
              data: scramble.map((b) => Number(b.delta_w_per_move.toFixed(2))),
              borderColor: C.bad,
              backgroundColor: "rgba(224, 68, 58, 0.16)",
              fill: true,
              tension: 0.3,
              pointRadius: 4,
              yAxisID: "y",
            },
            {
              label: "Blunder rate %",
              data: scramble.map((b) => Number((b.blunder_rate * 100).toFixed(2))),
              borderColor: C.warn,
              backgroundColor: "transparent",
              borderDash: [5, 4],
              tension: 0.3,
              pointRadius: 3,
              yAxisID: "y1",
            },
          ],
        },
        options: {
          ...baseOptions({ legend: true }),
          scales: {
            x: { grid: { color: C.grid }, ticks: { color: C.mute, font: { size: 10 } } },
            y: { position: "left", min: 0, grid: { color: C.grid }, ticks: { color: C.mute, font: { size: 10 } } },
            y1: { position: "right", min: 0, grid: { display: false }, ticks: { color: C.warn, font: { size: 10 }, callback: (v) => `${v}%` } },
          },
        },
      });
    }

    const tier3 = currentMetrics.tier3 || {};
    const sessionIdx = (tier3.by_session_index || []).slice(0, 8);
    if (!sessionIdx.length) {
      emptyChart("chart-session-tilt", "Not enough timestamped games to split sessions.");
    } else {
      clearEmpty("chart-session-tilt");
      renderChart("chart-session-tilt", {
        type: "bar",
        data: {
          labels: sessionIdx.map((s) => `#${s.game_index}`),
          datasets: [{
            data: sessionIdx.map((s) => Math.round((s.win_rate || 0) * 100)),
            backgroundColor: sessionIdx.map((_, i) =>
              i === 0 ? C.green : `rgba(87, 232, 63, ${Math.max(0.25, 0.8 - i * 0.1)})`),
            borderRadius: 5,
          }],
        },
        options: baseOptions({ yMin: 0, yMax: 100, ySuffix: "%" }),
      });
    }

    const after = tier3.after_loss || {};
    const overallWin = agg.games ? agg.wins / agg.games : null;
    setHtml("body-after-loss",
      after.n
        ? `<div class="stat-row">` +
            `<div class="stat"><b class="${after.win_rate < (overallWin || 0) - 0.1 ? "bad" : ""}">${pct(after.win_rate)}</b><span>After a loss</span></div>` +
            `<div class="stat"><b>${pct(overallWin)}</b><span>Overall</span></div>` +
          `</div>` +
          `<p>${after.n} games played immediately after a defeat` +
          (isNum(after.mean_accuracy) ? `, averaging ${num(after.mean_accuracy, 1)}% accuracy` : "") + `. ${escapeHtml(tiltText())}</p>` +
          `<p style="font-size:0.82rem;color:var(--ins-mute)">${tier3.sessions || 0} sessions detected (split on a 2h gap).</p>`
        : emptyBlock("No back-to-back games detected in this window.")
    );

    const hours = Object.keys(agg.byHour).map(Number).sort((a, b) => a - b);
    if (!hours.length) {
      emptyChart("chart-by-hour", "No timestamps on these games.");
    } else {
      clearEmpty("chart-by-hour");
      renderChart("chart-by-hour", {
        type: "bar",
        data: {
          labels: hours.map((h) => `${String(h).padStart(2, "0")}:00`),
          datasets: [
            {
              type: "bar",
              label: "Games",
              data: hours.map((h) => agg.byHour[h].n),
              backgroundColor: "rgba(93, 104, 119, 0.5)",
              borderRadius: 4,
              yAxisID: "y1",
            },
            {
              type: "line",
              label: "Accuracy %",
              data: hours.map((h) => {
                const b = agg.byHour[h];
                return b.accN ? Number((b.accSum / b.accN).toFixed(1)) : null;
              }),
              borderColor: C.green,
              backgroundColor: "transparent",
              tension: 0.3,
              pointRadius: 3,
              spanGaps: true,
              yAxisID: "y",
            },
          ],
        },
        options: {
          ...baseOptions({ legend: true }),
          scales: {
            x: { grid: { color: C.grid }, ticks: { color: C.mute, font: { size: 10 } } },
            y: { position: "left", grid: { color: C.grid }, ticks: { color: C.mute, font: { size: 10 }, callback: (v) => `${v}%` }, suggestedMin: 40, suggestedMax: 100 },
            y1: { position: "right", min: 0, grid: { display: false }, ticks: { color: C.mute, font: { size: 10 }, precision: 0 } },
          },
        },
      });
    }

    const lengths = tier3.by_session_length || {};
    const lengthKeys = Object.keys(lengths).filter((k) => lengths[k].n);
    setHtml("body-session-length",
      lengthKeys.length
        ? lengthKeys.map((k) => {
            const b = lengths[k];
            return barRow(b.label || titleCase(k), b.win_rate, b.n);
          }).join("") +
          `<p style="font-size:0.82rem;color:var(--ins-mute)">Win rate by how many games you played in one sitting.</p>`
        : emptyBlock("No session data.")
    );

    const bands = (currentMetrics.tier2 || {}).opponent_relative || [];
    const shown = bands.filter((b) => b.n);
    setHtml("body-opponent-bands",
      shown.length
        ? `<div class="table-scroll"><table class="dash-table">` +
          `<thead><tr><th>Opponent band</th><th class="num">Games</th><th>Win rate</th>` +
          `<th class="num">Opening</th><th class="num">Middlegame</th><th class="num">Endgame</th></tr></thead><tbody>` +
          shown.map((b) => {
            const byPhase = Object.fromEntries((b.phase_attribution || []).map((p) => [p.phase, p]));
            const cell = (p) => {
              const row = byPhase[p];
              if (!row || !row.moves) return `<td class="num dim">—</td>`;
              const v = row.delta_w_per_move;
              return `<td class="num" style="color:${v > 5 ? "var(--ins-bad)" : v > 3 ? "var(--ins-warn)" : "var(--ins-dim)"}">${num(v, 2)}</td>`;
            };
            return (
              `<tr><td class="strong">${escapeHtml(titleCase(b.band))} rated</td>` +
              `<td class="num">${b.n}</td>` +
              `<td><div class="bar-cell"><div class="track"><i style="width:${Math.round((b.win_rate || 0) * 100)}%"></i></div><b>${pct(b.win_rate)}</b></div></td>` +
              cell("opening") + cell("middlegame") + cell("endgame") +
              `</tr>`
            );
          }).join("") +
          `</tbody></table></div>` +
          `<p style="margin-top:10px;font-size:0.82rem;color:var(--ins-mute)">The last three columns are win% lost per move. "Similar" is within 100 points of your own rating.</p>`
        : emptyBlock("No rated opponents in this window.")
    );
  }

  // ── Section: Games ──────────────────────────────────────────────────────

  function renderGames() {
    const tbody = $("dash-games-tbody");
    if (!tbody) return;
    let rows = filteredFacts();

    if (gamesSearch) {
      rows = rows.filter((g) =>
        [g.opponent, g.eco, g.opening_name].some((v) =>
          String(v || "").toLowerCase().includes(gamesSearch))
      );
    }

    const { key, dir } = gamesSort;
    const mul = dir === "asc" ? 1 : -1;
    rows = rows.slice().sort((a, b) => {
      const av = a[key], bv = b[key];
      if (av === bv) return 0;
      if (av === null || av === undefined) return 1;
      if (bv === null || bv === undefined) return -1;
      return av > bv ? mul : -mul;
    });

    $("games-title").textContent = `${rows.length} game${rows.length === 1 ? "" : "s"}`;

    gamesTable.querySelectorAll("th[data-sort]").forEach((th) => {
      th.classList.remove("sorted-asc", "sorted-desc");
      if (th.dataset.sort === key) th.classList.add(dir === "asc" ? "sorted-asc" : "sorted-desc");
    });

    if (!rows.length) {
      tbody.innerHTML = `<tr><td colspan="11" class="dash-empty">No games match this selection.</td></tr>`;
      return;
    }

    tbody.innerHTML = rows.slice(0, 300).map((g) => {
      const outcomeCls = g.outcome === "win" ? "insights-pill--ok"
        : g.outcome === "loss" ? "insights-pill--err" : "insights-pill--busy";
      const miss = g.biggest_miss;
      return (
        `<tr>` +
        `<td class="dim">${escapeHtml(dateShort(g.played_at))}</td>` +
        `<td><span class="insights-pill">${escapeHtml(g.user_color === "white" ? "W" : "B")}</span></td>` +
        `<td><span class="strong">${escapeHtml(g.opponent)}</span> ` +
          `<span class="dim">${g.opponent_rating || "?"}${g.rating_band && g.rating_band !== "unknown" ? ` · ${escapeHtml(g.rating_band)}` : ""}</span></td>` +
        `<td class="dim">${escapeHtml(g.opening_name)}${g.eco && g.eco !== "Unknown" ? ` <span class="dim">(${escapeHtml(g.eco)})</span>` : ""}</td>` +
        `<td><span class="insights-pill ${outcomeCls}">${escapeHtml(g.result || "*")}</span></td>` +
        `<td class="num strong">${isNum(g.accuracy) ? `${num(g.accuracy, 1)}%` : "—"}</td>` +
        `<td class="num">${num(g.total_delta_w)}</td>` +
        `<td class="num" style="color:${g.blunders ? "var(--ins-bad)" : "var(--ins-mute)"}">${g.blunders}</td>` +
        `<td>${sparkline(g.sparkline, g.user_color)}</td>` +
        `<td>${miss && miss.san
            ? `<button type="button" class="row-btn" data-game-miss="${escapeHtml(g.game_id)}">${escapeHtml(miss.san)} · −${num(miss.delta_w)}</button>`
            : `<span class="dim">—</span>`}</td>` +
        `<td><button type="button" class="row-btn" data-review-game="${escapeHtml(g.game_id)}">Review</button></td>` +
        `</tr>`
      );
    }).join("");

    tbody.querySelectorAll("[data-review-game]").forEach((b) => {
      b.addEventListener("click", () => goReview(b.dataset.reviewGame));
    });
    tbody.querySelectorAll("[data-game-miss]").forEach((b) => {
      b.addEventListener("click", () => {
        const g = rows.find((r) => r.game_id === b.dataset.gameMiss);
        if (g && g.biggest_miss) {
          showPositionModal({
            ...g.biggest_miss,
            game_id: g.game_id,
            opponent: g.opponent,
            user_color: g.user_color,
          });
        }
      });
    });
  }

  /** Win% trajectory from the user's point of view, with a 50% midline. */
  function sparkline(points, color) {
    if (!points || points.length < 2) return `<span class="dim">—</span>`;
    const w = 92;
    const h = 22;
    const step = w / (points.length - 1);
    const flip = color === "black";
    const d = points.map((v, i) => {
      const value = flip ? 1 - v : v;
      const x = i * step;
      const y = h - Math.max(0, Math.min(1, value)) * h;
      return `${i === 0 ? "M" : "L"} ${x.toFixed(1)} ${y.toFixed(1)}`;
    }).join(" ");
    return (
      `<svg class="sparkline-svg" viewBox="0 0 ${w} ${h}" preserveAspectRatio="none">` +
      `<line class="sparkline-mid" x1="0" y1="${h / 2}" x2="${w}" y2="${h / 2}" />` +
      `<path class="sparkline-path" d="${d}" /></svg>`
    );
  }

  // ── Section: Practice set ───────────────────────────────────────────────

  function renderPractice() {
    const flags = currentMetrics.practice_flags || {};
    const items = flags.items || [];
    const again = view().repeats || [];
    const callout = $("practice-callout");
    callout.textContent = !items.length ? "" :
      `${items.length} positions from your own games where a much better move was there. ` +
      (again.length ? `${again.length} of them you got wrong more than once.` : "They come back until you know them.");

    const grid = $("dash-practice-grid");
    if (!grid) return;
    if (!items.length) {
      grid.innerHTML = emptyBlock("No costly mistakes in this report. A good sign.");
      return;
    }

    grid.innerHTML = items.slice(0, 24).map((it, idx) => {
      const findable = isNum(it.findability);
      return (
        `<button type="button" class="practice-card" data-practice-idx="${idx}">` +
        `<div class="practice-card-head">` +
          `<span>${escapeHtml(it.san || it.move_uci || "?")}</span>` +
          `<span class="practice-card-badge">−${num(it.delta_w)} win%</span>` +
        `</div>` +
        `<div class="practice-card-meta">` +
          `${it.opponent ? `vs ${escapeHtml(it.opponent)} · ` : ""}move ${Math.ceil((it.ply || 0) / 2)}` +
          (it.tags && it.tags.length ? ` · ${escapeHtml(it.tags.map(titleCase).join(", ").toLowerCase())}` : "") +
        `</div>` +
        (findable ? `<span class="practice-card-find">${it.findability > 60 ? "Within reach at your level" : "Hard to see at your level"}</span>` : "") +
        `</button>`
      );
    }).join("");

    grid.querySelectorAll("[data-practice-idx]").forEach((card) => {
      card.addEventListener("click", () => {
        const item = items[Number(card.dataset.practiceIdx)];
        if (item) showPositionModal(item);
      });
    });
  }

  // ── Position modal ──────────────────────────────────────────────────────

  function showPositionModal(item) {
    if (!modalOverlay) return;
    const set = (id, text) => { const el = $(id); if (el) el.textContent = text; };

    set("modal-eyebrow", `${item.opponent ? `vs ${item.opponent}, move` : "Move"} ${Math.ceil((item.ply || 0) / 2)}`);
    set("modal-title", `${item.san || item.move_uci || "Position"} · ${num(item.delta_w)} win% lost`);
    set("modal-move-played", item.san || item.move_uci || "—");
    set("modal-move-best", item.best_san || item.best_uci || "—");
    set("modal-delta-w", `${num(item.delta_w)}`);
    set("modal-findability", isNum(item.findability) ? `${item.findability} of 100` : "Needs a full review");
    set("modal-volatility", isNum(item.volatility) ? `${num(item.volatility)} of 100` : "—");
    set("modal-caption", isNum(item.findability) && item.findability > 60
      ? "Players at your level usually find this one, so it is worth drilling."
      : "Open the game to see how the better move works.");

    const practiceBtn = $("modal-btn-practice");
    if (practiceBtn) practiceBtn.onclick = () => { hideModal(); goPractice("mistakes"); };
    const reviewBtn = $("modal-btn-review");
    if (reviewBtn) reviewBtn.onclick = () => { hideModal(); goReview(item.game_id, item.ply); };

    modalOverlay.classList.remove("hidden");
    modalOverlay.setAttribute("aria-hidden", "false");

    const boardEl = $("modal-board");
    if (boardEl && window.Chessground && item.fen) {
      const orientation = item.user_color === "black" ? "black" : "white";
      const config = { fen: item.fen, orientation, viewOnly: true, coordinates: false };
      if (item.best_uci && item.best_uci.length >= 4) {
        config.drawable = {
          autoShapes: [{
            orig: item.best_uci.slice(0, 2),
            dest: item.best_uci.slice(2, 4),
            brush: "green",
          }],
        };
      }
      if (!modalGround) modalGround = window.Chessground(boardEl, config);
      else modalGround.set(config);
    }
  }

  function hideModal() {
    if (!modalOverlay) return;
    modalOverlay.classList.add("hidden");
    modalOverlay.setAttribute("aria-hidden", "true");
  }

  const modalCloseBtn = $("modal-close");
  if (modalCloseBtn) modalCloseBtn.addEventListener("click", hideModal);
  if (modalOverlay) {
    modalOverlay.addEventListener("click", (e) => {
      if (e.target === modalOverlay) hideModal();
    });
  }

  // ── Loading a run into state ────────────────────────────────────────────

  /** A run stored before the current metric set exists — rebuildable for free. */
  function isStale(metrics) {
    return !metrics || !metrics.pro || !Array.isArray(metrics.game_explorer);
  }

  async function rebuildRun() {
    if (!activeRunId) return;
    setStatus("Bringing this report up to date…");
    try {
      const data = await api(`/api/insights/${activeRunId}/recompute`, { method: "POST" });
      if (data.metrics) adoptMetrics(data.metrics, currentRunMeta);
      setStatus(data.metrics ? "The report is up to date." : "This one cannot be updated. Make a new report.");
    } catch (err) {
      setStatus(err.message);
    }
  }

  function adoptMetrics(metrics, meta) {
    currentMetrics = metrics;
    currentRunMeta = meta || {};
    fillFilters();
    syncFormToRun(currentRunMeta);
    updateLauncher(metrics, meta);
    if (window.__postmortemAdopt) window.__postmortemAdopt(metrics, currentRunMeta);
    if (dashboard && !dashboard.classList.contains("hidden")) renderDashboard();
  }

  // The form is also the controls for the report on screen: "Refresh" reruns
  // whatever the fields say. Leaving it on the defaults while a 7-day rapid
  // report is loaded means Refresh quietly produces a different report.
  function syncFormToRun(meta) {
    if (!meta) return;
    const handle = meta.handle || meta.chesscom_handle || "";
    if (usernameEl && handle) usernameEl.value = handle;
    if (sourceEl && meta.source) sourceEl.value = meta.source;
    const days = String(meta.window_days ?? "");
    if (windowEl && days && [...windowEl.options].some((o) => o.value === days)) {
      windowEl.value = days;
    }
    const tc = String(meta.time_class || "").toLowerCase();
    if (timeClassEl && tc && [...timeClassEl.options].some((o) => o.value === tc)) {
      timeClassEl.value = tc;
    }
    ratedEl.value = meta.rated_only ? "1" : "";
  }

  const timeControls = (meta) =>
    (meta.time_class === "all" ? "every time control" : meta.time_class || "—") + (meta.rated_only ? ", rated only" : "");

  /** Games of the period that are not in the report, so its totals can be checked. */
  function skippedText({ abandoned_lost: left = 0, abandoned_other: won = 0, no_clock: noClock = 0, unrated = 0 }) {
    const games = (n) => `${n} game${n === 1 ? "" : "s"}`;
    const why = [
      left + won && `${games(left + won)} that ended because a player left${left ? ` (${left} time${left === 1 ? "" : "s"} it was you, a loss)` : ""}`,
      noClock && `${games(noClock)} without clock times`,
      unrated && `${unrated} unrated ${unrated === 1 ? "game" : "games"}`,
    ].filter(Boolean);
    return why.length ? `Not in this report: ${why.join(", ")}.` : "";
  }

  function updateLauncher(metrics, meta) {
    const agg = aggregate(facts());
    const games = agg.games;
    const flagCount = (metrics.practice_flags && metrics.practice_flags.count) || 0;
    dashPractice.disabled = flagCount <= 0;
    refreshBtn.disabled = generating || !activeRunId;
    readyCard.classList.remove("hidden");

    const verdict = (metrics.narrative && metrics.narrative.verdict) || {};
    const period = { 7: "last 7 days", 30: "last 30 days", 90: "last 3 months", 365: "last year" };
    readySub.textContent = [
      (meta.handle || meta.chesscom_handle) && `${meta.handle || meta.chesscom_handle} on ${sourceLabel(meta.source)}`,
      period[meta.window_days], timeControls(meta),
    ].filter(Boolean).join(" · ");
    readyTitle.textContent = games
      ? (typeof verdict.headline === "string" && verdict.headline) || `${games} games`
      : "No games in this period";
    readyLeak.textContent = games ? verdict.diagnosis || "" : "Choose a longer period or another time control below.";
    const skipped = skippedText(metrics.games_skipped || {});
    $("insights-skipped").textContent = skipped;
    $("insights-skipped").classList.toggle("hidden", !skipped);
    readyStats.innerHTML = games
      ? [
        [`${agg.wins}–${agg.draws}–${agg.losses}`, "Won, drawn, lost"],
        [isNum(agg.accuracy.mean) ? `${num(agg.accuracy.mean, 1)}%` : "—", "Accuracy"],
        [num(100 * agg.blunders / (agg.userMoves || 1), 1), "Blunders per 100 moves"],
      ].map(([v, label]) => `<div class="rs"><b>${v}</b><span>${label}</span></div>`).join("")
      : "";
    [playBtn, openBtn, planBtn, deepBtn].forEach((b) => b.classList.toggle("hidden", !games));
    playBtn.onclick = () => playReport();
    openBtn.onclick = () => openStory("verdict");
    planBtn.onclick = openPlan;
    deepBtn.onclick = () => openDashboard();
    showFirstAction(metrics, games);
    if (window.__insightsCinema) window.__insightsCinema.adopt(metrics, meta);
    if (window.__studyPlanAdopt) window.__studyPlanAdopt(metrics, meta);
    if (window.__insightsAnswers) window.__insightsAnswers(metrics, meta);
  }

  /** The first drill of the first block in the plan: one thing to click. */
  function showFirstAction(metrics, games) {
    const block = games ? ((metrics.study_plan || {}).blocks || [])[0] : null;
    const drill = block && (block.drills || []).find((d) => d.route || d.game_id);
    firstBtn.closest(".insights-ready-cta").classList.toggle("hidden", !games);
    if (!drill) {
      $("insights-first-title").textContent = "Play a few more games";
      $("insights-first-why").textContent = "There is not enough here yet to say what to work on.";
      firstBtn.textContent = "Solve puzzles meanwhile";
      firstBtn.onclick = () => goPractice("puzzles");
      return;
    }
    $("insights-first-title").textContent = block.title;
    $("insights-first-why").textContent = block.why;
    firstBtn.textContent = drill.minutes ? `Start · ${drill.minutes} min` : "Start";
    firstBtn.onclick = () => (drill.route
      ? window.__shellNavigate(drill.route) : goReview(drill.game_id, drill.ply));
  }

  // ── Runs list ───────────────────────────────────────────────────────────

  // A raw Python error is not a message to a player: keep it on hover.
  function runErrorText(detail) {
    const raw = String(detail || "").trim();
    if (!raw || /^[A-Za-z_.]*(Error|Exception)\b/.test(raw) || raw.includes("Traceback")) {
      return "This report stopped before it was finished.";
    }
    return raw.length > 160 ? `${raw.slice(0, 157)}…` : raw;
  }

  const isRunning = (run) => ["pending", "running"].includes(run.status);

  /** Load the list. Returns it, or null when it could not be loaded. */
  async function loadRuns() {
    let runs;
    try {
      runs = (await api("/api/insights?limit=10")).runs || [];
    } catch (err) {
      runList.innerHTML = `<li class="insights-empty">${escapeHtml(err.message)}</li>`;
      return null;
    }
    runCountEl.textContent = runs.length >= 10 ? "The 10 newest are kept" : "";
    runList.innerHTML = runs.length ? runs.map((r) => {
      const failed = r.status === "error";
      const state = failed ? "Stopped" : isRunning(r) ? `${Math.round((r.progress || 0) * 100)}%` : dateShort(r.created_at);
      return (
        `<li class="${failed ? "is-error" : ""}${activeRunId === r.run_id ? " is-active" : ""}">` +
        `<button type="button" data-run-id="${escapeHtml(r.run_id)}"${isRunning(r) ? " disabled" : ""}>` +
        `<span class="run-title">${escapeHtml(r.handle || "—")}<small>${escapeHtml(state)}</small></span>` +
        `<span class="meta">${escapeHtml(sourceLabel(r.source))} · ${r.window_days} days · ` +
        `${escapeHtml(timeControls(r))} · ${r.games_analyzed ?? 0} games</span>` +
        (failed ? `<span class="run-error" title="${escapeHtml(r.detail || "")}">${escapeHtml(runErrorText(r.detail))} Open to try again.</span>` : "") +
        `</button></li>`
      );
    }).join("") : '<li class="insights-empty">No reports yet.</li>';
    runList.querySelectorAll("[data-run-id]").forEach((btn) => btn.addEventListener("click", () => {
      const run = runs.find((r) => r.run_id === btn.dataset.runId);
      if (run.status === "error") {
        syncFormToRun(run);
        setStatus("The settings of that report are back in the form. Press New report to try again.");
        usernameEl.focus();
        return;
      }
      loadRun(run.run_id).then((data) => { if (data) readyCard.scrollIntoView({ block: "center" }); });
    }));
    return runs;
  }

  async function loadRun(runId) {
    if (!runId) return null;
    try {
      const data = await api(`/api/insights/${runId}`);
      if (!data.metrics) {
        setStatus("That report is not finished yet.");
        return data;
      }
      adoptRun(runId, data);
      return data;
    } catch (err) {
      setStatus(err.message);
      return null;
    }
  }

  function adoptRun(runId, data) {
    activeRunId = runId;
    runList.querySelectorAll("[data-run-id]").forEach((el) =>
      el.closest("li").classList.toggle("is-active", el.dataset.runId === runId));
    adoptMetrics(data.metrics, data);
    setDashHeader(data);
    renderHistory();
  }

  // ── From report to report ───────────────────────────────────────────────

  async function loadHistory() {
    try { reports = (await api("/api/insights/history")).reports || []; } catch { reports = []; }
    renderHistory();
  }

  /** Only reports about the same account and time control can be compared. */
  function renderHistory() {
    const m = currentRunMeta;
    const rows = reports.filter((r) => r.handle === (m.handle || m.chesscom_handle)
      && r.source === m.source && r.time_class === m.time_class && r.rated_only === m.rated_only);
    $("insights-history").classList.toggle("hidden", rows.length < 2);
    if (rows.length < 2) return;
    const key = historyMetric.value;
    const value = (r) => (isNum(r[key]) ? Number((key === "score_pct" ? r[key] * 100 : r[key]).toFixed(1)) : null);
    const suffix = key === "score_pct" || key === "accuracy" ? "%" : "";
    renderChart("chart-history", {
      type: "line",
      data: {
        labels: rows.map((r) => dateShort(r.created_at)),
        datasets: [{
          data: rows.map(value), borderColor: C.green, backgroundColor: "transparent",
          tension: 0.2, pointRadius: 5, spanGaps: true,
        }],
      },
      options: baseOptions({
        ySuffix: suffix,
        tooltip: {
          label: (ctx) => `${historyMetric.selectedOptions[0].textContent}: ${ctx.parsed.y}${suffix}`,
          afterLabel: (ctx) => `${rows[ctx.dataIndex].games} games, last ${rows[ctx.dataIndex].window_days} days`,
        },
      }),
    });
  }
  historyMetric.addEventListener("change", renderHistory);

  function setDashHeader(meta) {
    if (dashHandle) dashHandle.textContent = (meta && (meta.handle || meta.chesscom_handle)) || "Insights";
    if (dashChips) {
      dashChips.innerHTML = [
        sourceLabel(meta && meta.source),
        `${(meta && meta.window_days) || "?"} days`,
        timeControls(meta || {}),
        `${facts().length || (meta && meta.games_analyzed) || 0} games`,
      ].map((c) => `<span>${escapeHtml(c)}</span>`).join("");
    }
  }

  /**
   * What to show on arrival: the newest finished report, and if another one is
   * still being made, its progress next to it. Making a report never hides the
   * last one.
   */
  async function arrive(wanted) {
    const [runs] = await Promise.all([loadRuns(), loadHistory(), prefillForm()]);
    if (!runs) return null;
    const making = runs.find(isRunning);
    if (making && !generating) follow(making);
    const newest = runs.find((r) => r.has_report && r.status === "complete");
    if (wanted) return loadRun(wanted);
    if (currentMetrics && activeRunId && runs.some((r) => r.run_id === activeRunId)) return null;
    if (newest) return loadRun(newest.run_id);
    if (!making) setStatus("Enter your username and press New report. A month of blitz takes a few minutes.");
    return null;
  }

  /** The accounts saved in the profile, so nobody types their name twice. */
  async function prefillForm() {
    if (usernameEl.value) return;
    const saved = window.ChessMax.profile || await api("/api/profile").catch(() => ({}));
    const names = { chesscom: saved.chesscom_username, lichess: saved.lichess_username };
    const fill = () => { usernameEl.value = names[sourceEl.value] || ""; };
    if (!names.chesscom && names.lichess) sourceEl.value = "lichess";
    if (!usernameEl.value) fill();
    sourceEl.onchange = () => {
      if (!usernameEl.value || Object.values(names).includes(usernameEl.value)) fill();
    };
  }

  // ── Making a report ─────────────────────────────────────────────────────

  function generate() {
    const handle = usernameEl.value.trim();
    if (!handle) {
      setStatus("Enter a username first.");
      usernameEl.focus();
      return;
    }
    make(() => api("/api/insights", {
      method: "POST",
      body: {
        handle, source: sourceEl.value,
        window_days: Number(windowEl.value), time_class: timeClassEl.value,
        rated_only: ratedEl.value === "1",
      },
    }), { handle, source: sourceEl.value });
  }

  /** The open report again, with the games played since. Ignores the form. */
  function refreshRun() {
    make(() => api(`/api/insights/${activeRunId}/refresh`, { method: "POST" }), currentRunMeta);
  }

  async function make(start, who) {
    if (generating) return;
    setBusy(true);
    capNote.classList.add("hidden");
    setStatus("Starting…");
    if (window.__insightsForge) {
      // Closing the screen only hides it: the report is still being made.
      window.__insightsForge.open(who, { onBackground: () => {} });
    }
    try {
      const { run_id: runId } = await start();
      await pollRun(runId);
    } catch (err) {
      setStatus(err.message);
      if (window.__insightsForge) window.__insightsForge.fail(err.message);
    } finally {
      setBusy(false);
      loadRuns();
    }
  }

  /** Pick up a report that was already being made when the page opened. */
  async function follow(run) {
    setBusy(true);
    try {
      await pollRun(run.run_id);
    } catch (err) {
      setStatus(err.message);
    } finally {
      setBusy(false);
      loadRuns();
    }
  }

  async function pollRun(runId) {
    let misses = 0;
    for (;;) {
      let data = null;
      try {
        data = await api(`/api/insights/${runId}`);
        misses = 0;
      } catch (err) {
        // One dropped request should not end the wait.
        misses += 1;
        if (misses >= 5 || (err.status && err.status < 500)) throw err;
      }
      if (data) {
        if (data.status === "error") throw new Error(runErrorText(data.detail));
        capNote.classList.toggle("hidden", !data.games_capped);
        const progress = Math.round((data.progress || 0) * 100);
        setProgress(progress);
        if (window.__insightsForge) window.__insightsForge.update(data);
        if (data.status === "complete" && data.metrics) {
          adoptRun(runId, data);
          loadHistory();
          setStatus(`Your report on ${facts().length} games is ready.`);
          scheduleRecompute(runId);
          if (window.__insightsForge && window.__insightsForge.isOpen()) {
            window.__insightsForge.ready(`${data.games_analyzed || 0} games analyzed`, () => playReport());
          }
          return;
        }
        setStatus(data.games_total
          ? `Making your report: ${data.games_analyzed || 0} of ${data.games_total} games (${progress}%). You can leave this page.`
          : "Making your report: fetching your games. You can leave this page.");
      }
      await new Promise((r) => setTimeout(r, 1500));
    }
  }

  /** Full-tier upgrades land after the run completes; fold them in when they do. */
  function scheduleRecompute(runId) {
    const queued = currentMetrics
      && currentMetrics.practice_flags
      && currentMetrics.practice_flags.full_tier_queued;
    if (!queued) return;
    setTimeout(async () => {
      try {
        const data = await api(`/api/insights/${runId}/recompute`, { method: "POST" });
        if (data.metrics && activeRunId === runId) adoptMetrics(data.metrics, currentRunMeta);
      } catch {
        /* best effort */
      }
    }, 12000);
  }

  // ── Init ────────────────────────────────────────────────────────────────

  if (form) {
    form.addEventListener("submit", (e) => {
      e.preventDefault();
      generate();
    });
  }
  if (refreshBtn) refreshBtn.addEventListener("click", refreshRun);

  // The shell calls this on every route change; closing the overlay on exit
  // keeps the body scroll lock from leaking into the other tabs.
  window.__insightsSetActive = (active, path) => {
    if (active) {
      const here = path || window.location.pathname;
      const wanted = String(here).match(/^\/insights\/([^/]+)\//);
      if (wanted && (!currentMetrics || activeRunId !== wanted[1])) {
        arrive(wanted[1]).then((data) => { if (data && data.metrics) routeDeepLink(here); });
        return;
      }
      if (!currentMetrics) arrive();
      else if (!generating) loadRuns();
      routeDeepLink(here);
    } else {
      closeDashboard();
      if (window.__postmortemClose) window.__postmortemClose({ silent: true });
      if (window.__studyPlanClose) window.__studyPlanClose({ silent: true });
      if (window.__insightsCinema) window.__insightsCinema.close();
      if (window.__insightsForge) window.__insightsForge.close();
    }
  };

  /**
   * Hand one /insights/:id/... deep link to whichever surface owns it. The film
   * claims first, then the plan, then the story — each returns falsy for a path
   * that is not its own, so a missing script is a no-op rather than a 404 page.
   */
  function routeDeepLink(here) {
    if (window.__insightsCinema && window.__insightsCinema.route(here)) return;
    if (window.__studyPlanRoute && window.__studyPlanRoute(here)) {
      openPlan();
      return;
    }
    if (window.__postmortemRoute) window.__postmortemRoute(here);
  }

  window.__insightsCloseDeepDive = closeDashboard;
  window.__insightsLoadRun = loadRun;
  window.__insightsActiveRunId = () => activeRunId;
  window.__insightsOpenDeepDive = openDashboard;
  window.__insightsOpenStory = openStory;
  window.__insightsPlayReport = playReport;
  window.__insightsShowPosition = showPositionModal;
  window.__insightsGoPractice = goPractice;
  window.__insightsGoReview = goReview;

})();
