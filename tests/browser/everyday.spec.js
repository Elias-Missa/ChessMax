const { test, expect } = require("./helpers");

test("an account can be made, left and returned to", async ({ browser }) => {
  const page = await (await browser.newContext()).newPage();
  const email = `s${Date.now()}@example.com`;
  await page.goto("/puzzles");
  await expect(page.locator("#auth-overlay")).toBeVisible();
  if (await page.locator("#auth-submit").innerText() !== "Sign up") await page.locator("#auth-toggle-btn").click();
  await page.locator("#auth-email").fill(email);
  await page.locator("#auth-password").fill("a long password");
  await page.locator("#auth-confirm").fill("another password");
  await page.locator("#auth-submit").click();
  await expect(page.locator("#auth-error")).toHaveText("The passwords do not match.");
  await page.locator("#auth-confirm").fill("a long password");
  await page.locator("#auth-submit").click();
  await expect(page.locator("#logout-btn")).toBeVisible();
  await expect(page.locator("#board cg-board piece").first()).toBeVisible();

  await page.locator("#logout-btn").click();
  await expect(page.locator("#login-btn")).toBeVisible();
  await page.locator("#login-btn").click();
  await page.locator("#auth-email").fill(email);
  await page.locator("#auth-password").fill("a long password");
  await page.locator("#auth-submit").click();
  await expect(page.locator("#logout-btn")).toBeVisible();
});

test("a guess in a duel is scored against the engine", async ({ page }) => {
  await page.goto("/duels/eval");
  const duel = page.locator("#eval-root");
  await duel.locator("[data-act=solo]").click();
  await expect(duel.locator("[data-el=board] piece").first()).toBeVisible();
  await duel.locator("[data-act=lock]").click();
  await expect(duel.locator("[data-el=result]")).toBeVisible();
  await expect(duel.locator("[data-el=truth]")).toHaveText(/\d/);
});

const PAGES = [
  "/", "/puzzles", "/profile", "/session", "/openings", "/openings/build", "/openings/practice", "/openings/games", "/openings/import",
  "/openings/map", "/openings/opponent", "/training/endgame", "/training/practice",
  "/game-review", "/game-review/library", "/insights", "/duels/elo", "/duels/eval",
];
for (const width of [390, 820, 1440]) {
  test(`no page is wider than a ${width} px screen`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    for (const path of PAGES) {
      await page.goto(path, { waitUntil: "networkidle" });
      const extra = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
      expect.soft(extra, path).toBeLessThanOrEqual(0);
    }
  });
}

test("an opponent can be looked up and prepared for", async ({ page }) => {
  await page.goto("/openings/opponent");
  await page.getByLabel("Opponent's name").fill("demo_player");
  await page.getByRole("button", { name: "Look them up" }).click();
  await expect(page.locator("#op-opponent [role=status]")).toContainText("7 games");
  await page.locator("#op-opponent .op-list a").first().click();
  await expect(page.locator("#op-build cg-board")).toBeVisible();
  await expect(page.locator("#op-build .op-line")).toContainText("1.");
});

test("settings: distinct arrows are kept and a reminder can be downloaded", async ({ page }) => {
  await page.goto("/profile");
  await page.getByLabel("Arrow colours that are easier").check();
  await expect(page.locator("#pfPrefsStatus")).toHaveText("Saved.");
  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-arrows", "distinct");
  const file = page.waitForEvent("download");
  await page.getByRole("button", { name: "Get the calendar file" }).click();
  expect((await file).suggestedFilename()).toBe("chess-practice.ics");
});

test("the installed app opens without a connection and says so", async ({ page, context }) => {
  await page.goto("/");
  await page.evaluate(() => navigator.serviceWorker.ready);
  await page.reload({ waitUntil: "networkidle" });
  await context.setOffline(true);
  await page.goto("/puzzles");
  await expect(page.locator("#bootError")).toContainText("cannot be reached");
  await context.setOffline(false);
});

for (const late of ["**/api/auth/status", "**/static/shell.js*"]) {
  test(`the sign-in form stays open when ${late} comes late`, async ({ browser }) => {
    const page = await (await browser.newContext()).newPage();
    await page.route(late, async (route) => {
      await new Promise((resolve) => { setTimeout(resolve, 1500); });
      await route.continue();
    });
    await page.goto("/", { waitUntil: "commit" });
    await page.locator("#login-btn").click();
    await expect(page.locator("#auth-overlay")).toBeVisible();
    await expect(page.locator("#home-root")).toBeVisible(); // the page is ready
    await expect(page.locator("#auth-overlay")).toBeVisible();
    // Going somewhere closes it.
    await page.locator("#shell-tabs a[href='/game-review']").click();
    await expect(page.locator("#auth-overlay")).toBeHidden();
  });
}
