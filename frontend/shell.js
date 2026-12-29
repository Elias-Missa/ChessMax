/* ChessMax shell: which address shows what, the navigation around it, and
 * loading a section's code the first time it is opened. */

const { api } = window.ChessMax;
const VENDOR = "/static/vendor/js";

/* Each section: the element it lives in, the scripts it needs (in order), and
 * how to tell it that it is shown or hidden. `open` pages work signed out. */
const BOARD = ["/static/vendor/lichess/chessground.iife.js", `${VENDOR}/chess.js`];
const CHART = `${VENDOR}/chart.umd.min.js`;
const APPS = {
  home: {
    root: "home-root", open: true,
    scripts: [...BOARD, "/static/home/opera.js", "/static/home/app.js"], modules: ["/static/home/try.js"],
    show: () => window.__homeSetActive(true), hide: () => window.__homeSetActive(false),
  },
  today: {
    root: "today-root", scripts: BOARD, modules: ["/static/today/app.js"],
    show: (_, query) => window.__todayShow(query), hide: () => window.__todayHide(),
  },
  profile: { root: "profile-root", modules: ["/static/profile/app.js"], show: () => window.__profileShow() },
  puzzles: {
    root: "puzzles-root", scripts: [CHART], modules: ["/static/trainer/main.js"],
    show: (route, query) => window.__puzzlesSwitchTab(route.tab, query),
    hide: () => window.__puzzlesDeactivate(),
  },
  vol: {
    root: "vol-root", open: true,
    scripts: [
      BOARD[0], "/static/vendor/lichess/chessboard-adapter.js", BOARD[1], CHART,
      `${VENDOR}/idb.js`, `${VENDOR}/jszip.min.js`, "/static/vol/review-ui.js",
    ],
    modules: ["/static/vol/app.js"],
    show: (route, query) => window.__volShow(route.tab, query),
  },
  insights: {
    root: "insights-root",
    scripts: [
      ...BOARD, CHART,
      `${VENDOR}/gsap/gsap.min.js`, `${VENDOR}/gsap/Observer.min.js`,
      `${VENDOR}/gsap/SplitText.min.js`, `${VENDOR}/gsap/DrawSVGPlugin.min.js`,
      "/static/insights/app.js", "/static/insights/postmortem.js",
      // cinema.js publishes what cinema-film.js needs, so the order matters.
      "/static/insights/cinema.js", "/static/insights/cinema-film.js",
      "/static/insights/answers.js",
    ],
    show: (route) => window.__insightsSetActive(true, route.path),
    hide: () => window.__insightsSetActive(false),
  },
  openings: {
    root: "openings-root", scripts: BOARD, modules: ["/static/openings/app.js"],
    show: (route, query) => window.__openingsShow(route.tab.slice(3), query),
    hide: () => window.__openingsHide(),
  },
  elo: {
    root: "elo-root", scripts: [...BOARD, "/static/duels/duels.js"],
    show: () => window.__eloSetActive(true), hide: () => window.__eloSetActive(false),
  },
  eval: {
    root: "eval-root", scripts: [...BOARD, "/static/duels/duels.js"],
    show: () => window.__evalSetActive(true), hide: () => window.__evalSetActive(false),
  },
  dev: {
    root: "dev-root", scripts: [...BOARD, "/static/dev/app.js"],
    show: () => window.__devSetActive(true), hide: () => window.__devSetActive(false),
  },
};

const row = (path, app, tab, top) => ({ path, app, tab, top });
const ROUTES = [
  row("/", "home", "home", "home"),
  row("/profile", "profile", "profile", "profile"),
  row("/session", "puzzles", "session", "home"),
  row("/openings", "openings", "op-home", "openings"),
  row("/openings/build", "openings", "op-build", "openings"),
  row("/openings/practice", "openings", "op-practice", "openings"),
  row("/openings/games", "openings", "op-games", "openings"),
  row("/openings/import", "openings", "op-import", "openings"),
  row("/openings/map", "openings", "op-map", "openings"),
  row("/openings/opponent", "openings", "op-opponent", "openings"),
  row("/puzzles", "puzzles", "train", "puzzles"),
  row("/training", "puzzles", "hub", "training"),
  row("/training/practice", "puzzles", "practice", "training"),
  row("/training/mistakes", "puzzles", "mistakes", "training"),
  row("/training/debrief", "puzzles", "debrief", "training"),
  row("/training/safe", "puzzles", "safe", "training"),
  row("/training/twins", "puzzles", "twins", "training"),
  row("/training/thinking", "puzzles", "thinking", "training"),
  row("/training/plans", "puzzles", "plans", "training"),
  row("/training/lessons", "puzzles", "lessons", "training"),
  row("/training/endgame", "puzzles", "endgame", "training"),
  row("/training/forced", "puzzles", "forced", "training"),
  row("/training/eval-hold", "puzzles", "evalhold", "training"),
  row("/training/defense", "puzzles", "defense", "training"),
  row("/training/guess-eval", "puzzles", "guess", "training"),
  row("/training/playout", "puzzles", "playout", "training"),
  row("/training/stats", "puzzles", "stats", "insights"),
  row("/game-review", "vol", "game", "game-review"),
  row("/game-review/editor", "vol", "editor", "game-review"),
  row("/game-review/library", "vol", "library", "game-review"),
  row("/game-review/why", "vol", "about", "game-review"),
  row("/insights", "insights", "insights", "insights"),
  row("/duels", "elo", "eloduels", "duels"),
  row("/duels/elo", "elo", "eloduels", "duels"),
  row("/duels/eval", "eval", "evalduels", "duels"),
  // The last game, looked back on as the first part of a session.
  row("/session/look", "puzzles", "debrief", "home"),
  row("/session/lesson", "puzzles", "lessons", "home"),
  row("/session/twin", "puzzles", "twins", "home"),
  row("/session/think", "puzzles", "thinking", "home"),
  // Older addresses, kept so saved links still work.
  row("/daily", "home", "home", "home"),
  row("/daily/repertoire", "openings", "op-home", "openings"),
  row("/guess-the-elo", "elo", "eloduels", "duels"),
  row("/guess-the-eval", "eval", "evalduels", "duels"),
  row("/dev", "dev", "dev", "dev"),
];
const SECTIONS = ["/openings", "/insights", "/training", "/game-review", "/duels"];
const SUBNAVS = {
  openings: "openings-subnav", training: "training-subnav", "game-review": "game-review-subnav",
  insights: "insights-subnav", duels: "duels-subnav",
};

