const { test, expect } = require("playwright/test");

test.setTimeout(60000);

async function open(page, path) {
  const name = `op${Date.now()}${Math.floor(Math.random() * 1e6)}@example.com`;
  await page.request.post("/api/auth/register", { data: { email: name, password: "secret-123" } });
  await page.goto(path);
}
const save = (page, color, moves) => page.request.post("/api/opening-book/line", { data: { color, moves: moves.split(" ") } });
const type = async (page, view, move) => {
  const box = page.locator(`#op-${view} .cm-move-box input`);
  await box.fill(move);
  await box.press("Enter");
};

test("a line can be built from the keyboard, saved, and taken back", async ({ page }) => {
  await open(page, "/openings/build");
  const rows = page.locator("#op-build .op-move:not(.op-move-head)");
  await expect(rows.first()).toContainText("you score");
  await type(page, "build", "e5");
  await expect(page.locator("#op-build .cm-move-box input")).toHaveAttribute("aria-invalid", "true");
  for (const move of ["e4", "c5", "Nf3"]) await type(page, "build", move);
  await expect(page.locator("#op-build .op-line")).toContainText("Nf3");
  await expect(page.locator("#op-build h1")).toContainText("Sicilian Defense");
  await page.getByRole("button", { name: "Save 3 moves" }).click();
  await expect(page.locator("#op-toast")).toContainText("Saved 3 moves, 2 to practise");
  await expect(page).toHaveURL(/line=e2e4%2Cc7c5%2Cg1f3/);

  await page.getByRole("button", { name: "Back one move" }).click();
  await page.getByRole("button", { name: "Note on Nf3" }).click();
  await page.getByLabel("Why this move?").fill("Ready for d4.");
  await page.getByRole("button", { name: "Save note" }).click();
  await expect(rows.first()).toContainText("Ready for d4.");
  await page.getByRole("button", { name: "Remove Nf3" }).click();
  await expect(page.locator("#op-build .op-move.is-saved")).toHaveCount(0);
  await page.locator("#op-toast").getByRole("button", { name: "Undo" }).click();
  await expect(page.locator("#op-build .op-move.is-saved")).toContainText("Ready for d4.");
});

test("Undo does not wait for the engine", async ({ page }) => {
  await page.route(/candidates.*engine=(quick|full)/, () => {}); // never answers
  await open(page, "/openings/build");
  await expect(page.locator("#op-build .op-move:not(.op-move-head)").first()).toBeVisible();
  await type(page, "build", "e4");
  await page.getByRole("button", { name: "Save 1 move" }).click();
  await expect(page.locator("#op-toast")).toContainText("Saved 1 move", { timeout: 3000 });
});

test("a note being typed survives the engine's answer", async ({ page }) => {
  await open(page, "/openings/build");
  await save(page, "white", "e2e4");
  let answer;
  const held = new Promise((resolve) => { answer = resolve; });
  await page.route(/candidates.*engine=quick/, async (route) => { await held; await route.continue(); });
  await page.reload();
  await page.getByRole("button", { name: "Note on e4" }).click();
  await page.getByLabel("Why this move?").fill("Open lines.");
  answer();
  await expect(page.locator("#op-build .op-eval").first()).toHaveText(/^[+−]?\d/);
  await expect(page.getByLabel("Why this move?")).toHaveValue("Open lines.");
});

test("the engine fills its cells in without moving a row", async ({ page }) => {
  await open(page, "/openings/build");
  const names = () => page.locator("#op-build .op-san b").allInnerTexts();
  await expect(page.locator("#op-build .op-san b").first()).toBeVisible();
  const before = await names();
  const first = page.locator("#op-build .op-move-play").first();
  await first.focus();
  await expect(page.locator("#op-build .op-eval").first()).toHaveText(/^[+−]?\d/);
  expect((await names()).slice(0, before.length)).toEqual(before);
  await expect(first).toBeFocused(); // the row was filled in, not replaced
});

