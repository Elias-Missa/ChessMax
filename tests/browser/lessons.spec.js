const fs = require("fs");
const path = require("path");
const { test, expect, move } = require("./helpers");

const root = path.join(__dirname, "../..");
const read = (file) => JSON.parse(fs.readFileSync(path.join(root, file), "utf8"));
const MADE = read("core/constants/lesson_positions.json");
const text = (page) => page.locator("#lesson-text");
const main = (page) => page.locator("#view-lessons ~ * [data-do=next], [data-do=next]").first();
const boardOf = (fen) => fen.split(" ").slice(0, 2).join(" ");

const questionAt = (key, fen) => MADE.questions[key].find((q) => boardOf(q.fen) === boardOf(fen));

/** Open the lesson through the page and return what the server said about it. */
async function open(page, key) {
  const opened = page.waitForResponse((r) => r.url().includes(`/api/lessons/${key}/open`));
  await page.goto(`/training/lessons?lesson=${key}`);
  return (await opened).json();
}

/** Answer the board on screen and return the state that follows. */
async function answer(page, key, state, right = true) {
  const question = questionAt(key, state.question.fen);
  const uci = right ? question.best : Object.keys(question.replies)[0];
  const said = page.waitForResponse((r) => r.url().endsWith("/answer"));
  await expect(text(page)).toContainText("What do you play?");
  await move(page, uci);
  const body = await (await said).json();
  expect(body.correct).toBe(right);
  await expect(page.locator("#lesson-feedback")).toBeVisible();
  await main(page).click();
  return body.state;
}

test("a whole lesson: test, idea, game, playing it, test", async ({ page }) => {
  test.setTimeout(120000);
  const key = "opposition";
  let state = await open(page, key);
  state = await answer(page, key, state, false);
  state = await answer(page, key, state);
  state = await answer(page, key, state);
  expect(state.step).toBe("idea");

  // The reading. Where it asks, a wrong move is explained and may be tried again.
  for (const step of state.reading.steps) {
    await expect(text(page)).toHaveText(step.text);
    if (step.ask) {
      await expect(main(page)).toBeHidden();
      await move(page, step.best);
      await expect(text(page)).toContainText(step.after);
    }
    await main(page).click();
  }
  await expect(page.locator("#lesson-more")).toContainText("CC BY-SA 4.0");

  const { game } = await (await page.request.post(`/api/lessons/${key}/open`)).json();
  await main(page).click();
  for (const ask of game.asks) {
    await expect(text(page)).toContainText("What did");
    await move(page, game.moves[ask.at]);
    await expect(text(page)).toContainText("is what");
    await main(page).click();
  }
  await expect(text(page)).toContainText(`${game.asks.length} of ${game.asks.length} moves right`);
  await main(page).click();

  // A losing move is answered and taken back.
  await expect(page.locator("#lesson-count")).toHaveText(/0 of \d+ moves/);
  const play = async (uci) => {
    const said = page.waitForResponse((r) => r.url().endsWith("/play"));
    await move(page, uci);
    return (await said).json();
  };
  await play("e6d7");
  await expect(page.locator("#lesson-count")).toHaveText(/1 of/);
  expect((await play("d7d8")).status).toBe("slip");
  await expect(text(page)).toContainText("because of Ke6");
  await main(page).click();
  for (const uci of ["d7e7", "e7e6", "e6e5"]) {
    expect((await play(uci)).status).not.toBe("slip");
    await page.waitForTimeout(900);
  }
  await expect(text(page)).toHaveText("The draw is yours.");
  await expect(page.locator("#lesson-feedback")).toContainText("1 move taken back");
  await main(page).click();
  await expect(text(page)).toContainText("What do you play?");

  state = await (await page.request.post(`/api/lessons/${key}/open`)).json();
  for (let i = 0; i < 3; i += 1) state = await answer(page, key, state);
  await expect(page.locator(".lesson-score")).toContainText("2 of 3");
  await expect(page.locator(".lesson-score")).toContainText("3 of 3");
  await main(page).click();
  await expect(page.locator(`a[href="/training/lessons?lesson=${key}"]`)).toContainText("2 of 3 before, 3 of 3 after");
});

// ── Structures, attacks, openings and drills ──────────────────────────────

const PLANS = read("core/constants/plan_positions.json");
const ATTACKS = read("core/constants/attack_positions.json");

/** Play the stored answer of a tactic, with the replies in between. */
async function solve(page, line) {
  for (let at = 0; at < line.length; at += 2) {
    if (at) {
      await expect(text(page)).toContainText("Go on.");
      await page.waitForTimeout(700);
    }
    await move(page, line[at]);
  }
}