const el = (id) => document.getElementById(id);
const extra = el("shell-extra");
const more = el("shell-more");
const loading = el("shell-loading");

let shown = null; // the app on screen
let latest = 0;
let signedIn = false;

function matchRoute(pathname) {
  const path = pathname.replace(/\/+$/, "") || "/";
  const exact = ROUTES.find((r) => r.path === path);
  if (exact) return exact.app === "home" && signedIn ? { ...exact, app: "today" } : exact;
  const section = SECTIONS.find((s) => path.startsWith(`${s}/`));
  return section ? { ...ROUTES.find((r) => r.path === section), path } : matchRoute("/");
}

// ── Loading ──────────────────────────────────────────────────────────────

const loadedScripts = new Map();
function loadScript(src) {
  if (!loadedScripts.has(src)) {
    loadedScripts.set(src, new Promise((resolve, reject) => {
      const tag = document.createElement("script");
      tag.src = src;
      tag.onload = resolve;
      tag.onerror = () => {
        loadedScripts.delete(src);
        tag.remove();
        reject(new Error("Part of the page did not load. Check the connection and try again."));
      };
      document.head.append(tag);
    }));
  }
  return loadedScripts.get(src);
}

// Activate styles in their original cascade order, before any board measures
// its host. A failed request can be retried by reopening that section.
const styles = new Map();
function loadStyle(node) {
  if (!styles.has(node)) {
    styles.set(node, new Promise((resolve, reject) => {
      node.onload = resolve;
      node.onerror = () => {
        styles.delete(node);
        node.removeAttribute("href");
        reject(new Error("Styles could not load. Check your connection and try again."));
      };
      node.href = node.dataset.href;
    }));
  }
  return styles.get(node);
}

/** Loads a section's code once. Scripts run in order; downloads start together. */
async function ready(name) {
  const { scripts = [], modules = [] } = APPS[name];
  for (const src of scripts) {
    if (loadedScripts.has(src)) continue;
    const hint = document.createElement("link");
    Object.assign(hint, { rel: "preload", as: "script", href: src });
    document.head.append(hint);
  }
  const sheets = document.querySelectorAll(`link[data-section~="${name}"]`);
  await Promise.all(Array.from(sheets, loadStyle));
  for (const src of scripts) await loadScript(src);
  for (const src of modules) await import(src);
}

// ── Showing a page ───────────────────────────────────────────────────────

async function apply(route, query) {
  const turn = ++latest;
  highlight(route);
  const app = APPS[route.app];
  const locked = !signedIn && !app.open;
  // The first page leaves the form alone: it may have been opened while this loaded.
  if (locked || turn > 1) window.ChessMax.setSignInShown(locked);
  if (locked) return;

  const slow = setTimeout(() => loading.classList.remove("hidden"), 150);
  try {
    await ready(route.app);
  } catch (error) {
    if (turn === latest) bootError(error.message);
    return;
  } finally {
    clearTimeout(slow);
    loading.classList.add("hidden");
  }
  if (turn !== latest) return; // another page was opened while this one loaded
  if (shown && shown !== route.app && APPS[shown].hide) APPS[shown].hide();
  for (const [name, { root }] of Object.entries(APPS)) el(root).classList.toggle("hidden", name !== route.app);
  const changed = shown !== route.app;
  shown = route.app;
  if (changed) window.scrollTo(0, 0);
  app.show(route, query);
  requestAnimationFrame(() => {
    window.dispatchEvent(new Event("resize"));
    document.body.dispatchEvent(new Event("chessground.resize"));
  });
}

