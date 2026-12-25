const { test, expect } = require("playwright/test");

test.setTimeout(60000);

async function open(page, path) {
  const name = `daily${Date.now()}${Math.floor(Math.random() * 1e6)}@example.com`;
  await page.request.post("/api/auth/register", { data: { email: name, password: "secret-123" } });
  await page.goto(path);
}

const today = (page) => page.evaluate(() => {
  const d = new Date();
  return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, "0")).join("-");
});

test("the player picks the phases, and a phase needs a minute before it counts", async ({ page }) => {
  await open(page, "/daily");
  await expect(page.locator("#dyPhases .dy-phase")).toHaveCount(5);
  await page.getByText("Choose your phases and length").click();
  for (const name of ["Opening repertoire", "Endgame Arena", "Puzzles from your games", "One loss, reviewed"]) {
    await page.locator("#dyPlan").getByLabel(name, { exact: true }).uncheck();
  }
  await page.locator("#dyPlan").getByLabel("10 minutes").check();
  await expect(page.locator("#dyPhases .dy-phase")).toHaveCount(1);
  await expect(page.locator("#dyPhases")).toContainText("/ 10:00");

  await page.locator("#dyPhases").getByRole("button", { name: "Start" }).click();
  await expect(page).toHaveURL(/\/puzzles/);
  await page.locator("#dyHudDone").click();
  await expect(page.locator("#dyHudTitle")).toContainText("at least a minute");

  await page.request.post("/api/daily/phase/puzzles/heartbeat", { data: { day: await today(page), seconds: 60 } });
  await page.locator("#dyHudDone").click();
  await expect(page).toHaveURL(/\/daily$/);
  await expect(page.locator("#dyRingDone")).toHaveText("1");
  await expect(page.locator("#dyStreak")).toHaveText("1");
  await page.reload();
  await expect(page.locator("#dyPhases .dy-phase")).toHaveCount(1);

  await page.locator("#dyPhases").getByRole("button", { name: "Practise more" }).click();
  await expect(page.locator("#daily-hud")).toBeVisible();
  await expect(page.locator("#dyHudPause")).toHaveText("Pause");
});

test("choices made while an earlier one is being saved are kept", async ({ page }) => {
  await open(page, "/daily");
  await page.getByText("Choose your phases and length").click();
  let held = 0;
  await page.route("**/api/daily/plan", async (route) => {
    if (!held++) await new Promise((done) => { setTimeout(done, 1200); });
    await route.continue();
  });
  const box = (name) => page.locator("#dyPlan").getByLabel(name, { exact: true });
  await box("Opening repertoire").uncheck();
  await box("Endgame Arena").uncheck();
  await box("One loss, reviewed").uncheck();
  await expect(page.locator("#dyPhases .dy-phase")).toHaveCount(2);
  await expect(box("Endgame Arena")).not.toBeChecked();
  expect(held).toBe(2);
  await page.reload();
  await expect(page.locator("#dyPhases .dy-phase")).toHaveCount(2);
});

test("a paused clock stays paused after a reload", async ({ page }) => {
  await open(page, "/daily");
  await page.locator("#dyPhases").getByRole("button", { name: "Start" }).nth(1).click();
  await page.locator("#dyHudPause").click();
  await expect(page.locator("#dyHudPause")).toHaveText("Resume");
  await page.reload();
  await expect(page.locator("#dyHudPause")).toHaveText("Resume");
});
