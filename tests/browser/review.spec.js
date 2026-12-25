const { test, expect, move } = require("./helpers");

// Each test waits for real analysis. A full one of a short game takes 40 to 70 seconds
// on GitHub's two cores with other tests beside it.
const ANALYSIS = 150000;
test.setTimeout(200000);

const SCHOLAR = `[White "me"]
[Black "you"]
[Result "0-1"]

1. f3 e5 2. g4 Qh4# 0-1`;
const RUY = `[White "anna"]
[Black "ben"]
[Result "*"]

1. e4 e5 2. Nf3 Nc6 3. Bb5 *`;
// Black to move from a set-up position, with a promotion at the end.
const FROM_POSITION = `[SetUp "1"]
[FEN "8/4P1k1/8/8/8/8/8/K7 b - - 0 40"]
[Result "*"]

40... Kf7 41. e8=N *`;

const review = async (page, pgn) => {
  await page.locator("#pgnInput").fill(pgn);
  await page.getByRole("button", { name: "Review this game" }).click();
};
const done = (page) => expect(page.locator("#gameStatus")).toHaveText("", { timeout: ANALYSIS });

test("a pasted game is reviewed, kept, and reopened from its address", async ({ page }) => {
  await page.goto("/game-review");
  await review(page, SCHOLAR);
  await done(page);
  await page.locator("#moveList .move-cell").nth(2).click();
  await expect(page.locator("#reviewMoveSan")).toHaveText("2.g4");
  await expect(page.locator("#reviewMoveBadge")).toHaveText("Blunder");
  await expect(page.locator("#reviewMoveCoach")).toContainText("Qh4#");
  await expect(page.locator("#reviewMoveEval")).toHaveText("−M1");
  expect(page.url()).toContain("ply=3");
  await page.reload();
  await expect(page.locator("#reviewMoveSan")).toHaveText("2.g4");
  await page.locator("#exportPgn").evaluate((a) => fetch(a.href).then((r) => r.text()))
    .then((text) => expect(text).toContain("g4 $4"));
});

test("a mistake can be tried again and comes back in practice", async ({ page }) => {
  await page.goto("/game-review");
  await review(page, SCHOLAR);
  await done(page);
  await page.locator("#moveList .move-cell").nth(2).click();
  await page.locator("#retryStart").click();
  await expect(page.locator("#gameStats")).toBeHidden();
  await move(page, "g2g4", "#volBoard");
  await expect(page.locator("#retryText")).toContainText("the move from the game");
  await page.locator("#retryShow").click();
  await expect(page.locator("#retryText")).toContainText("The best move is");
  await page.locator("#retryClose").click();
  await expect(page.locator("#gameStats")).toBeVisible();
  await page.goto("/training/practice");
  await expect(page.locator("#view-practice [data-el=status]")).toContainText("White to move");
});

test("the side comes from the player's own name, and a second game replaces the first", async ({ page }) => {
  await page.request.put("/api/sync/accounts", { data: { lichess: "Ben" } });
  await page.goto("/game-review");
  await review(page, RUY);
  await expect(page.locator("#gameStats [data-side=black]")).toHaveAttribute("aria-pressed", "true", { timeout: 30000 });
  await expect(page.locator("#volBoard .orientation-black")).toBeVisible();
  await done(page);
  await page.locator("#reviewAnother").click();
  await review(page, FROM_POSITION);
  await done(page);
  await expect(page.locator("#moveList .move-cell")).toHaveCount(2);
  await expect(page.locator("#reviewMoveSan")).toHaveText("40...Kf7");
  await page.keyboard.press("ArrowRight");
  await expect(page.locator("#reviewMoveSan")).toHaveText("41.e8=N");
});

test("text that is not a game is refused in words", async ({ page }) => {
  await page.goto("/game-review");
  await review(page, "hello there");
  await expect(page.locator("#reviewFormStatus")).toContainText("not a readable game");
});

test("without an account the example and a pasted game both work", async ({ page }) => {
  await page.context().clearCookies();
  await page.goto("/game-review");
  await page.locator("#reviewSample").click();
  await expect(page.locator("#reviewMoveSan")).toHaveText("1.e4");
  await expect(page.locator("#reviewCoachText")).toContainText("Your most costly move was");
  await page.locator("#reviewAnother").click();
  await review(page, SCHOLAR);
  await expect(page.locator("#gameStatus")).toContainText("not saved", { timeout: ANALYSIS });
  await page.goto("/game-review/why");
  await expect(page.locator("#famousSanLabel")).toHaveText("18.Na5");
});