function mark(link, active) {
  link.classList.toggle("active", active);
  if (active) link.setAttribute("aria-current", "page");
  else link.removeAttribute("aria-current");
}

function highlight(route) {
  for (const link of document.querySelectorAll("[data-top]")) mark(link, link.dataset.top === route.top);
  mark(el("shell-user"), route.top === "profile");
  more.classList.toggle("active", Boolean(extra.querySelector(".active")));
  for (const [top, id] of Object.entries(SUBNAVS)) {
    const nav = el(id);
    nav.classList.toggle("hidden", top !== route.top);
    if (top !== route.top) continue;
    for (const link of nav.querySelectorAll("[data-tab]")) mark(link, link.dataset.tab === route.tab);
    const active = nav.querySelector(".active");
    if (active) nav.scrollLeft = active.offsetLeft - nav.clientWidth / 2 + active.offsetWidth / 2;
  }
  publishHeaderHeight();
}

function openMore(open) {
  extra.classList.toggle("is-open", open);
  more.setAttribute("aria-expanded", String(open));
}

/** `path` may carry a query string, which the page gets as URLSearchParams. */
function navigate(path, { push = true, replace = false } = {}) {
  const url = new URL(path, window.location.origin);
  // Not when the first page appears: "More" may have been tapped while it loaded.
  if (push || shown) openMore(false);
  if (push && url.pathname + url.search !== window.location.pathname + window.location.search) {
    history[replace ? "replaceState" : "pushState"]({}, "", url.pathname + url.search);
  }
  return apply(matchRoute(url.pathname), url.searchParams);
}

// Every link to one of our pages switches in place. A modified click still opens
// a new tab, because it is a real link.
document.addEventListener("click", (event) => {
  if (event.defaultPrevented || event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  const link = event.target.closest("a[href^='/']");
  if (!link || link.target || link.hasAttribute("download")) return;
  event.preventDefault();
  void navigate(link.getAttribute("href"));
});
window.addEventListener("popstate", () => {
  void navigate(window.location.pathname + window.location.search, { push: false });
});
more.addEventListener("click", () => openMore(!extra.classList.contains("is-open")));
document.addEventListener("click", (event) => {
  if (!event.target.closest(".shell-morebox")) openMore(false);
});
document.addEventListener("keydown", (event) => {
  if (event.key !== "Escape" || !extra.classList.contains("is-open")) return;
  openMore(false);
  more.focus();
});

/** A section moved to another of its own views: keep address and tabs in step. */
function follow(tab) {
  const route = ROUTES.find((r) => r.tab === tab);
  if (!route || shown !== route.app) return;
  // The same view can have a second address; stay on the one that was opened.
  const here = ROUTES.find((r) => r.path === window.location.pathname && r.tab === tab);
  if (here) { highlight(here); return; }
  highlight(route);
  if (window.location.pathname !== route.path) history.pushState({}, "", route.path);
}
window.__onPuzzlesTabChange = follow;

// ── What sections use from each other ────────────────────────────────────

window.__shellNavigate = navigate;
window.__shellReady = ready;

/** Open a stored game in Game Review, at a move when one is given. */
window.ChessMax.openReview = (gameId, ply) => navigate(
  `/game-review?game=${encodeURIComponent(gameId)}${ply ? `&ply=${Number(ply)}` : ""}`,
);
/** Review a PGN that is not stored yet. */
window.ChessMax.reviewPgn = async (pgn, color) => {
  await navigate("/game-review");
  return window.__volAnalyzePgn(pgn, color);
};

// ── Page furniture ───────────────────────────────────────────────────────

/** Things that stick below the header read its real height from here. On a phone
 * held sideways it scrolls away (touch.css), and then there is nothing to clear. */
function publishHeaderHeight() {
  const header = document.querySelector(".shell-header");
  const sticks = getComputedStyle(header).position !== "static";
  const height = sticks ? Math.round(header.getBoundingClientRect().height) : 0;
  document.documentElement.style.setProperty("--shell-header-h", `${height}px`);
  const nav = document.querySelector(".shell-subnav:not(.hidden)");
  document.documentElement.style.setProperty("--shell-subnav-h", `${nav && sticks ? nav.offsetHeight : 0}px`);
}
window.addEventListener("resize", publishHeaderHeight);
if (document.fonts) document.fonts.ready.then(publishHeaderHeight);

function bootError(text) {
  const box = el("bootError");
  box.textContent = text;
  box.classList.remove("hidden");
}

// ── Start ────────────────────────────────────────────────────────────────

const user = await window.ChessMax.authReady;
signedIn = Boolean(user);
if (signedIn) el("shell-first").textContent = "Today";
if (signedIn) {
  try {
    const profile = await window.ChessMax.syncProfile();
    el("dev-tab").classList.toggle("hidden", !profile.settings.dev_tools);
  } catch { /* the page works without the preferences */ }
}
publishHeaderHeight();
await navigate(window.location.pathname + window.location.search, { push: false });
if (signedIn) {
  void api("/api/sync", { method: "POST", body: { auto: true } }).catch(() => {});
}
