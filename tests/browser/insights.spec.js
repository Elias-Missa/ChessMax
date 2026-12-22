const { test, expect } = require("./helpers");

// Seven games are fetched and analysed by the real engine, once for all steps.
test.setTimeout(240000);

test("make a report, act on it, and follow its plan", async ({ page }) => {
  page.on("dialog", (dialog) => dialog.accept());
  await page.goto("/insights");
  await expect(page.locator("#insights-ready")).toBeHidden();

  await test.step("a report survives a reload while it is being made", async () => {
    await page.locator("#insights-username").fill("demo_player");
    await page.locator("#insights-generate").click();
    await expect(page.locator("#insights-forge")).toBeVisible();
    await page.reload();
    await expect(page.locator("#insights-status")).not.toBeEmpty();
    await expect(page.locator("#insights-ready")).toBeVisible({ timeout: 200000 });
  });

  await test.step("the tab opens on one summary with one thing to do", async () => {
    await page.goto("/insights");
    await expect(page.locator("#insights-ready-title")).toContainText("7 games");
    await expect(page.locator("#insights-first-title")).not.toBeEmpty();
    await expect(page.locator("#insights-username")).toHaveValue("demo_player");
    await expect(page.locator("#insights-run-list button")).toHaveCount(1);
  });

  await test.step("filters narrow the numbers and can be cleared", async () => {
    await page.locator("#insights-open-deep").click();
    const games = page.locator(".kpi").first();
    await expect(games).toContainText("7");
    // The page adds these up from single games; the server did so on its own.
    const { runs } = await (await page.request.get("/api/insights")).json();
    const { metrics } = await (await page.request.get(`/api/insights/${runs[0].run_id}`)).json();
    const { accuracy, record: { score_pct: score } } = metrics.pro.headline;
    await expect(page.locator(".kpi", { hasText: "Accuracy" })).toContainText(`${accuracy.mean.toFixed(1)}%`);
    await expect(page.locator(".kpi", { hasText: "Score" })).toContainText(`${(score * 100).toFixed(1)}%`);
    const whole = await games.innerText();
    await page.locator('[data-filter="color"]').selectOption("white");
    await expect.poll(() => games.innerText()).not.toBe(whole);
    await page.locator("#dash-filter-clear").click();
    await expect.poll(() => games.innerText()).toBe(whole);
  });

  await test.step("a plan can be followed, ticked off and stopped", async () => {
    await page.goto("/insights");
    await page.locator("#insights-plan").click();
    await page.getByRole("button", { name: "Follow this plan" }).click();
    await expect(page.getByRole("heading", { name: "Week 1 of 4" })).toBeVisible();
    await page.locator("[data-tick]").first().check();
    await expect(page.locator(".sp-hero")).toContainText(/1 of \d+ sessions done/);
    await page.reload();
    await expect(page.locator("[data-tick]").first()).toBeChecked();
    await page.getByRole("button", { name: "Stop this plan" }).click();
    await expect(page.getByRole("button", { name: "Follow this plan" })).toBeVisible();
  });

  await test.step("the first action opens the drill it names", async () => {
    await page.goto("/insights");
    await page.locator("#insights-first").click();
    await expect(page).not.toHaveURL(/\/insights/);
  });
});
