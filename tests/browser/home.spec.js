const { test, expect } = require("./helpers");

test("a visitor can solve a puzzle and see a review without an account", async ({ browser }) => {
  const page = await (await browser.newContext()).newPage();
  await page.goto("/");
  const input = page.locator("#hmTryMove");
  const status = page.locator("#hmTryStatus");
  await expect(status).toHaveText("White to move and mate in two.");
  await expect(page.locator("#hmTryMore")).toBeHidden();
  await input.fill("Qxe6");
  await input.press("Enter");
  await expect(status).toContainText("lets Black off");
  await input.fill("Qb8+");
  await input.press("Enter");
  await expect(status).toContainText("Now finish it");
  await expect(page.locator("#hmTryBoard piece.black.queen")).toBeVisible();
  await page.waitForTimeout(700);
  await input.fill("Rd8");
  await input.press("Enter");
  await expect(status).toContainText("Checkmate");
  await page.getByRole("link", { name: "See this game reviewed" }).click();
  await expect(page.locator("#reviewMoveSan")).toBeVisible();
});
