/* The "Why" page: example positions, and one famous game to scrub through.
 * The game's numbers are in famous.json (scripts/generate_review_samples.py). */

import { evalFill, evalText, volColor } from "./format.js";

const $ = (s) => document.querySelector(s);

const DEMO_DRY_FEN = "4k3/p2p1p1p/1p1b1p2/8/8/1P1B1P2/P2P1P1P/4K3 w - - 0 1";
// Qxg7+!! Kxg7 is stalemate. Any other White move loses to ...Qxg2#
// (black queen on g2 supported by bishop on b7 along the long diagonal).
const DEMO_SHARP_FEN = "2r2rk1/pb1n2pp/8/4Q3/8/7q/5bPP/7K w - - 0 1";

// Section 2 — winning side (+3.00)
const DEMO_WIN_LOW_FEN = "4k3/8/8/4P3/4P3/4K3/8/8 w - - 0 1";     // low V, technical
const DEMO_WIN_HIGH_FEN = "2r3k1/5ppp/4p3/3pP3/3PN3/PR4P1/5P1P/6K1 w - - 0 1"; // high V, only-move

// Section 3 — losing side (−3.00)
const DEMO_LOSE_LOW_FEN = "8/8/4k3/4p3/4p3/8/8/4K3 w - - 0 1";    // low V, decided
const DEMO_LOSE_HIGH_FEN = "r5k1/pp3ppp/8/4N3/8/q6P/PP3PP1/3R3K w - - 0 1"; // high V, swindle

// Section 4 — same position, two clocks
const DEMO_CLOCK_FEN = "r3k2r/pbq2ppp/1pn1pn2/2pp4/3P1B2/2P1PN2/PPQNBPPP/R4RK1 b kq - 0 1";

function paintEvalInto(barEl, labelEl, cpWhite) {
  if (!barEl || !labelEl) return;
  barEl.style.setProperty("--fill", evalFill(cpWhite));
  labelEl.textContent = cpWhite === 0 ? "0.00" : evalText(cpWhite);
}

function paintVolInto(barEl, labelEl, score) {
  if (!barEl || !labelEl) return;
  const fill = Math.max(0, Math.min(1, score / 100));
  barEl.style.setProperty("--fill", fill);
  barEl.style.setProperty("--local", 0);
  barEl.style.setProperty("--split-visible", 0);
  barEl.dataset.color = volColor(score);
  barEl.dataset.decided = "false";
  labelEl.textContent = score.toFixed(1);
}

function paintDemoBars() {
  // Section 1 — draws
  paintEvalInto($("#demoEvalA"), $("#demoEvalLabelA"), 0);
  paintVolInto($("#demoVolA"), $("#demoVolLabelA"), 4);
  paintEvalInto($("#demoEvalB"), $("#demoEvalLabelB"), 0);
  paintVolInto($("#demoVolB"), $("#demoVolLabelB"), 88);

  // Section 2 — winning
  paintEvalInto($("#demoEvalC"), $("#demoEvalLabelC"), 300);
  paintVolInto($("#demoVolC"), $("#demoVolLabelC"), 6);
  paintEvalInto($("#demoEvalD"), $("#demoEvalLabelD"), 300);
  paintVolInto($("#demoVolD"), $("#demoVolLabelD"), 78);

  // Section 3 — losing
  paintEvalInto($("#demoEvalE"), $("#demoEvalLabelE"), -300);
  paintVolInto($("#demoVolE"), $("#demoVolLabelE"), 8);
  // Mark the losing-low card as decided
  const volE = $("#demoVolE");
  if (volE) volE.dataset.decided = "true";
  paintEvalInto($("#demoEvalF"), $("#demoEvalLabelF"), -300);
  paintVolInto($("#demoVolF"), $("#demoVolLabelF"), 82);
}

