/* A board that belongs to a session but has a page of its own: closing it tells the
 * session how long it took, and leads back (server/today.py:ELSEWHERE). */

import { api, goTo, localDay } from "./core.js";

/** `item` comes from the address. Without one the exercise stands on its own. */
export async function backToSession(item, seconds) {
  // The address goes first: coming back to it must not close the item twice.
  history.replaceState({}, "", "/session");
  await api("/api/today/next", { method: "POST", body: { day: localDay(), after: Number(item), seconds } });
  goTo("/session");
}

/** A row of buttons under the board. `on` maps names to work; `show` picks and labels them. */
export function buttonRow(buttons, on, report) {
  const row = document.createElement("div");
  row.className = "answer-row";
  const made = new Map(Object.entries(buttons).map(([name, [kind, label]]) => {
    const button = document.createElement("button");
    button.type = "button";
    button.className = kind;
    button.textContent = label;
    button.dataset.do = name;
    row.append(button);
    return [name, button];
  }));
  let busy = false;
  row.addEventListener("click", async (event) => {
    const button = event.target.closest("button");
    if (!button || busy) return;
    busy = true;
    try { await on(button.dataset.do); } catch (error) { report(error.message); } finally { busy = false; }
  });
  return {
    row,
    show(...names) {
      made.forEach((button, name) => button.classList.toggle("hidden", !names.includes(name)));
      row.classList.toggle("hidden", !names.length);
    },
    label: (name, text) => { made.get(name).textContent = text; },
    enable: (name, yes) => { made.get(name).disabled = !yes; },
  };
}
