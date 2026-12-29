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
