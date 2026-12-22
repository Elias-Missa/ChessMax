/* Arrows over the review board. Unlike the board's own arrows these can be
 * hovered, because each one makes a different claim that needs explaining. */

const SVG_NS = "http://www.w3.org/2000/svg";
const layer = document.getElementById("arrowLayer");
const tip = document.getElementById("arrowTip");
const frame = document.querySelector("#vol-root .board-frame");

function squareCenter(square, orientation) {
  const wrap = frame.querySelector(".cg-wrap");
  if (!wrap) return null;
  const outer = frame.getBoundingClientRect();
  const inner = wrap.getBoundingClientRect();
  const file = square.charCodeAt(0) - 97;
  const rank = Number(square[1]);
  const size = inner.width / 8;
  const white = orientation === "white";
  return {
    x: inner.left - outer.left + ((white ? file : 7 - file) + 0.5) * size,
    y: inner.top - outer.top + ((white ? 8 - rank : rank - 1) + 0.5) * size,
    size,
  };
}

const hideTip = () => tip.classList.add("hidden");

function showTip(event) {
  tip.innerHTML = event.currentTarget.dataset.tip;
  tip.classList.remove("hidden");
  const box = frame.getBoundingClientRect();
  tip.style.left = `${Math.max(4, Math.min(box.width - 4, event.clientX - box.left))}px`;
  tip.style.top = `${Math.max(4, event.clientY - box.top - 14)}px`;
}

function polygon(points, color, html) {
  const el = document.createElementNS(SVG_NS, "polygon");
  el.setAttribute("points", points.map(([x, y]) => `${x},${y}`).join(" "));
  el.setAttribute("style", `fill:${color};stroke:${color}`);
  el.setAttribute("class", html ? "arrow-shaft arrow-hit" : "arrow-shaft");
  if (html) {
    el.dataset.tip = html;
    el.addEventListener("mouseenter", showTip);
    el.addEventListener("mousemove", showTip);
    el.addEventListener("mouseleave", hideTip);
  }
  layer.append(el);
}

function drawArrow({ uci, color, tip: html }, orientation) {
  const a = squareCenter(uci.slice(0, 2), orientation);
  const b = squareCenter(uci.slice(2, 4), orientation);
  const length = a && b ? Math.hypot(b.x - a.x, b.y - a.y) : 0;
  if (length < 1) return;
  const ux = (b.x - a.x) / length;
  const uy = (b.y - a.y) / length;
  const width = Math.max(6, a.size * 0.18);
  const head = Math.max(10, a.size * 0.34);
  const inset = a.size * 0.22;
  const at = (along, side) => [a.x + ux * along + uy * side, a.y + uy * along - ux * side];
  const end = length - inset;
  polygon([at(inset, width / 2), at(end - head, width / 2), at(end - head, -width / 2), at(inset, -width / 2)], color, html);
  polygon([at(end, 0), at(end - head, width * 1.1), at(end - head, -width * 1.1)], color, html);
}

/** `arrows` is a list of {uci, color, tip}; an empty list clears the board. */
export function drawArrows(arrows, orientation) {
  layer.replaceChildren();
  hideTip();
  for (const arrow of arrows) drawArrow(arrow, orientation);
}
