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

test("an opening can be built from the keyboard", async ({ page }) => {
  await page.goto("/daily/repertoire");
  await page.locator('[data-rep="build"]').click();
  const box = page.locator("#dyBuild .cm-move-box input");
  await box.fill("e5");
  await box.press("Enter");
  await expect(box).toHaveAttribute("aria-invalid", "true");
  await box.fill("e4");
  await box.press("Enter");
  await expect(page.locator("#dyBuildSan")).toContainText("e4");
});

const PAGES = [
  "/", "/puzzles", "/profile", "/daily", "/daily/repertoire", "/training/endgame", "/training/practice",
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