test("a pawn structure: a wrong move is explained by the plan, and every plan is shown", async ({ page }) => {
  test.setTimeout(90000);
  const key = "plan-carlsbad-with";
  const { questions } = PLANS.sides["carlsbad:with"];
  let state = await open(page, key);
  await expect(page.locator("#lesson-parts li:visible")).toHaveText(["Test", "Idea", "Game", "Play", "Test"]);
  for (let n = 0; n < 3; n += 1) {
    const q = questions.find((one) => boardOf(one.fen) === boardOf(state.question.fen));
    const wrong = q.wrong.split(" ").at(-1).split(":");
    const said = page.waitForResponse((r) => r.url().endsWith("/answer"));
    await move(page, n ? q.best : wrong[0]);
    state = (await (await said).json()).state;
    if (!n) await expect(text(page)).toContainText(`costs ${wrong[1]} points`);
    await expect(page.locator("#lesson-feedback")).toContainText("plan");
    await main(page).click();
  }
  await expect(page.locator("#lesson-more")).toContainText("Most of them began as");
  for (const step of state.reading.steps) {
    await expect(text(page)).toHaveText(step.text);
    if (step.ask) await move(page, step.best);
    await main(page).click();
  }
  await expect(page.locator("#lesson-more")).toContainText("Lichess masters database");
});

test("an attack is found move by move, and has no game to guess", async ({ page }) => {
  const key = "attack-greek_gift";
  const { questions } = ATTACKS.lessons[key];
  let state = await open(page, key);
  await expect(page.locator("#lesson-parts li:visible")).toHaveText(["Test", "Idea", "Test"]);
  for (let n = 0; n < 3; n += 1) {
    const { line } = questions.find((one) => boardOf(one.fen) === boardOf(state.question.fen));
    const said = page.waitForResponse(async (r) => r.url().endsWith("/answer") && (await r.json()).status === "done");
    await solve(page, line.split(" "));
    const body = await (await said).json();
    expect(body.correct).toBe(true);
    ({ state } = body);
    await expect(text(page)).toContainText("That is it.");
    await main(page).click();
  }
  expect(state.step).toBe("idea");
  await expect(text(page)).toHaveText(state.reading.steps[0].text);
  await expect(page.locator("#lesson-more")).toContainText("Lichess puzzle");
});

test("the list has sections, openings can be searched, and a drill goes on", async ({ page }) => {
  await page.goto("/training/lessons");
  const cards = page.locator("#lesson-cards .plan-card");
  await expect(cards).not.toHaveCount(0);
  await page.locator("[data-kind=attack]").click();
  await expect(cards).toHaveCount(10);
  await page.locator("[data-kind=opening]").click();
  await page.getByLabel("Find an opening").fill("najdorf");
  await expect(cards.first()).toContainText("Najdorf");
  await page.locator("[data-kind=mine]").click();

  const { questions } = ATTACKS.lessons["theme-fork"];
  await page.goto("/training/lessons?drill=theme-fork");
  for (let n = 1; n <= 2; n += 1) {
    const { board } = await (await page.request.get("/api/lessons/theme-fork/drill")).json();
    await expect(text(page)).toContainText("What do you play?");
    await solve(page, questions.find((one) => boardOf(one.fen) === boardOf(board.fen)).line.split(" "));
    await expect(page.locator("#lesson-count")).toHaveText(`${n} of ${n}`);
    await main(page).click();
  }
  await page.getByRole("button", { name: "Stop" }).click();
  await expect(page).toHaveURL(/\/training\/lessons$/);
});

test("a lesson in the session can be put off, and the session goes on", async ({ page }) => {
  await page.request.post("/api/today/setup", { data: { rating: 1300, goal: "endgame", minutes: 25 } });
  await page.goto("/session");
  await expect(page).toHaveURL(/\/session\/lesson\?lesson=front&item=\d+/);
  await expect(text(page)).toContainText("What do you play?");
  await page.reload();
  await expect(text(page)).toContainText("What do you play?");
  await page.getByRole("button", { name: "Not now" }).click();
  await expect(page).toHaveURL(/\/session$/);
  await expect(page.locator("#view-session [data-el=status]")).toContainText(/to move|What would you play\?|What does it allow\?/);
});

test("a tap finds its square after the text above the board has grown", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const state = await open(page, "front");
  const { best } = questionAt("front", state.question.fen);
  await expect(text(page)).toContainText("What do you play?");
  await move(page, "a1a1"); // the board has been measured
  await page.evaluate(() => { document.getElementById("topbar-tagline").textContent = "Longer words. ".repeat(20); });
  const said = page.waitForResponse((r) => r.url().endsWith("/answer"));
  await move(page, best);
  expect((await (await said).json()).correct).toBe(true);
});
