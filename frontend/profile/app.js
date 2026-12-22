/* Linked accounts and preferences, in one place. */

const { api, escapeHtml, savePrefs } = window.ChessMax;
const root = document.getElementById("profile-root");
const BOARDS = { green: "Green", brown: "Brown", blue: "Blue", grey: "Grey (high contrast)" };

root.innerHTML = `
  <main class="td-page td-narrow">
    <h1 class="td-title">Profile</h1>
    <p class="td-note" id="pfEmail"></p>
    <form class="td-card" id="pfAccounts">
      <h2>Your accounts</h2>
      <p>New games are fetched and reviewed when you open ChessMax.</p>
      <label class="td-field"><span>Chess.com name</span><input name="chesscom" autocomplete="off" spellcheck="false" /></label>
      <label class="td-field"><span>Lichess name</span><input name="lichess" autocomplete="off" spellcheck="false" /></label>
      <button class="td-button" type="submit">Save</button>
      <button class="td-link" type="button" id="pfSync">Get new games now</button>
      <p class="td-note" id="pfSyncStatus" role="status"></p>
    </form>
    <form class="td-card" id="pfPrefs">
      <h2>Preferences</h2>
      <label class="td-field"><span>Time zone</span><select name="timezone"></select></label>
      <label class="td-field"><span>Board</span><select name="board">${Object.entries(BOARDS).map(
        ([key, label]) => `<option value="${key}">${label}</option>`).join("")}</select></label>
      <label class="td-check"><input type="checkbox" name="sound" /> Play move sounds</label>
      <label class="td-check"><input type="checkbox" name="dev_tools" /> Show developer tools</label>
      <p class="td-note" id="pfPrefsStatus" role="status"></p>
    </form>
  </main>`;
const el = (id) => document.getElementById(id);
const accounts = el("pfAccounts");
const prefs = el("pfPrefs");

const zones = Intl.supportedValuesOf ? Intl.supportedValuesOf("timeZone") : [];
const own = Intl.DateTimeFormat().resolvedOptions().timeZone;
prefs.elements.timezone.innerHTML = [...new Set([own, "UTC", ...zones])]
  .map((zone) => `<option>${escapeHtml(zone)}</option>`).join("");

function syncText({ accounts: linked, running }) {
  if (!linked.length) return "No account linked yet.";
  return linked.map((a) => {
    if (running && a.status === "running") {
      return `${a.name}: ${a.total ? `reviewing game ${a.done} of ${a.total}` : "looking for new games"}…`;
    }
    if (a.status === "error") return `${a.name}: ${a.detail || "the last check failed"}`;
    return `${a.name}: ${a.last_synced_at
      ? `${a.new_games} new, checked ${new Date(a.last_synced_at).toLocaleString()}` : "not checked yet"}`;
  }).join(". ");
}

let timer = 0;
async function showSync(state) {
  clearTimeout(timer);
  el("pfSyncStatus").textContent = syncText(state);
  if (state.running && !root.classList.contains("hidden")) {
    timer = setTimeout(async () => showSync(await api("/api/sync").catch(() => ({ accounts: [] }))), 4000);
  }
}

const reporting = (status, work) => async (event) => {
  event.preventDefault();
  try { await work(event); } catch (error) { el(status).textContent = error.message; }
};

accounts.addEventListener("submit", reporting("pfSyncStatus", async () => {
  await api("/api/sync/accounts", {
    method: "PUT",
    body: { chesscom: accounts.elements.chesscom.value, lichess: accounts.elements.lichess.value },
  });
  await showSync(await api("/api/sync", { method: "POST", body: { auto: true } }));
}));
el("pfSync").addEventListener("click", reporting("pfSyncStatus", async () => {
  await showSync(await api("/api/sync", { method: "POST", body: {} }));
}));
prefs.addEventListener("change", reporting("pfPrefsStatus", async (event) => {
  const { name, value, checked, type } = event.target;
  if (name === "timezone") await api("/api/profile", { method: "PATCH", body: { timezone: value } });
  else await savePrefs({ [name]: type === "checkbox" ? checked : value });
  if (name === "dev_tools") el("dev-tab").classList.toggle("hidden", !checked);
  el("pfPrefsStatus").textContent = "Saved.";
}));

window.__profileShow = async () => {
  el("pfEmail").textContent = `Signed in as ${window.ChessMax.user.email || window.ChessMax.user.username}`;
  el("pfPrefsStatus").textContent = "";
  try {
    const [profile, sync] = await Promise.all([api("/api/profile"), api("/api/sync")]);
    accounts.elements.chesscom.value = profile.chesscom_username || "";
    accounts.elements.lichess.value = profile.lichess_username || "";
    prefs.elements.timezone.value = profile.timezone || own;
    prefs.elements.board.value = window.ChessMax.prefs.board;
    prefs.elements.sound.checked = window.ChessMax.prefs.sound !== false;
    prefs.elements.dev_tools.checked = Boolean(profile.settings.dev_tools);
    await showSync(sync);
  } catch (error) {
    el("pfSyncStatus").textContent = error.message;
  }
};
