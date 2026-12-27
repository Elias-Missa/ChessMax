/* A short transfer test. The question is deliberately narrow: a move that
 * avoids immediate mate might still be a bad move for other reasons. */
const { api, escapeHtml, uciOf } = window.ChessMax;

export async function sample(host, signal) {
  const lesson = await api("/api/debrief/safety", { signal });
  if (signal.aborted) return;
  const { positions } = lesson;
  let { first } = lesson;
  let index = positions.findIndex((p) => !(p.id in first));
  host.innerHTML = `<div class="td-example">
    <div class="td-diagram cg-wrap" role="img"></div>
    <div class="td-copy">
      <p class="td-kicker"></p>
      <h2 tabindex="-1"></h2>
      <div class="td-actions"></div>
      <div class="td-result-text" role="status"></div>
      <a class="td-link" href="/">Back to Today</a>
    </div></div>`;
  const find = (s) => host.querySelector(s);
  const label = find(".td-kicker");
  const heading = find("h2");
  const actions = find(".td-actions");
  const outcome = find(".td-result-text");
  const diagram = find(".td-diagram");
  const board = window.Chessground(diagram, {
    viewOnly: true, coordinates: true, animation: { enabled: false },
  });
  signal.addEventListener("abort", () => board.destroy(), { once: true });
  const draw = (position, line = []) => {
    diagram.hidden = false;
    const game = new window.Chess(position.fen);
    const orientation = game.turn() === "w" ? "white" : "black";
    let lastMove;
    for (const san of line) {
      const move = game.move(san);
      lastMove = [move.from, move.to];
    }
    board.set({
      orientation, fen: game.fen(), lastMove, turnColor: game.turn() === "w" ? "white" : "black",
      check: game.in_check(),
    });
    const candidate = uciOf(new window.Chess(position.fen).move(position.candidate));
    board.setAutoShapes(line.length ? [] : [
      { orig: candidate.slice(0, 2), dest: candidate.slice(2, 4), brush: "blue" },
    ]);
    diagram.setAttribute("aria-label", `${orientation} side. ${game.ascii()}`);
  };

  function button(text, action, primary = false) {
    const node = document.createElement("button");
    node.type = "button";
    node.className = primary ? "td-button" : "td-choice";
    node.textContent = text;
    node.onclick = action;
    actions.append(node);
  }

  function ask() {
    const p = positions[index];
    draw(p);
    actions.replaceChildren();
    outcome.replaceChildren();
    label.textContent = `Sample lesson  /  ${index + 1} of ${positions.length}`;
    const side = p.fen.split(" ")[1] === "w" ? "White" : "Black";
    heading.textContent = `If ${side} plays ${p.candidate}, can the opponent mate in one?`;
    button("Yes, there’s mate", () => answer(p, true));
    button("No mate in one", () => answer(p, false));
    outcome.textContent = "Picture the blue move, then look for your opponent’s strongest check.";
  }

  async function answer(p, allows) {
    for (const item of actions.children) item.disabled = true;
    let result;
    try {
      result = await api(`/api/debrief/safety/${p.id}`, { method: "POST", body: { allows }, signal });
    } catch (error) {
      if (signal.aborted) return;
      outcome.textContent = error.message;
      for (const item of actions.children) item.disabled = false;
      return;
    }
    if (signal.aborted) return;
    first = result.first;
    const line = result.mate ? [p.candidate, result.mate] : [p.candidate];
    draw(p, line);
    heading.textContent = `${result.correct ? "Correct." : "Look again."} ${line.join(" ")}${result.mate ? "" : " allows no mate in one."}`;
    outcome.textContent = result.why;
    actions.replaceChildren();
    button(index + 1 === positions.length ? "See my results" : "Next position", () => {
      if (++index === positions.length) finish(); else ask();
      heading.focus({ preventScroll: true });
    }, true);
    button("Start position", () => draw(p));
    button(line.join(" "), () => draw(p, line));
    if (result.defense) button(`Try ${result.defense}`, () => draw(p, [result.defense]));
  }

  async function finish() {
    diagram.hidden = true;
    const score = Object.values(first).filter(Boolean).length;
    label.textContent = "King safety  /  First answers";
    heading.textContent = `${score} of ${positions.length} correct`;
    actions.replaceChildren();
    button("Play again", () => { index = 0; ask(); });
    actions.insertAdjacentHTML("beforeend", '<a class="td-button" href="/?lesson=paste">Use my own game</a>');
    outcome.textContent = "Checking your reviewed games…";
    try {
      const report = await api("/api/debrief/safety/games", { signal });
      if (signal.aborted || !diagram.hidden) return;
      const group = (name, { games, examples }) => {
        const stopped = examples.filter((e) => !e.reply).length;
        return `<div><strong>${name} · ${games} ${games === 1 ? "game" : "games"}</strong>
          <p>${!games ? "Waiting for reviewed games with a play time." : !examples.length
            ? "No qualifying threats found." : `Stopped ${stopped} of ${examples.length} immediate threats.`}</p>
          ${examples.slice(0, 5).map((e) =>
            `<a class="td-link" href="/game-review?game=${encodeURIComponent(e.game_id)}&ply=${e.ply}">${escapeHtml(e.played)} ${e.reply
              ? `allowed ${escapeHtml(e.reply)}` : `stopped ${escapeHtml(e.threat)}`} ↗</a>`).join("")}</div>`;
      };
      outcome.innerHTML = `<h3>In your own games</h3>
        <p>Before moving, ask what check your opponent would play if you passed.</p>
        <div class="td-comparison">${group("Before the lesson", report.before)}${group("Since the lesson", report.after)}</div>
        <p class="td-note">Up to ten reviewed games on each side of your first completed lesson. Only avoidable mate threats already on the board count. Positions in check are excluded. Replays keep your first answers.</p>`;
    } catch (error) {
      if (!signal.aborted && diagram.hidden) outcome.textContent = error.message;
    }
  }

  if (index < 0) void finish(); else ask();
}
