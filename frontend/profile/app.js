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
      <label class="td-check"><input type="checkbox" name="arrows" /> Arrow colours that are easier to tell apart with colour blindness</label>
      <label class="td-check"><input type="checkbox" name="sound" /> Play move sounds</label>
      <label class="td-check"><input type="checkbox" name="dev_tools" /> Show developer tools</label>
      <p class="td-note" id="pfPrefsStatus" role="status"></p>
    </form>
    <form class="td-card" id="pfPush">
      <h2>Reminders</h2>
      <p id="pfPushAbout">A short message on this phone or computer, even when ChessMax is closed.</p>
      <button class="td-button" type="button" id="pfPushOn" hidden>Turn on for this device</button>
      <div id="pfPushSet" hidden>
        <label class="td-check"><input type="checkbox" name="after_game" /> After a game, when a move is worth looking back on</label>
        <label class="td-check"><input type="checkbox" name="daily" /> Every day, if I have not done my check-in</label>
        <label class="td-field"><span>Time</span><input name="time" type="time" value="19:00" required /></label>
        <ul class="td-devices" id="pfDevices"></ul>
        <button class="td-link" type="button" id="pfPushTest">Send a test</button>
      </div>
      <p class="td-note" id="pfPushStatus" role="status"></p>
    </form>
    <form class="td-card" id="pfReminder">
      <h2>Calendar entry</h2>
      <p>Another way to be reminded, which works without a connection. It adds a repeating entry to the calendar on your phone or computer. Delete it there to stop.</p>
      <label class="td-field"><span>Time</span><input name="time" type="time" value="19:00" required /></label>
      <button class="td-button" type="submit">Get the calendar file</button>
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
      ? `${a.new_games} new, checked ${new Date(a.last_synced_at).toLocaleString()}${a.detail ? `. ${a.detail.replace(/\.$/, "")}` : ""}` : "not checked yet"}`;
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
  else if (name === "arrows") await savePrefs({ arrows: checked ? "distinct" : null });
  else await savePrefs({ [name]: type === "checkbox" ? checked : value });
  if (name === "dev_tools") el("dev-tab").classList.toggle("hidden", !checked);
  el("pfPrefsStatus").textContent = "Saved.";
}));

// ── Reminders ────────────────────────────────────────────────────────────

const pushForm = el("pfPush");
const pushSay = (text) => { el("pfPushStatus").textContent = text; };
const iOS = /iPhone|iPad|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;

/** Why this device cannot show reminders, or "" when it can. */
function pushTrouble() {
  if (!window.isSecureContext) return "Reminders need a secure address, one that starts with https. This page was opened without it.";
  if (iOS && !installed) return "On an iPhone or iPad, add ChessMax to your Home Screen first: tap Share, then Add to Home Screen. Open it from there and turn reminders on.";
  if (!("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) return "This browser cannot show reminders.";
  if (Notification.permission === "denied") return "Notifications from ChessMax are blocked. Allow them in your browser’s settings for this site, then come back.";
  return "";
}

async function thisDevice() {
  const worker = await navigator.serviceWorker?.getRegistration();
  return worker?.pushManager ? worker.pushManager.getSubscription() : null;
}

async function paintPush(state) {
  const trouble = pushTrouble();
  const device = trouble ? null : await thisDevice().catch(() => null);
  const here = device && state.devices.some((d) => d.endpoint === device.endpoint);
  el("pfPushOn").hidden = Boolean(trouble || here);
  el("pfPushSet").hidden = !state.devices.length;
  if (trouble) pushSay(trouble);
  const { after_game: after, daily, time } = pushForm.elements;
  after.checked = state.settings.after_game;
  daily.checked = Boolean(state.settings.daily_at);
  if (state.settings.daily_at) time.value = state.settings.daily_at;
  time.disabled = !daily.checked;
  el("pfDevices").innerHTML = state.devices.map((d) => `<li><span>${escapeHtml(d.label)}${
    device && d.endpoint === device.endpoint ? " (this one)" : ""}</span>
    <button class="td-link" type="button" data-remove="${d.id}">Remove</button></li>`).join("");
}

function deviceName() {
  const agent = navigator.userAgent;
  const kind = [[/iPhone/, "iPhone"], [/iPad/, "iPad"], [/Android/, "Android"], [/Windows/, "Windows"], [/Mac/, iOS ? "iPad" : "Mac"], [/Linux/, "Linux"]]
    .find(([test]) => test.test(agent));
  const browser = [[/Edg/, "Edge"], [/Firefox/, "Firefox"], [/Chrome/, "Chrome"], [/Safari/, "Safari"]].find(([test]) => test.test(agent));
  return [browser?.[1], kind?.[1]].filter(Boolean).join(" on ") || "This device";
}

const keyBytes = (text) => Uint8Array.from(atob(text.replace(/-/g, "+").replace(/_/g, "/")), (c) => c.charCodeAt(0));

el("pfPushOn").addEventListener("click", reporting("pfPushStatus", async () => {
  // First, while the tap still counts as one: browsers only ask right after it.
  if (await Notification.requestPermission() !== "granted") {
    pushSay(pushTrouble() || "Reminders stay off until you allow notifications.");
    return;
  }
  pushSay("Turning on…");
  const state = await api("/api/reminders");
  const worker = await navigator.serviceWorker.ready;
  const options = { userVisibleOnly: true, applicationServerKey: keyBytes(state.public_key) };
  const device = await worker.pushManager.subscribe(options).catch(async () => {
    // An older subscription made with another key stands in the way.
    await (await worker.pushManager.getSubscription())?.unsubscribe();
    return worker.pushManager.subscribe(options);
  });
  const { endpoint, keys } = device.toJSON();
  let next = await api("/api/reminders/devices", { method: "POST", body: { endpoint, ...keys, label: deviceName() } });
  if (!next.settings.after_game && !next.settings.daily_at) {
    next = await api("/api/reminders", { method: "PUT", body: { after_game: true, daily_at: null } });
  }
  await paintPush(next);
  pushSay("On. You can send a test to see one.");
}));
pushForm.addEventListener("change", reporting("pfPushStatus", async () => {
  const { after_game: after, daily, time } = pushForm.elements;
  await paintPush(await api("/api/reminders", {
    method: "PUT", body: { after_game: after.checked, daily_at: daily.checked ? time.value || "19:00" : null },
  }));
  pushSay("Saved.");
}));
pushForm.addEventListener("submit", (event) => event.preventDefault());
el("pfDevices").addEventListener("click", reporting("pfPushStatus", async (event) => {
  const { remove } = event.target.dataset;
  if (!remove) return;
  await paintPush(await api(`/api/reminders/devices/${remove}`, { method: "DELETE" }));
  pushSay("Removed.");
}));
el("pfPushTest").addEventListener("click", reporting("pfPushStatus", async () => {
  const { sent } = await api("/api/reminders/test", { method: "POST" });
  pushSay(sent ? "Sent. It should arrive in a few seconds." : "It could not be delivered. Turn reminders off and on again on that device.");
}));

/** A calendar entry at that time every day, in whatever time zone the device is in. */
el("pfReminder").addEventListener("submit", (event) => {
  event.preventDefault();
  const pad = (n) => String(n).padStart(2, "0");
  const now = new Date();
  const start = `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}T${event.target.elements.time.value.replace(":", "")}00`;
  const text = [
    "BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//ChessMax//Reminder//EN", "BEGIN:VEVENT",
    `UID:daily-${now.getTime()}@chessmax`, `DTSTAMP:${now.toISOString().replace(/[-:]|\.\d+/g, "")}`,
    `DTSTART:${start}`, "DURATION:PT25M", "RRULE:FREQ=DAILY", "SUMMARY:Chess practice",
    `DESCRIPTION:${location.origin}/daily`, "BEGIN:VALARM", "ACTION:DISPLAY", "DESCRIPTION:Chess practice",
    "TRIGGER:PT0M", "END:VALARM", "END:VEVENT", "END:VCALENDAR", "",
  ].join("\r\n");
  const link = document.createElement("a");
  link.href = URL.createObjectURL(new Blob([text], { type: "text/calendar" }));
  link.download = "chess-practice.ics";
  link.click();
  setTimeout(() => URL.revokeObjectURL(link.href), 1000);
});

window.__profileShow = async () => {
  el("pfEmail").textContent = `Signed in as ${window.ChessMax.user.email || window.ChessMax.user.username}`;
  el("pfPrefsStatus").textContent = "";
  pushSay("");
  api("/api/reminders").then(paintPush).catch((error) => pushSay(error.message));
  try {
    const [profile, sync] = await Promise.all([api("/api/profile"), api("/api/sync")]);
    accounts.elements.chesscom.value = profile.chesscom_username || "";
    accounts.elements.lichess.value = profile.lichess_username || "";
    prefs.elements.timezone.value = profile.timezone || own;
    prefs.elements.board.value = window.ChessMax.prefs.board;
    prefs.elements.arrows.checked = window.ChessMax.prefs.arrows === "distinct";
    prefs.elements.sound.checked = window.ChessMax.prefs.sound !== false;
    prefs.elements.dev_tools.checked = Boolean(profile.settings.dev_tools);
    await showSync(sync);
  } catch (error) {
    el("pfSyncStatus").textContent = error.message;
  }
};
