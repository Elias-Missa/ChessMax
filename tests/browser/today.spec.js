const { test, expect, move } = require("./helpers");

const PLAYER = { rating: 1300, goal: "endgame", minutes: 10 };
const ASKED = /to move|What would you play\?|What does it allow\?/;
/** Endgames, with today's lesson put off: that has tests of its own (lessons.spec.js). */
async function setup(page) {
  await page.request.post("/api/today/setup", { data: PLAYER });
  const { question } = await (await page.request.post("/api/today/next", { data: {} })).json();
  await page.request.post("/api/today/next", { data: { after: question.item } });
}
const card = (page) => page.locator("#tdLesson");
const status = (page) => page.locator("#view-session [data-el=status]");

/** Spend the rest of the day's minutes without answering. */
async function spend(page) {
  for (let i = 0; i < 12; i += 1) {
    const { question } = await (await page.request.post("/api/today/next", { data: {} })).json();
    if (!question) return;
    const route = question.kind === "look" ? "/api/today/next" : `/api/today/items/${question.item}/skip`;
    await page.request.post(route, { data: { after: question.item, seconds: 180 } });
  }
  throw new Error("the session never ended");
}

/** Pick up the first piece that can go somewhere, and return where it can go. */
async function reachable(page) {
  const board = page.locator("#board cg-board");
  const pieces = await board.locator("piece").evaluateAll((nodes) => nodes.map((node) => {
    const at = node.getBoundingClientRect();
    return [at.x + at.width / 2, at.y + at.height / 2];
  }));
  for (const [x, y] of pieces) {
    await page.mouse.click(x, y);
    const to = await board.locator("square.move-dest").first().boundingBox({ timeout: 150 }).catch(() => null);
    if (to) return to;
  }
  throw new Error("no piece can move");
}

test("the first move is two taps from opening the app, and an answer counts", async ({ page }) => {
  await setup(page);
  await page.goto("/");
  await expect(card(page)).toContainText("10 minutes");
  await expect(card(page)).toContainText("Focus: endgames");
  const asked = page.waitForResponse((r) => r.url().endsWith("/api/today/next"));
  await page.locator("#tdGo").click(); // one
  const { question } = await (await asked).json();
  await expect(status(page)).toContainText(ASKED);
  await expect(status(page)).not.toContainText(/fork|mate in|Find \d/);
  await expect(page.locator("#view-session .mode-header-card")).toContainText("Your focus");
  await reachable(page); // two

  // Leaving and coming back shows the same question; skipping it brings another.
  await page.reload();
  await expect(status(page)).toContainText(ASKED);
  const skipped = page.waitForResponse((r) => r.url().endsWith("/api/today/next"));
  await page.getByRole("button", { name: "Skip for now" }).click();
  expect((await (await skipped).json()).question.item).not.toBe(question.item);
});

test("a session begins with the last game and leads on from there", async ({ page }) => {
  await page.request.post("/api/today/setup", { data: { ...PLAYER, goal: "opening" } });
  await page.request.post("/test/game");
  await page.goto("/");
  await expect(card(page)).toContainText("First, your loss against a rival: the move that mattered.");
  await page.getByRole("link", { name: "Start" }).click();
  await expect(page).toHaveURL(/\/session\/look\?game=.*item=/);
  await expect(page.locator("#shell-tabs .active")).toHaveText(/Today/);
  await expect(page.locator("#debrief-status")).toContainText("What would you choose?");
  await move(page, "g1f3");
  await page.locator("#board-actions").getByRole("button", { name: "I moved too fast" }).click();
  await expect(page.locator("#debrief-end a")).toHaveCount(0); // nothing else competes
  await page.getByRole("button", { name: "Go on with your session" }).click();
  await expect(page).toHaveURL(/\/session$/);
  await expect(status(page)).toContainText(ASKED);
  // Back does not lead into the game again.
  await page.goto("/");
  await expect(card(page)).not.toContainText("First, your loss");
});

test("an answer is explained, and a day ends with one rule", async ({ page }) => {
  await setup(page);
  await page.goto("/session");
  // The first move that comes up may be a right one with more to find; then skip.
  for (let done = false; !done;) {
    await expect(status(page)).toContainText(ASKED);
    const to = await reachable(page);
    const judged = page.waitForResponse((r) => r.url().endsWith("/attempt"));
    await page.mouse.click(to.x + to.width / 2, to.y + to.height / 2);
    const queen = page.locator("#promotion button, .cm-promotion button").first();
    if (await queen.isVisible()) await queen.click();
    done = (await (await judged).json()).status !== "continue";
    if (!done) await page.getByRole("button", { name: "Skip for now" }).click();
  }
  await expect(page.locator("#view-session [data-el=feedback]")).toBeVisible();
  await expect(page.locator("#view-session [data-el=next]")).toBeVisible();
  await spend(page);
  await page.goto("/session");
  const end = page.locator("#view-session .session-end");
  await expect(end).toContainText("Done for today");
  await expect(end).toContainText("For your next game");
  await expect(end).toContainText(/1\d minutes\./);
  await page.goto("/");
  await expect(page.locator("#tdGo")).toHaveText("Five more minutes");
  await expect(card(page)).toContainText("For your next game:");
  await expect(page.locator(".td-cal li.is-full.is-today")).toHaveCount(1);
  await expect(page.locator("#tdDays")).toContainText("1 day in a row.");
  await page.locator("#tdGo").click();
  await expect(status(page)).toContainText(ASKED);
  await expect(page).toHaveURL(/\/session$/); // a reload adds no more minutes
});