test("the library imports several games at once and deletes them", async ({ page }) => {
  await page.goto("/game-review/library");
  await page.getByText("Import PGN files or text").click();
  await page.locator("#libraryPgnInput").fill(
    [SCHOLAR, RUY].map((g, i) => `[Event "${i}"]\n${g}`).join("\n\n"),
  );
  await page.getByRole("button", { name: "Import pasted games" }).click();
  await expect(page.locator("#libraryProgress")).toHaveText("Imported 2 games.", { timeout: ANALYSIS });
  await expect(page.locator("#libraryTableBody tr")).toHaveCount(2);
  await page.locator("#librarySearch").fill("you");
  await expect(page.locator("#libraryTableBody tr")).toHaveCount(1);
  page.on("dialog", (dialog) => dialog.accept());
  await page.locator("#libraryTableBody button").click();
  await expect(page.locator("#libraryTableBody")).toContainText("No games match.");
});

test("the editor analyzes what is on the board", async ({ page }) => {
  await page.goto("/game-review/editor");
  await page.locator("#fenInput").fill("6k1/5ppp/8/8/8/8/5PPP/3R2K1 w - - 0 1");
  await page.keyboard.press("Tab");
  await expect(page.locator("#topLinesList li").first()).toContainText("Rd8#", { timeout: 30000 });
  await expect(page.locator("#evalLabel")).toHaveText("+M1");
  await page.locator("#fenInput").fill("8/8/8/8/8/8/8/8 w - - 0 1");
  await page.keyboard.press("Tab");
  await expect(page.locator("#editorStatus")).toContainText("not possible");
});

for (const width of [390, 1100, 1440]) {
  test(`a review fits a ${width} pixel window`, async ({ page }) => {
    await page.setViewportSize({ width, height: 860 });
    await page.goto("/game-review");
    await review(page, RUY);
    await expect(page.locator("#gameStats")).toBeVisible({ timeout: ANALYSIS });
    const spill = await page.evaluate(() => document.documentElement.scrollWidth - window.innerWidth);
    expect(spill).toBeLessThanOrEqual(0);
    const box = await page.locator("#volBoard cg-board").boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
  });
}

test("the full analysis does not undo what was just done about sharing", async ({ page }) => {
  let release;
  const held = new Promise((done) => { release = done; });
  await page.route("**/api/review", async (route) => {
    if (route.request().postDataJSON().depth_tier === "full") await held;
    await route.continue();
  });
  await page.goto("/game-review");
  await review(page, SCHOLAR);
  await page.getByText("Display and export").click();
  await expect(page.locator("#shareReview")).toBeVisible({ timeout: ANALYSIS }); // the quick result is in
  await page.locator("#shareReview").click();
  await expect(page.locator("#shareStatus")).toContainText("Anyone");
  await page.locator("#shareStop").click();
  await expect(page.locator("#shareStatus")).toHaveText("The link no longer works.");
  release();
  await done(page);
  await expect(page.locator("#shareStatus")).toHaveText("The link no longer works.");
  await expect(page.locator("#shareStop")).toBeHidden();
});

test("a review can be shared with somebody who has no account", async ({ page, browser }) => {
  await page.goto("/game-review");
  await review(page, SCHOLAR);
  await done(page);
  await page.getByText("Display and export").click();
  await page.locator("#shareReview").click();
  await expect(page.locator("#shareStatus")).toContainText("Anyone");
  const { reviews } = await (await page.request.get("/api/reviews")).json();
  const { share_token: token } = await (await page.request.get(`/api/review/${reviews[0].review_id}`)).json();

  const visitor = await (await browser.newContext()).newPage();
  await visitor.goto(`/game-review?shared=${token}&ply=3`);
  await expect(visitor.locator("#reviewMoveSan")).toContainText("2.");
  await expect(visitor.locator("#shareReview")).toBeHidden();
  await expect(visitor).toHaveURL(/shared=/);
  await page.locator("#shareStop").click();
  await expect(page.locator("#shareStatus")).toHaveText("The link no longer works.");
  await visitor.reload();
  await expect(visitor.locator("#reviewFormStatus")).toHaveText("This link no longer works.");
});
