/* Openings: build a repertoire, keep it in memory, and check it against real
 * games. This file shows the right view; each view has a file of its own and is
 * `{ enter(query), leave?() }`. */

import { buildView } from "./build.js";
import { gamesView } from "./games.js";
import { homeView } from "./home.js";
import { importView } from "./import.js";
import { mapView } from "./map.js";
import { opponentView } from "./opponent.js";
import { practiceView } from "./practice.js";

const root = document.getElementById("openings-root");
root.innerHTML = ["home", "build", "practice", "games", "import", "map", "opponent"]
  .map((name) => `<section class="op-view hidden" id="op-${name}"></section>`).join("");

const host = (name) => document.getElementById(`op-${name}`);
const makers = {
  home: homeView, build: buildView, practice: practiceView, games: gamesView,
  import: importView, map: mapView, opponent: opponentView,
};
const views = {};
let shown = null;

window.__openingsShow = async (name, query = new URLSearchParams()) => {
  if (shown && shown !== name) views[shown]?.leave?.();
  shown = name;
  for (const one of Object.keys(makers)) host(one).classList.toggle("hidden", one !== name);
  views[name] ??= makers[name](host(name));
  await views[name].enter(query);
};
window.__openingsHide = () => {
  if (shown) views[shown]?.leave?.();
  shown = null;
};