test("the player can change the focus and the minutes, and is told why it was chosen", async ({ page }) => {
  await setup(page);
  await page.goto("/");
  await page.getByText("Why this, and how to change it").click();
  await expect(card(page).locator("[name=skill]")).toHaveCount(5);
  await card(page).getByRole("radio", { name: /Your own chances/ }).check();
  await expect(card(page).locator(".td-focus")).toContainText("your own chances");
  await expect(card(page).locator("[name=skill]:checked")).toBeFocused();
  await card(page).getByRole("radio", { name: "25" }).check();
  await expect(card(page).locator("h2")).toHaveText("25 minutes");
  await page.reload();
  await expect(card(page).locator("h2")).toHaveText("25 minutes");
  await expect(card(page).locator(".td-focus")).toContainText("your own chances");
});

test("a new player answers three questions and starts with the last game they lost", async ({ page }) => {
  test.setTimeout(150000);
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  const form = card(page).locator("form");
  await form.getByLabel(/What is your rating/).fill("900");
  await form.getByRole("radio").first().check();
  await form.getByRole("button", { name: "Find my last lost game" }).click();
  await expect(form.getByRole("status")).toContainText("Fill in one of the two names");
  await form.getByLabel("Chess.com").fill("demo_player");
  await form.getByRole("button", { name: "Find my last lost game" }).click();
  await expect(card(page)).toContainText("Looking for it…");
  await expect(card(page)).toContainText("First, your loss against", { timeout: 120000 });
  await page.getByRole("link", { name: "Start" }).click();
  await expect(page.locator("#debrief-status")).toContainText("What would you choose?");
});

test("four sections, and the rest under More", async ({ page }) => {
  await page.goto("/openings");
  const bar = page.locator("#shell-tabs > a");
  await expect(bar).toHaveText([/Today/, /Games/, /Openings/, /Progress/]);
  const more = page.getByRole("button", { name: "More" });
  await expect(page.locator("#shell-extra")).toBeHidden();
  await more.click();
  await expect(page.locator("#shell-extra")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator("#shell-extra")).toBeHidden();
  await expect(more).toBeFocused();
  await more.click();
  await page.getByRole("link", { name: "Choose yourself" }).click();
  await expect(page.locator("#hub-cards .hub-card").last()).toContainText("Puzzles");
  await expect(more).toHaveClass(/active/);
  await expect(page.locator("#shell-extra")).toBeHidden();
  await page.goto("/training/stats");
  await expect(page.locator("#shell-tabs > .active")).toHaveText(/Progress/);
  // An address from before still leads somewhere.
  await page.goto("/daily");
  await expect(page.locator("#tdLesson")).toBeVisible();
});

test("a rule is counted in the games that follow, gets a result and makes room for the next", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.request.post("/api/today/setup", { data: PLAYER });
  await page.goto("/");
  await expect(page.locator("#tdDays")).toContainText("day");
  const rule = page.locator("#tdRule");
  await expect(rule).toBeHidden(); // no games to compare with

  await page.request.post("/test/rule?after=5");
  await page.reload();
  await expect(rule).toContainText("When something of yours can be won");
  await expect(rule).toContainText("It came up 20 times in 5 rapid games. 15 of 20 went without a mistake, and you took your time for 20 of 20.");
  await expect(rule).toContainText("5 of 20 games. Then it gets a result.");
  await expect(rule.locator('a[href*="ply=13"]')).toHaveCount(3);

  // Another rule can be chosen with the keyboard, and the one before keeps its count.
  await rule.locator("summary").press("Enter");
  await rule.locator("input:checked").focus();
  await page.keyboard.press("ArrowDown");
  await expect(rule).toContainText("The one you have now ends early, after 5 games.");
  await expect(rule.locator("h2")).toContainText("When something of yours"); // not before the button
  await page.keyboard.press("Tab");
  await page.keyboard.press("Enter");
  await expect(rule.locator("h2")).toContainText("When they have a check");
  await expect(rule.getByRole("button", { name: "Change to this rule" })).toBeHidden();
  await expect(rule).toContainText("Ended after 5 games, too early for a result.");
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test("the result of a rule says what changed and what is too early to say", async ({ page }) => {
  await page.request.post("/api/today/setup", { data: PLAYER });
  await page.request.post("/test/rule");
  await page.goto("/");
  const rule = page.locator("#tdRule");
  await expect(rule).toContainText("You take your time there more often now: 100% of the time, 25% before.");
  await expect(rule).toContainText("Mistakes there: 25% of the time, 25% before. Too close to call");
  await rule.getByRole("button", { name: "Keep it for more games" }).click();
  await expect(rule).toContainText("20 of 40 games.");
  await expect(rule.getByRole("button", { name: "Next rule" })).toHaveCount(0);
});
