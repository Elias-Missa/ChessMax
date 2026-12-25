/* Guess the evaluation and how sharp the position is. */

import { api, chessAt, colorName, el, formatScore, refresh, registerView } from "./core.js";

const LIMIT = 800;
const s = { position: null, chess: null, revealed: false, busy: false, charts: {} };
const evalSlider = el("guess-eval");
const sharpSlider = el("guess-sharp");
const reveal = el("guess-reveal");
const submitButton = el("guess-submit");
const nextButton = el("guess-next");

registerView("guess", {
  tagline: "Train your judgement. No bars, no hints.",
  emptyNote: "No position loaded.",
  position: () => s.chess && { chess: s.chess, orientation: colorName(s.position.side_to_move), movable: null },
  onMove() {},
  async enter() {
    if (!s.position) await next();
    await history();
  },
});

const showValues = () => {
  el("guess-eval-value").textContent = formatScore(Number(evalSlider.value));
  el("guess-sharp-value").textContent = sharpSlider.value;
};
evalSlider.addEventListener("input", showValues);
sharpSlider.addEventListener("input", showValues);

function fail(error) {
  reveal.classList.remove("hidden");
  reveal.textContent = error.message;
}

async function next() {
  if (s.busy) return;
  s.busy = true;
  nextButton.disabled = true;
  try {
    s.position = await api("/api/guess/next");
    s.chess = chessAt(s.position.fen);
    s.revealed = false;
    el("guess-side").textContent = `${s.position.side_to_move === "w" ? "White" : "Black"} to move.`;
    reveal.classList.add("hidden");
    evalSlider.value = 0;
    sharpSlider.value = 50;
    showValues();
  } catch (error) {
    fail(error);
  }
  s.busy = false;
  nextButton.disabled = false;
  submitButton.disabled = !s.chess || s.revealed;
  nextButton.textContent = "Skip position";
  refresh();
}

nextButton.addEventListener("click", next);
submitButton.addEventListener("click", async () => {
  if (!s.chess || s.revealed || s.busy) return;
  s.busy = true;
  submitButton.disabled = true;
  submitButton.textContent = "Checking…";
  try {
    const result = await api("/api/guess/submit", {
      method: "POST",
      body: {
        position_id: s.position.position_id, fen: s.position.fen,
        guessed_eval_cp: Number(evalSlider.value), guessed_sharpness: Number(sharpSlider.value),
      },
    });
    s.revealed = true;
    show(result);
    await history();
  } catch (error) {
    fail(error);
  }
  s.busy = false;
  submitButton.textContent = "Lock in guess";
  submitButton.disabled = s.revealed;
  if (s.revealed) nextButton.textContent = "Next position";
});

const grade = (error, good, ok) => (error <= good ? "good" : error <= ok ? "ok" : "bad");

function show(r) {
  const side = (title, you, actual, chip, off) => `<div><span class="label">${title}</span>
    <p>You: <strong>${you}</strong></p><p>Actual: <strong>${actual}</strong></p>
    <span class="chip ${chip}">off by ${off}</span></div>`;
  reveal.classList.remove("hidden");
  reveal.innerHTML = `<div class="guess-result-grid">${
    side("Evaluation", formatScore(r.guessed_eval_cp), formatScore(r.actual_eval_cp), grade(r.eval_error_cp, 50, 150), (r.eval_error_cp / 100).toFixed(2))
  }${
    side("Sharpness", Math.round(r.guessed_sharpness), Math.round(r.actual_sharpness), grade(r.sharpness_error, 10, 25), Math.round(r.sharpness_error))
  }</div>${r.decided ? '<p class="hint">The game is already decided here, so sharpness reads low.</p>' : ""}`;
}

const clamp = (cp) => Math.max(-LIMIT, Math.min(LIMIT, cp));
const mean = (values) => values.reduce((a, b) => a + b, 0) / values.length;

async function history() {
  const { attempts } = await api("/api/guess/history");
  el("guess-charts").classList.toggle("hidden", attempts.length < 3);
  if (attempts.length < 3) return;
  const lean = mean(attempts.map((a) => clamp(a.guessed_eval_cp) - clamp(a.actual_eval_cp)));
  const error = mean(attempts.map((a) => Math.abs(clamp(a.guessed_eval_cp) - clamp(a.actual_eval_cp))));
  el("guess-bias").textContent = `Average miss ${(error / 100).toFixed(2)} pawns over ${attempts.length} positions.${
    attempts.length >= 10 && Math.abs(lean) >= 50
      ? ` You lean ${(Math.abs(lean) / 100).toFixed(2)} pawns towards ${lean > 0 ? "White" : "Black"}.` : ""}`;
  chart("eval", el("guess-eval-chart"), attempts.map((a) => ({
    x: clamp(a.actual_eval_cp) / 100, y: clamp(a.guessed_eval_cp) / 100,
  })), -8, 8);
  chart("sharp", el("guess-sharp-chart"), attempts.map((a) => ({
    x: a.actual_sharpness, y: a.guessed_sharpness,
  })), 0, 100);
}

function chart(key, canvas, points, min, max) {
  if (!window.Chart) return;
  if (s.charts[key]) {
    s.charts[key].data.datasets[1].data = points;
    s.charts[key].update();
    return;
  }
  const axis = (text) => ({
    min, max, title: { display: true, text, color: "#9aa6b2" },
    grid: { color: "rgba(255,255,255,0.06)" }, ticks: { color: "#9aa6b2" },
  });
  s.charts[key] = new window.Chart(canvas, {
    type: "scatter",
    data: {
      datasets: [
        { type: "line", data: [{ x: min, y: min }, { x: max, y: max }], borderColor: "rgba(231,237,245,0.25)", borderDash: [6, 5], pointRadius: 0 },
        { data: points, backgroundColor: "#8ab4f8", pointRadius: 4 },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false, plugins: { legend: { display: false } },
      scales: { x: axis("actual"), y: axis("your guess") },
    },
  });
}
