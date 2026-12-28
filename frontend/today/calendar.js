/* Your days: which ones had a session, and the run of days they make. */

const { api, localDay } = window.ChessMax;

const monthOf = (day) => day.slice(0, 7);
function shift(month, by) {
  const [y, m] = month.split("-").map(Number);
  const moved = new Date(y, m - 1 + by, 1);
  return `${moved.getFullYear()}-${String(moved.getMonth() + 1).padStart(2, "0")}`;
}
const inWords = (iso, options) => new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, options);
const count = (n) => `${n} day${n === 1 ? "" : "s"}`;

export async function calendar(host, signal, month = monthOf(localDay())) {
  let data;
  try {
    data = await api(`/api/today/calendar?month=${month}&day=${localDay()}`, { signal });
  } catch (error) {
    if (!signal.aborted) host.textContent = error.message;
    return;
  }
  if (signal.aborted) return;
  const byDay = new Map(data.days.map((d) => [d.day, d]));
  const free = new Set(data.streak.forgiven_days);
  // Weeks begin on Monday; JavaScript counts from Sunday.
  const lead = (new Date(`${data.first_day}T12:00:00`).getDay() + 6) % 7;
  const cells = Array.from({ length: Number(data.last_day.slice(8)) }, (_, i) => {
    const iso = `${month}-${String(i + 1).padStart(2, "0")}`;
    const did = byDay.get(iso);
    const time = did && `${Math.max(1, Math.round(did.seconds / 60))} minutes`;
    const what = did ? (did.complete ? `done, ${time}` : `${time}, not finished`) : free.has(iso) ? "your free day that week" : "nothing";
    const kind = did ? (did.complete ? "is-full" : "is-part") : free.has(iso) ? "is-free" : "";
    const label = `${inWords(iso, { day: "numeric", month: "long" })}: ${what}`;
    return `<li class="${kind}${iso === data.today ? " is-today" : ""}" title="${label}" aria-label="${label}">${i + 1}</li>`;
  }).join("");
  const { current, best } = data.streak;
  host.innerHTML = `<h2>Your days</h2>
    <p>${current ? `${count(current)} in a row${best > current ? `, ${best} at best` : ""}.` : "No days in a row yet."}
      One free day a week does not break it.</p>
    <div class="td-cal"><div class="td-cal-head">
      <button type="button" data-by="-1" aria-label="Previous month">‹</button>
      <strong>${inWords(data.first_day, { month: "long", year: "numeric" })}</strong>
      <button type="button" data-by="1" aria-label="Next month">›</button></div>
      <ol style="--lead:${lead + 1}">${cells}</ol></div>`;
  host.querySelectorAll("[data-by]").forEach((button) => {
    button.onclick = () => void calendar(host, signal, shift(month, Number(button.dataset.by)));
  });
}