const BOARDS = {
  demoBoardA: DEMO_DRY_FEN, demoBoardB: DEMO_SHARP_FEN,
  demoBoardC: DEMO_WIN_LOW_FEN, demoBoardD: DEMO_WIN_HIGH_FEN,
  demoBoardE: DEMO_LOSE_LOW_FEN, demoBoardF: DEMO_LOSE_HIGH_FEN,
  demoBoardG: DEMO_CLOCK_FEN,
};

const smallBoard = (id, fen) => window.Chessboard(id, {
  position: fen.split(" ")[0], draggable: false, showNotation: false,
});

let started = false;
/** Boards measure themselves, so this waits until the page is on screen. */
export function showWhy() {
  if (started) return;
  started = true;
  for (const [id, fen] of Object.entries(BOARDS)) smallBoard(id, fen);
  paintDemoBars();
  initFindabilitySimulator();
  void initFamousGame();
}

function initFindabilitySimulator() {
  const slider = document.getElementById("whyEloSlider");
  const valLabel = document.getElementById("whyEloValue");
  if (!slider) return;

  const update = () => {
    const r = Number(slider.value);
    if (valLabel) valLabel.textContent = `${r} Elo`;

    const p1 = Math.min(99, Math.round(80 + (r - 600) * 0.012));
    const p2 = Math.max(12, Math.min(96, Math.round(12 + (r - 600) * 0.042)));
    const p3 = Math.max(3, Math.min(24, Math.round(3 + (r - 600) * 0.0105)));

    const v1 = document.getElementById("probVal1");
    const f1 = document.getElementById("probFill1");
    if (v1) v1.textContent = `${p1}%`;
    if (f1) f1.style.width = `${p1}%`;

    const v2 = document.getElementById("probVal2");
    const f2 = document.getElementById("probFill2");
    if (v2) v2.textContent = `${p2}%`;
    if (f2) f2.style.width = `${p2}%`;

    const v3 = document.getElementById("probVal3");
    const f3 = document.getElementById("probFill3");
    if (v3) v3.textContent = `${p3}%`;
    if (f3) f3.style.width = `${p3}%`;
  };

  slider.addEventListener("input", update);
  update();
}

// ── One famous game ─────────────────────────────────────────────────────

async function initFamousGame() {
  const status = $("#famousStatus");
  const slider = $("#famousSlider");
  let game;
  try {
    game = await window.ChessMax.api("/static/vol/famous.json");
  } catch {
    status.textContent = "The example game did not load.";
    return;
  }
  status.textContent = "";
  const { plies } = game;
  const board = smallBoard("famousBoard", plies[0].fen);
  const chart = new window.Chart($("#famousChart").getContext("2d"), {
    type: "line",
    data: {
      labels: plies.map((p) => p.label),
      datasets: [{
        data: plies.map((p) => p.vol), borderColor: "#39ff14",
        backgroundColor: "rgba(57,255,20,0.10)", borderWidth: 1.4, pointRadius: 1.5,
        pointBackgroundColor: "#39ff14", tension: 0.3, fill: true, spanGaps: true,
      }],
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      plugins: { legend: { display: false }, tooltip: { enabled: false } },
      scales: { y: { min: 0, max: 100, display: false }, x: { display: false } },
    },
  });
  const show = (index) => {
    const ply = plies[index];
    board.position(ply.fen.split(" ")[0]);
    $("#famousSanLabel").textContent = ply.label;
    $("#famousEvalLabel").textContent = evalText(ply.eval);
    const label = $("#famousVolLabel");
    label.textContent = ply.vol == null ? "—" : String(Math.round(ply.vol));
    label.dataset.color = volColor(ply.vol || 0);
    chart.data.datasets[0].pointRadius = plies.map((_, i) => (i === index ? 5 : 1.5));
    chart.update("none");
  };
  slider.min = "0";
  slider.max = String(plies.length - 1);
  slider.value = "0";
  slider.addEventListener("input", () => show(Number(slider.value)));
  show(0);
}
