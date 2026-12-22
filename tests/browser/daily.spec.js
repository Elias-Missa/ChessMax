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

test("a paused clock stays paused after a reload", async ({ page }) => {
  await open(page, "/daily");
  await page.locator("#dyPhases").getByRole("button", { name: "Start" }).nth(1).click();
  await page.locator("#dyHudPause").click();
  await expect(page.locator("#dyHudPause")).toHaveText("Resume");
  await page.reload();
  await expect(page.locator("#dyHudPause")).toHaveText("Resume");
});

test("Back in the builder keeps to the position a chapter starts from", async ({ page }) => {
  await open(page, "/daily/repertoire?view=build");
  await expect(page.locator("#dyBuild")).toBeVisible();
  const pgn = '[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"]\n\n1. e4 Kd7 2. Kd2 *';
  await page.getByText("Paste a PGN", { exact: true }).click();
  await page.locator("#dyImportText").fill(pgn);
  await page.locator("#dyImportGo").click();
  await expect(page.locator("#dyImportStatus")).toHaveClass(/is-good/);
  await page.locator("#daily-repertoire [data-rep=tree]").click();
  await page.locator("#dyTreeSvg g[data-key]", { hasText: "Kd2" }).click();
  await expect(page.locator("#dyBuildSan")).toHaveText("1. e4 Kd7 2. Kd2");
  await page.locator("#dyBuildBack").click();
  await expect(page.locator("#dyBuildSan")).toHaveText("1. e4 Kd7");
  await expect(page.locator("#dyBuildBoard cg-board piece:not(.ghost)")).toHaveCount(3);
});

test("an empty repertoire offers to import games", async ({ page }) => {
  await open(page, "/daily/repertoire");
  await page.getByRole("link", { name: "Import my games" }).click();
  await expect(page).toHaveURL(/\/profile/);
});

for (const [width, height] of [[390, 844], [1440, 900]]) {
  test(`the builder fits ${width} px`, async ({ page }) => {
    await page.setViewportSize({ width, height });
    await open(page, "/daily/repertoire?view=build");
    await expect(page.locator("#dyBuildCands .dy-cand").first()).toContainText("scores 5");
    const over = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(over).toBeLessThanOrEqual(0);
    await page.locator("#dyBuildCands [data-act=add]").first().click();
    await expect(page.locator("#dyBuildStatus")).toContainText("1 move chosen here");

  });
}
