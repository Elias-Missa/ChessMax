const { test, expect, move } = require("./helpers");

// A finger on a small screen, upright and on its side.
test.use({ hasTouch: true, isMobile: true, viewport: { width: 390, height: 844 } });

const PAGES = [
  "/", "/?lesson=sample", "/?lesson=paste", "/puzzles", "/profile", "/session", "/openings", "/openings/build", "/openings/practice", "/openings/games", "/openings/import",
  "/openings/opponent", "/training", "/training/practice", "/training/debrief", "/training/safe", "/training/twins", "/training/thinking", "/training/plans", "/training/lessons", "/training/lessons?lesson=race", "/training/lessons?lesson=plan-carlsbad-with", "/training/lessons?lesson=attack-f7", "/training/lessons?drill=theme-fork", "/training/endgame",
  "/training/guess-eval", "/training/playout", "/training/stats", "/game-review", "/game-review/editor", "/game-review/library",
  "/insights", "/duels/elo", "/duels/eval",
];

for (const [name, width, height] of [["upright", 360, 640], ["on its side", 844, 390]]) {
  test(`every page suits a phone ${name}`, async ({ page }) => {
    test.setTimeout(90000);
    await page.setViewportSize({ width, height });
    await page.request.post("/test/rule"); // The rule on Today, with its result.
    await page.request.post("/test/skills"); // Stats is a long page once there is something to compare.
    for (const path of PAGES) {
      await page.goto(path, { waitUntil: "networkidle" });
      const found = await page.evaluate(() => {
        const seen = [...document.querySelectorAll("input, select, textarea, button, .shell-tab, .shell-subnav a")]
          .filter((node) => node.checkVisibility() && node.getBoundingClientRect().height);
        const label = (node) => node.id || node.className || node.textContent.trim();
        const typed = (node) => node.matches("select, textarea, input:not([type=checkbox], [type=radio], [type=range], [type=file])");
        return {
          sideways: document.documentElement.scrollWidth - innerWidth,
          // Safari zooms into a field with smaller letters.
          zooms: seen.filter((node) => typed(node) && parseFloat(getComputedStyle(node).fontSize) < 16).map(label),
          small: seen.filter((node) => node.matches("button, a, select") && node.getBoundingClientRect().height < 32).map(label),
          boards: [...document.querySelectorAll("cg-board")].filter((node) => node.checkVisibility())
            .map((node) => node.getBoundingClientRect().height).filter((high) => high > innerHeight),
        };
      });
      expect.soft(found, path).toEqual({ sideways: expect.any(Number), zooms: [], small: [], boards: [] });
      expect.soft(found.sideways, path).toBeLessThanOrEqual(0);
    }
  });
}

test("a puzzle is played by tapping, and the bar at the bottom covers nothing", async ({ page }) => {
  await page.goto("/puzzles");
  const board = page.locator("#board cg-board");
  await expect(board.locator("piece").first()).toBeVisible();
  const box = await board.boundingBox();
  const bar = await page.locator(".shell-tabs").boundingBox();
  expect(box.y + box.height).toBeLessThanOrEqual(bar.y);

  // Tap the pieces of the side to move until one of them can go somewhere.
  const cell = box.width / 8;
  const pieces = await board.locator("piece").evaluateAll((nodes) => nodes.map((node) => {
    const at = node.getBoundingClientRect();
    return [at.x + at.width / 2, at.y + at.height / 2];
  }));
  let target = null;
  for (const [x, y] of pieces) {
    await page.touchscreen.tap(x, y);
    target = await board.locator("square.move-dest").first().boundingBox({ timeout: 250 }).catch(() => null);
    if (target) break;
  }
  expect(target, "no piece could be picked up by a tap").not.toBeNull();
  await page.touchscreen.tap(target.x + cell / 2, target.y + cell / 2);
  await expect(board.locator("square.last-move").first()).toBeVisible();
});

test("the next position brings the board back into view", async ({ page }) => {
  await page.request.post("/test/remembered");
  await page.goto("/training/mistakes?tactics=missed");
  const view = page.locator("#view-mistakes");
  const status = view.locator("[data-el=status]");
  await expect(view.locator("[data-set=missed]")).toHaveCSS("column-gap", /[1-9]/);
  await expect(status).toHaveText("Black to move. Find 2 moves.");
  await move(page, "e4d2");
  await expect(status).toHaveText("Right. Find the next move.");
  await move(page, "d2b3");
  await expect(status).toHaveText("Correct.");
  await view.getByRole("button", { name: "Same idea, new position" }).click();
  await expect(status).toContainText("A new position with the same idea.");
  await expect(page.locator("#board")).toBeInViewport({ ratio: 1 });
});

test("More opens what most days do without", async ({ page }) => {
  await page.goto("/openings");
  await page.locator("#shell-more").tap();
  await page.locator(".shell-tab", { hasText: "Puzzles" }).tap();
  await expect(page).toHaveURL(/\/puzzles/);
});
