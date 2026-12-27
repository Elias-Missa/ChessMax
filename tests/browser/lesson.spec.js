const { test, expect } = require("./helpers");

test("a new player gets a playable lesson and first answers survive a reload", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");
  await expect(page.getByRole("link", { name: "Paste a game" })).toBeInViewport();
  await page.getByRole("link", { name: "Try a sample lesson" }).click();
  const card = page.locator("#tdLesson");
  await expect(card.locator("cg-board piece").first()).toBeVisible();
  await expect(card.locator("h2")).toContainText("Nf6");
  await card.getByRole("button", { name: "No mate in one" }).click();
  await expect(card.locator("h2")).toContainText("Qxf7#");
  await card.getByRole("button", { name: "Try g6" }).click();
  await page.reload();
  await expect(card.locator(".td-kicker")).toContainText("2 of 4");
  for (const allows of [false, false, true]) {
    await card.getByRole("button", { name: allows ? "Yes, there’s mate" : "No mate in one" }).click();
    await expect(card.locator("h2")).toContainText("Correct");
    await card.getByRole("button", { name: /Next position|See my results/ }).click();
  }
  await expect(card.locator("h2")).toContainText("3 of 4");
  await expect(card.locator(".td-comparison")).toContainText("Waiting for reviewed games");
  await card.getByRole("button", { name: "Play again" }).click();
  await expect(card.locator("cg-board")).toBeVisible();
  await card.getByRole("button", { name: "Yes, there’s mate" }).click();
  await page.reload();
  await expect(card.locator("h2")).toContainText("3 of 4");
  await card.getByRole("link", { name: "Back to Today" }).click();
  await expect(page.locator("#tdDaily")).toContainText("Daily check-in");
});

test("pasting a game asks for a side and goes straight to a blind decision", async ({ page }) => {
  await page.request.post("/test/game");
  await page.goto("/?lesson=paste");
  const form = page.locator(".td-paste");
  await form.getByLabel("White").check();
  await form.locator("textarea").fill("bad input");
  await form.getByRole("button").click();
  await expect(form).toContainText("couldn’t read");
  await form.locator("textarea").fill("1. e4 e5 2. Qh5 Nf6 0-1");
  await form.getByRole("button").click();
  await expect(page.locator("#debrief-status")).toContainText("What would you choose?");
  await expect(page.locator("#debrief-status")).not.toContainText("Qh5");
});
