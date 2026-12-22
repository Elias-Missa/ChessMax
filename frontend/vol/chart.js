/* The graph under a review: White's advantage as an area, volatility as a line.
 * It is redrawn only when the data or the chosen move changes. */

const canvas = document.getElementById("chart");
let chart = null;
let selected = -1;

const marker = {
  id: "marker",
  afterDatasetsDraw(drawn) {
    const { ctx, chartArea } = drawn;
    const point = drawn.getDatasetMeta(0).data[selected];
    if (!point) return;
    ctx.save();
    ctx.strokeStyle = "rgba(57, 255, 20, 0.7)";
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    ctx.moveTo(point.x, chartArea.top);
    ctx.lineTo(point.x, chartArea.bottom);
    ctx.stroke();
    ctx.restore();
  },
};

const radius = (size) => (context) => (context.dataIndex === selected ? size : 0);

function create(onSelect) {
  const hidden = { display: false, grid: { display: false } };
  chart = new window.Chart(canvas.getContext("2d"), {
    type: "line",
    plugins: [marker],
    data: {
      labels: [],
      datasets: [
        {
          label: "Volatility", data: [], yAxisID: "volatility", order: 1,
          borderColor: "rgba(129, 182, 76, 0.85)", backgroundColor: "rgba(129, 182, 76, 0.9)",
          borderWidth: 1.5, pointRadius: radius(5), tension: 0.3, spanGaps: true,
        },
        {
          label: "Win chance for White", data: [], yAxisID: "advantage", order: 2,
          borderColor: "rgba(255, 255, 255, 0.9)", backgroundColor: "rgba(255, 255, 255, 0.92)",
          borderWidth: 1, pointRadius: radius(5), tension: 0.25, fill: "start", spanGaps: true,
        },
      ],
    },
    options: {
      responsive: true, maintainAspectRatio: false, animation: false,
      interaction: { mode: "index", intersect: false },
      onClick: (_event, elements) => { if (elements.length) onSelect(elements[0].index); },
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (item) => (item.parsed.y == null ? "" : `${item.dataset.label}: ${Math.round(item.parsed.y)}${item.datasetIndex ? "%" : ""}`),
          },
        },
      },
      scales: {
        volatility: { ...hidden, min: 0, max: 100 },
        advantage: { ...hidden, position: "right", min: 0, max: 100 },
        x: hidden,
      },
    },
  });
}

/** `points` is one {label, vol, white} per move; `white` is 0 to 100. */
export function drawChart(points, onSelect) {
  if (!chart) create(onSelect);
  chart.data.labels = points.map((p) => p.label);
  chart.data.datasets[0].data = points.map((p) => p.vol);
  chart.data.datasets[1].data = points.map((p) => p.white);
  chart.update("none");
}

export function selectPoint(index) {
  selected = index;
  if (chart) chart.update("none");
}

export const resizeChart = () => chart && chart.resize();
