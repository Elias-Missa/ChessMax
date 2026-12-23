/* Bring lines in from anywhere: pasted text, a file, or a Lichess study. The
 * text is read and shown first; nothing is saved until the player agrees. */

import { count, escapeHtml, lineText, post, START } from "./board.js";

const SHOWN = 60;

export function importView(root) {
  root.innerHTML = `
    <header class="op-head"><div><h1>Import lines</h1>
      <p>From another opening app, a book, a study or your notes. Side lines and comments come along.</p></div></header>
    <form class="op-card" data-el="form">
      <label for="op-import-text">Paste moves, a PGN, or a Lichess study link</label>
      <textarea id="op-import-text" rows="9" spellcheck="false" placeholder="Italian Game: 1. e4 e5 2. Nf3 Nc6 3. Bc4 Bc5
1. e4 c5 2. Nf3 d6 (2... Nc6 3. d4) 3. d4

One line per row, or a whole PGN export."></textarea>
      <p class="op-row"><button type="submit" class="op-primary">Read it</button>
        <label class="op-ghost op-file">Choose files<input type="file" accept=".pgn,.txt,text/plain" multiple></label>
        <span class="op-note">or drop files on the box. Nothing is saved yet.</span></p>
      <p class="op-problem hidden" data-el="problem" role="alert"></p>
    </form>
    <section class="hidden" data-el="found" aria-live="polite"></section>
    <details class="op-card"><summary>How to get your lines out of another app</summary>
      <ul class="op-plain">
        <li>Look for “Export” or “Download PGN” in its settings or repertoire menu, then choose that file here.</li>
        <li>Lichess: open the study, copy its address, and paste it. The study must be public or unlisted.</li>
        <li>Chess.com: open the game or analysis, choose Share, then PGN, and copy the text.</li>
        <li>No export? Type or copy the moves as text, one line per row. A name before the moves is fine.</li>
      </ul></details>`;
  const ui = Object.fromEntries(Array.from(root.querySelectorAll("[data-el]"), (n) => [n.dataset.el, n]));
  const box = root.querySelector("textarea");
  const s = { text: "", chapters: [], colors: [], keep: false };

  function problem(text) {
    ui.problem.classList.toggle("hidden", !text);
    ui.problem.textContent = text || "";
  }

  async function read() {
    s.text = box.value.trim();
    problem("");
    ui.found.classList.add("hidden");
    if (!s.text) { problem("Paste some moves first."); return; }
    const button = ui.form.querySelector("[type=submit]");
    button.disabled = true;
    button.textContent = "Reading…";
    try {
      const found = await post("/api/opening-book/import/preview", { text: s.text });
      s.chapters = found.chapters;
      s.colors = found.chapters.map((c) => c.color || "white");
      draw();
      ui.found.scrollIntoView({ block: "start", behavior: "smooth" });
    } catch (error) {
      problem(error.message);
    } finally {
      button.disabled = false;
      button.textContent = "Read it";
    }
  }

  async function files(list) {
    const texts = await Promise.all(Array.from(list, (f) => f.text()));
    if (!texts.length) return;
    box.value = texts.join("\n\n");
    await read();
  }

  /** What importing would add with the colours chosen now. */
  function totals() {
    let fresh = 0;
    let clashes = 0;
    s.chapters.forEach((c, i) => {
      const side = c.sides[s.colors[i]];
      if (side) { fresh += side.new; clashes += side.clash_count; }
    });
    return { fresh, clashes };
  }

  function draw() {
    const { fresh, clashes } = totals();
    const many = s.chapters.length > 1;
    const lost = s.chapters.reduce((n, c) => n + c.unreadable, 0);
    ui.found.classList.remove("hidden");
    ui.found.innerHTML = `
      <h2>${count(s.chapters.length, "line or chapter", "lines and chapters")} found</h2>
      ${lost ? `<p class="op-problem">${count(lost, "move")} could not be read. The moves before them are fine.</p>` : ""}
      ${many ? `<p class="op-row"><span>All of them are for</span>
        <button type="button" class="op-chip" data-all="white">White</button>
        <button type="button" class="op-chip" data-all="black">Black</button></p>` : ""}
      <div class="op-chapters">${s.chapters.slice(0, SHOWN).map(chapter).join("")}</div>
      ${s.chapters.length > SHOWN ? `<p class="op-note">And ${s.chapters.length - SHOWN} more, for the side shown by their shape.</p>` : ""}
      ${clashes ? `<label class="op-check"><input type="checkbox" data-keep${s.keep ? " checked" : ""}>
        Where I already play something else, keep mine and leave the imported move out (${count(clashes, "place")})</label>` : ""}
      <p class="op-row"><button type="button" class="op-primary" data-import ${fresh ? "" : "disabled"}>${
  fresh ? `Import about ${count(fresh, "new move")}` : "Everything here is already in your repertoire"}</button></p>`;
  }

  function chapter(c, i) {
    const side = c.sides[s.colors[i]];
    const pick = [["white", "White"], ["black", "Black"], ["", "Skip"]].map(([value, words]) => (
      `<label><input type="radio" name="side${i}" value="${value}"${(s.colors[i] || "") === value ? " checked" : ""}> ${words}</label>`)).join("");
    const clash = side?.clashes[0];
    return `<article class="op-card op-chapter" data-chapter="${i}">
      <h3>${escapeHtml(c.name || `Line ${i + 1}`)}</h3>
      <p class="op-line">${escapeHtml(lineText(c.main.slice(0, 16), c.start || START))}${c.main.length > 16 ? " …" : ""}</p>
      <fieldset class="op-row"><legend class="op-hide">Whose moves are these?</legend>${pick}</fieldset>
      <p class="op-note">${side ? `${count(side.new, "new move")}, ${side.yours} of them yours${c.moves > side.new ? `, ${c.moves - side.new} already there` : ""}` : "Left out"}
        ${side && side.new && !side.yours ? "<b class=\"is-bad\">None of these moves would be yours. Is it for the other side?</b>" : ""}
        ${clash ? `<br>Differs from yours after ${escapeHtml(clash.path.length ? lineText(clash.path, c.start || START) : "the start")}: you play ${escapeHtml(clash.yours.join(" or "))}, this plays ${escapeHtml(clash.theirs)}.` : ""}</p>
    </article>`;
  }

  async function save(button) {
    button.disabled = true;
    button.textContent = "Importing…";
    try {
      const done = await post("/api/opening-book/import", {
        pgn: s.text, colors: Object.fromEntries(s.colors.map((c, i) => [i, c || null])), keep_mine: s.keep,
      });
      ui.found.innerHTML = `<article class="op-card"><h2>${done.added ? "Imported" : "Nothing new"}</h2>
        <p>${escapeHtml(done.message)}</p>
        <p class="op-row"><a class="op-primary" href="/openings/practice?mode=learn">Learn them</a>
          <a class="op-ghost" href="/openings">See your openings</a>
          ${done.edge_ids.length ? '<button type="button" class="op-link" data-undo>Undo this import</button>' : ""}</p></article>`;
      ui.found.querySelector("[data-undo]")?.addEventListener("click", async () => {
        await post("/api/opening-book/undo", { edge_ids: done.edge_ids });
        ui.found.innerHTML = '<p role="status">Taken back. Your repertoire is as it was.</p>';
      });
      box.value = "";
    } catch (error) {
      draw();
      problem(error.message);
      ui.problem.scrollIntoView({ block: "center" });
    }
  }

  ui.form.addEventListener("submit", (event) => { event.preventDefault(); void read(); });
  root.querySelector("input[type=file]").addEventListener("change", (event) => {
    void files(event.target.files).then(() => { event.target.value = ""; });
  });
  box.addEventListener("dragover", (event) => event.preventDefault());
  box.addEventListener("drop", (event) => {
    if (!event.dataTransfer.files.length) return;
    event.preventDefault();
    void files(event.dataTransfer.files);
  });
  ui.found.addEventListener("change", (event) => {
    if (event.target.matches("[data-keep]")) { s.keep = event.target.checked; return; }
    const at = event.target.closest("[data-chapter]");
    if (!at) return;
    s.colors[Number(at.dataset.chapter)] = event.target.value || null;
    const { name, value } = event.target;
    draw();
    ui.found.querySelector(`input[name="${name}"][value="${value}"]`)?.focus();
  });
  ui.found.addEventListener("click", (event) => {
    const button = event.target.closest("button");
    if (button?.dataset.all) { s.colors = s.chapters.map(() => button.dataset.all); draw(); }
    if (button?.dataset.import !== undefined) void save(button);
  });

  return { enter: () => {} };
}