test("the biggest gap opens where an answer is missing", async ({ page }) => {
  await open(page, "/openings");
  await save(page, "white", "e2e4 c7c5 g1f3");
  await page.reload();
  const card = page.locator("#op-home .op-side").first();
  await expect(card.locator(".op-big")).toHaveText(/\d+%/);
  await card.getByRole("link", { name: /Biggest gap: 1\.\.\. e5/ }).click();
  await expect(page.locator("#op-build .op-ask")).toHaveText("What do you play?");
  await expect(page.locator("#op-build .op-line")).toContainText("e5");
});

test("practice shows a new move, asks for it, and brings a miss back", async ({ page }) => {
  await open(page, "/openings/practice");
  await expect(page.locator("#op-practice h1")).toHaveText("No moves to practise yet");
  await expect(page.locator("#op-practice .cm-move-box input")).not.toBeEditable();
  await save(page, "white", "e2e4 e7e5 g1f3");
  await page.reload();
  const says = page.locator("#op-practice .op-says");
  await expect(says).toContainText("New move: e4");
  await type(page, "practice", "e4");
  await expect(says).toContainText("New move: Nf3");
  await type(page, "practice", "Nf3");
  await expect(says).toContainText("Your move");
  await type(page, "practice", "a3");
  await expect(says).toContainText("Your move here is e4");
  await type(page, "practice", "e4");
  await expect(says).toHaveText("Your move");
  await expect(page.locator("#op-practice .op-line")).toHaveText("1. e4 e5");
  await type(page, "practice", "Nf3");
  await expect(page.locator("#op-practice .op-line")).toHaveText("");
  await expect(says).toHaveText("Your move");
  await type(page, "practice", "e4");
  await expect(says).toContainText("1 of 2 right first time (50%)");
});

test("pasted lines are shown before they are saved, and can be taken back", async ({ page }) => {
  await open(page, "/openings/import");
  await page.getByLabel("Paste moves, a PGN, or a Lichess study link").fill(
    "Italian: 1. e4 e5 2. Nf3 Nc6 3. Bc4\nCaro for Black: 1. e4 c6 2. d4 d5",
  );
  await page.getByRole("button", { name: "Read it" }).click();
  await expect(page.locator("[data-chapter]")).toHaveCount(2);
  await expect(page.locator('[data-chapter="1"]').getByLabel("Black")).toBeChecked();
  await page.locator('[data-chapter="1"]').getByLabel("Skip").check();
  await page.getByRole("button", { name: /Import about 5 new moves/ }).click();
  await expect(page.locator("#op-import")).toContainText("Added 5 moves, 3 of them yours");
  await page.getByRole("button", { name: "Undo this import" }).click();
  await expect(page.locator("#op-import")).toContainText("Taken back");
  const tree = await (await page.request.get("/api/opening-book/tree?color=white")).json();
  expect(tree.moves).toBe(0);
});

test("the map opens the board at a position, also inside a set-up chapter", async ({ page }) => {
  await open(page, "/openings");
  const pgn = '[SetUp "1"]\n[FEN "4k3/8/8/8/8/8/4P3/4K3 w - - 0 1"]\n\n1. e4 Kd7 2. Kd2 *';
  await page.request.post("/api/opening-book/import", { data: { color: "white", pgn } });
  await page.goto("/openings/map");
  await page.locator("#op-map g[data-key]", { hasText: "Kd2" }).click();
  await expect(page.locator("#op-build .op-line")).toHaveText(/1\. *e4 *Kd7 *2\. *Kd2/);
  await page.getByRole("button", { name: "Back one move" }).click();
  await expect(page.locator("#op-build .op-line")).toHaveText(/1\. *e4 *Kd7$/);
  await expect(page.locator("#op-build cg-board piece:not(.ghost)")).toHaveCount(3);
});

test("the old address still leads to the repertoire", async ({ page }) => {
  await open(page, "/daily/repertoire");
  await expect(page.getByRole("heading", { name: "Your openings" })).toBeVisible();
  await page.getByRole("link", { name: "Link an account" }).click();
  await expect(page).toHaveURL(/\/profile/);
});
