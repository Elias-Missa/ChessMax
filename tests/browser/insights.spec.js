const { test, expect } = require("./helpers");

// Seven games are fetched and analysed by the real engine, once for all steps.
test.setTimeout(240000);

test("make a report, act on it, and follow its plan", async ({ page }) => {
  page.on("dialog", (dialog) => dialog.accept());
  await page.goto("/insights");
  await expect(page.locator("#insights-ready")).toBeHidden();

  await test.step("a report survives a reload while it is being made", async () => {
    await page.locator("#insights-username").fill("demo_player");
    // Before the server has answered there is no report yet to come back to.
    const started = page.waitForResponse((r) => r.request().method() === "POST" && r.url().endsWith("/api/insights"));
    await page.locator("#insights-generate").click();
    await expect(page.locator("#insights-forge")).toBeVisible();
    expect((await started).ok()).toBe(true);
    await page.reload();
    await expect(page.locator("#insights-status")).toContainText("Making your report");
    await expect(page.locator("#insights-ready")).toBeVisible({ timeout: 200000 });
  });

  await test.step("the tab opens on one summary with one thing to do", async () => {
    await page.goto("/insights");
    await expect(page.locator("#insights-ready-title")).toContainText("7 games");
    await expect(page.locator("#insights-first-title")).not.toBeEmpty();
    await expect(page.locator("#insights-username")).toHaveValue("demo_player");
    await expect(page.locator("#insights-run-list button")).toHaveCount(1);
  });

  await test.step("every question is answered, down to the move it rests on", async () => {
    await expect(page.locator(".an-q")).toHaveCount(12);
    const why = page.locator('.an-q[data-q="why"]');
    await expect(why).toHaveAttribute("open", "");
    await expect(why).toContainText(/You (lost \d of|did not lose)/);
    // Seven games cannot settle anything about a habit, and the page says so.
    await expect(page.locator('.an-q[data-q="tilt"] .an-verdict')).toHaveText("Not enough games");
    const total = Number(await page.locator(".an-big").innerText());
    for (const name of ["By part of the game", "By how you stood"]) {
      await page.getByRole("button", { name }).click();
      const parts = await page.locator(".an-part-pts b").allInnerTexts();
      expect(parts.reduce((sum, n) => sum + Number(n), 0)).toBe(total);
    }
    await page.locator(".an-part").first().click();
    await page.locator(".an-spots button").first().click();
    await expect(page).toHaveURL(/\/game-review\?game=.*ply=/);
    await page.goto("/insights");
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
    const openings = page.getByRole("group", { name: "Openings" });
    await openings.getByRole("button", { name: "Off" }).click();
    await expect(openings.getByRole("button", { name: "Off" })).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator('.sp-block[data-block="openings"]')).toHaveCount(0);
    await openings.getByRole("button", { name: "More" }).click();
    await expect(openings).toContainText("a week");
    await expect(page.locator('.sp-block[data-block="openings"]')).toHaveCount(1);
    // Two quick clicks: the first save is slow, and neither is lost.
    let held = 0;
    await page.route("**/api/study-plan/focus", async (route) => {
      if (!held++) await new Promise((done) => { setTimeout(done, 800); });
      await route.continue();
    });
    const tactics = page.getByRole("group", { name: "Tactics" });
    await openings.getByRole("button", { name: "Less" }).click();
    await tactics.getByRole("button", { name: "More" }).click();
    await expect(tactics.getByRole("button", { name: "More" })).toHaveAttribute("aria-pressed", "true");
    await expect(openings.getByRole("button", { name: "Less" })).toHaveAttribute("aria-pressed", "true");
    await expect(page.locator("[data-tick]").first()).toBeChecked();
    await page.getByRole("button", { name: "Do today's session" }).click();
    await expect(page.locator("#dySource")).toContainText(/Session 2 of \d in week 1 of 4/);
    await page.getByRole("button", { name: "Choose my own phases" }).click();
    await expect(page.locator("#dySource")).toContainText("your own phases");
    await page.getByRole("button", { name: "Take the days from my study plan" }).click();
    await expect(page.locator("#dySource")).toContainText("Session 2");
    await page.goto("/insights");
    await page.locator("#insights-plan").click();
    await page.getByRole("button", { name: "Stop this plan" }).click();
    await expect(page.getByRole("button", { name: "Follow this plan" })).toBeVisible();
  });

  await test.step("the first action opens the drill it names", async () => {
    await page.goto("/insights");
    await page.locator("#insights-first").click();
    await expect(page).not.toHaveURL(/\/insights/);
  });
});
