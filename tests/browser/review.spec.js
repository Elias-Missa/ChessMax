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

test.describe("what a coach sentence can show", () => {
  // The service worker would fetch the example past the page's own requests.
  test.use({ serviceWorkers: "block" });
  test.describe.configure({ timeout: 45000 });

  /** Open the example review with something else to show under one of its moves. */
  async function openWith(page, index, shows) {
    await page.route("**/static/vol/sample.json", async (route) => {
      const data = await (await route.fetch()).json();
      data.report.plies[index].review.shows = shows;
      await route.fulfill({ json: data });
    });
    await page.goto("/game-review?example");
    await page.locator("#moveList .move-cell").nth(index).click();
  }
  /** Black takes the bishop on f3, and White takes back: moves 8 and 9 of the example. */
  const TAKES = {
    kind: "line", fen: "rn1qkbnr/ppp2ppp/3p4/4P3/4P3/5b2/PPP2PPP/RNBQKB1R w KQkq - 0 5",
    line: ["Qxf3", "dxe5", "Bc4"],
  };
  /** What stands on a square. The board is drawn a frame later, so poll it. */
  const at = (page, square) => page.locator("#volBoard").evaluate((node, name) => {
    const board = node.querySelector("cg-board");
    const piece = [...board.querySelectorAll("piece")].find((p) => p.cgKey === name);
    return piece ? piece.className.split(" ").slice(0, 2).join(" ") : null;
  }, square);

  test("the moves behind a reason are played on the large board, and the game comes back", async ({ page }) => {
    await openWith(page, 7, TAKES);
    const shown = page.locator("#reviewShows");
    const evaluation = await page.locator("#evalLabel").textContent();
    await shown.getByRole("button", { name: "Show the moves" }).click();
    await expect(shown.locator("[data-step]")).toHaveText(["5.Qxf3", "dxe5", "6.Bc4"]);
    await expect(shown.locator("[data-step='2']")).toHaveAttribute("aria-current", "", { timeout: 6000 });
    await expect.poll(() => at(page, "c4")).toBe("white bishop");
    await expect(page.locator("#evalLabel")).toHaveText("—"); // it belongs to the game's position

    await shown.locator("[data-step='0']").press("Enter");
    await expect.poll(() => at(page, "c4")).toBeNull();
    await shown.getByRole("button", { name: "Back to the game" }).click();
    await expect(shown.getByRole("button", { name: "Show the moves" })).toBeFocused();
    await expect.poll(() => at(page, "f3")).toBe("black bishop");
    await expect(page.locator("#evalLabel")).toHaveText(evaluation);

    // Going on in the game stops the moves.
    await shown.getByRole("button", { name: "Show the moves" }).click();
    await page.keyboard.press("ArrowRight");
    await expect(page.locator("#reviewMoveSan")).toHaveText("5.Qxf3");
    await page.waitForTimeout(1200);
    await expect(page.locator("#evalLabel")).not.toHaveText("—");
  });

  for (const [name, size] of [["a window", { width: 1440, height: 900 }], ["a phone", { width: 390, height: 844 }]]) {
    test(`without a short reason two positions are compared, in ${name}`, async ({ page }) => {
      await page.setViewportSize(size);
      // Black moved, and the example is seen from Black's side.
      await openWith(page, 7, {
        kind: "positions", moves: 4,
        better: { fen: "r2qkbnr/ppp2ppp/2np4/4P3/4P1b1/2N2N2/PPP2PPP/R1BQKB1R b KQkq - 2 5", line: ["Nc6", "Nc3"], chance: 0.43 },
        played: { fen: "rn1qkbnr/ppp2ppp/3p4/4P3/4P3/5Q2/PPP2PPP/RNB1KB1R b KQkq - 0 5", line: ["Bxf3", "Qxf3"], chance: 0.16 },
      });
      const shown = page.locator("#reviewShows");
      await shown.getByRole("button", { name: "Compare two positions" }).click();
      await expect(shown).toContainText("Which would you rather play as Black?");
      await expect(shown.locator("cg-board")).toHaveCount(2);
      await expect(shown).not.toContainText("%");
      const boards = await shown.locator("cg-board").evaluateAll((all) => all.map((b) => b.getBoundingClientRect()));
      expect(boards[0].top).toBe(boards[1].top); // side by side, and large enough to read
      for (const board of boards) expect(board.width).toBeGreaterThan(130);
      expect(await page.evaluate(() => document.documentElement.scrollWidth - innerWidth)).toBeLessThanOrEqual(0);

      await shown.locator("[data-pick=played]").press("Enter");
      await expect(shown).toContainText("The other one is better.");
      await expect(shown.locator("[data-pick=better]")).toContainText("After Nc6: 43%");
      await expect(shown.locator("[data-pick=played]")).toContainText("After Bxf3: 16%");
      await shown.locator("[data-step]").first().click();
      await expect.poll(() => at(page, "c6")).toBe("black knight");
      await expect(page.locator("#volBoard")).toBeInViewport({ ratio: 1 });
      await expect.poll(() => page.evaluate(() => { // and not under the menu
        const edge = (id) => document.getElementById(id).getBoundingClientRect();
        return edge("volBoard").top - edge("game-review-subnav").bottom;
      })).toBeGreaterThanOrEqual(0);
      await shown.locator("[data-pick=played]").click(); // now it opens the position itself
      await expect(shown.locator("[aria-current]")).toHaveText("5.Qxf3");
      await expect.poll(() => at(page, "f3")).toBe("white queen");
      await shown.getByRole("button", { name: "Back to the game" }).click();
      await expect.poll(() => at(page, "c6")).toBeNull();
    });
  }
});

test("an older full review gets the reasons it lacks", async ({ page }) => {
  const { game_id: game } = await (await page.request.post("/test/game")).json();
  let asked = 0;
  await page.route("**/api/review", (route) => { asked += 1; return route.fulfill({ json: { review_id: game } }); });
  await page.route("**/api/review/*", async (route) => {
    const stored = await (await route.fetch()).json();
    stored.depth_tier = "full";
    stored.lacks_second_look = !asked;
    stored.busy = asked === 1;
    if (asked) asked += 1;
    if (asked > 2) stored.moves[2].note.coach = "It leaves the pawn on e5 undefended.";
    await route.fulfill({ json: stored });
  });
  await page.goto(`/game-review?game=${encodeURIComponent(game)}&ply=3`);
  await expect(page.locator("#reviewMoveCoach")).toContainText("Nf3 was better"); // readable while it waits
  await expect(page.locator("#gameStatus")).toHaveText("Looking for the reasons behind the mistakes…");
  await expect(page.locator("#reviewMoveCoach")).toHaveText("It leaves the pawn on e5 undefended.");
  await expect(page.locator("#gameStatus")).toHaveText("");
});
