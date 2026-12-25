/* "Why this volatility?" beside the position editor. */

const byId = (id) => document.getElementById(id);
const els = {
  summary: byId("volExplainSummary"), badges: byId("volExplainBadges"),
  stack: byId("volExplainStack"), bar: byId("volExplainStackBar"),
  legend: byId("volExplainStackLegend"), hint: byId("volExplainHint"),
};

// Pretty labels for pattern badges. Names match `chess_vol.explain`
// PATTERN_* constants — keep in sync if those identifiers change.
const PATTERN_LABELS = {
  only_move: "only move",
  checkmate: "checkmate",
  stalemate: "stalemate",
  mate_available: "mate available",
  decided: "decided",
  knife_edge: "knife edge",
  few_good_moves: "few good moves",
  forgiving: "forgiving",
  reply_dominates: "reply dominates",
  scale_dampened: "winning · dampened",
  defensive_crisis: "defensive crisis",
};

// One-line "what to do about it" hints — appended below the summary so the
// user gets actionable advice, not just diagnosis. Keyed off headline.
const PATTERN_HINTS = {
  knife_edge:
    "Slow down — there's only one good move and the alternatives lose meaningfully.",
  defensive_crisis:
    "Calculate concretely. The position holds with one specific move; everything else loses.",
  few_good_moves:
    "Pick from the top engine lines — most other moves give back ground.",
  forgiving:
    "Play naturally. Many reasonable moves keep the evaluation.",
  reply_dominates:
    "The current move is easy, but the resulting position is the hard one — think a move ahead.",
  mate_available:
    "Look for the mating sequence rather than picking up material.",
  scale_dampened:
    "Winning is winning — pick whichever path you find most clearly.",
  decided:
    "Position is technically over; convert with the simplest plan.",
};

// Markdown-lite: convert **text** → <strong>text</strong>. Not full
// markdown — the explainer only ever emits this one inline emphasis form.
function renderInlineEmphasis(text) {
  const span = document.createElement("span");
  const parts = text.split(/(\*\*[^*]+\*\*)/g);
  for (const part of parts) {
    if (part.startsWith("**") && part.endsWith("**") && part.length >= 4) {
      const strong = document.createElement("strong");
      strong.textContent = part.slice(2, -2);
      span.appendChild(strong);
    } else if (part) {
      span.appendChild(document.createTextNode(part));
    }
  }
  return span;
}

export function renderExplain(volJson) {
  if (!volJson || !volJson.explanation) {
    els.summary.textContent = "Analyze a position to see why its volatility is what it is.";
    els.badges.innerHTML = "";
    els.stack.hidden = true;
    els.bar.innerHTML = "";
    els.legend.innerHTML = "";
    els.hint.hidden = true;
    return;
  }

  const ex = volJson.explanation;

  // Summary
  els.summary.innerHTML = "";
  els.summary.appendChild(renderInlineEmphasis(ex.summary || ""));

  // Badges — headline first, then any other patterns. Skip duplicates.
  els.badges.innerHTML = "";
  const seen = new Set();
  const badgeOrder = [];
  if (ex.headline_pattern) badgeOrder.push(ex.headline_pattern);
  for (const p of ex.patterns || []) {
    if (!seen.has(p) && p !== ex.headline_pattern) badgeOrder.push(p);
    seen.add(p);
  }
  for (const p of badgeOrder) {
    const b = document.createElement("span");
    b.className = "vol-explain-badge";
    b.dataset.pattern = p;
    b.textContent = PATTERN_LABELS[p] || p;
    els.badges.appendChild(b);
  }

  // Components: stacked bar + legend. Only render if we have at least one
  // additive component with a non-zero value.
  const components = (ex.components || []).filter((c) => c && c.value > 0);
  if (components.length === 0) {
    els.stack.hidden = true;
    els.bar.innerHTML = "";
    els.legend.innerHTML = "";
  } else {
    els.stack.hidden = false;
    els.bar.innerHTML = "";
    els.legend.innerHTML = "";

    const adds = components.filter((c) => c.direction === "adds");
    const removes = components.filter((c) => c.direction === "removes");
    const totalAdds = adds.reduce((a, c) => a + c.value, 0) || 1;

    // Stacked bar shows additive components proportionally.
    for (const c of adds) {
      const seg = document.createElement("div");
      seg.className = "vol-explain-stack-seg";
      seg.dataset.name = c.name;
      seg.style.width = `${(c.value / totalAdds) * 100}%`;
      seg.title = `${c.label}: ${c.value.toFixed(1)}`;
      els.bar.appendChild(seg);
    }

    // Legend shows ALL components — adds *and* the dampening "removed" one
    // so the user understands why the bar isn't bigger than it is.
    for (const c of [...adds, ...removes]) {
      const li = document.createElement("li");

      const dot = document.createElement("span");
      dot.className = "vol-explain-legend-dot";
      dot.dataset.name = c.name;

      const name = document.createElement("span");
      name.className = "vol-explain-legend-name";
      name.textContent = c.label;
      name.title = c.detail || "";

      const value = document.createElement("span");
      value.className = "vol-explain-legend-value";
      const sign = c.direction === "removes" ? "−" : "+";
      value.textContent = `${sign}${c.value.toFixed(1)}`;

      li.appendChild(dot);
      li.appendChild(name);
      li.appendChild(value);
      els.legend.appendChild(li);
    }
  }

  // Optional "what to do" hint — only when we have a headline pattern with
  // a registered hint. Keeps the panel quiet for the generic case.
  const hint = PATTERN_HINTS[ex.headline_pattern];
  if (hint) {
    els.hint.textContent = hint;
    els.hint.hidden = false;
  } else {
    els.hint.hidden = true;
    els.hint.textContent = "";
  }
}

