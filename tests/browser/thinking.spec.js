const fs = require("fs");
const path = require("path");
const { test, expect, move } = require("./helpers");

const read = (name) => JSON.parse(fs.readFileSync(path.join(__dirname, "../../core/constants", name), "utf8"));
const { pairs } = read("twin_positions.json");
const { boards } = read("thinking_positions.json");
const here = (page, name) => page.locator(`#board-actions [data-do=${name}]`);
const boardOf = (fen) => fen.split(" ").slice(0, 2).join(" ");

/** The moves of a thinking board: { uci: { loss, replies } }. */
function judged(fen) {
  const one = boards.find((b) => boardOf(b.fen) === boardOf(fen));
  return Object.fromEntries(one.moves.split(" ").map((x) => {
    const [uci, loss, replies] = x.split(":");
    return [uci, { loss: Number(loss), replies: replies.split(",").filter((r) => r && r !== "*") }];
  }));
}

/** Not a promotion: that would open a choice first. */
const plain = ([uci]) => uci.length === 4;

test("a twin is judged, proved, and shown beside the other board", async ({ page }) => {
  // The coin decides which board comes, so the test answers what is right for it.
  const loaded = page.waitForResponse((r) => r.url().endsWith("/api/twins/next"));
  await page.goto("/training/twins");
  const { question } = await (await loaded).json();
  const pair = pairs.find((p) => p.move === question.move_uci && [p.works, p.fails].includes(question.last_uci)
    && boardOf(p.before).split(" ")[1] !== question.side_to_move);
  const status = page.locator("#twins-status");
  await expect(status).toContainText("Does it work here?");
  await expect(page.locator("#twins-feedback")).toBeHidden();

  const works = pair.works === question.last_uci;
  await here(page, works ? "works" : "fails").click();
  const line = pair.works_line.split(" ");
  if (!works || line.length > 2) {
    await expect(status).toContainText(works ? "what comes next?" : "answer that shows why");
    await move(page, works ? line[2] : pair.replies.split(" ")[0]);
  }
  await expect(page.locator("#twins-feedback")).toContainText("works:");
  await expect(page.locator("#twins-feedback")).toContainText("fails:");
  await expect(page.locator("#twins-feedback")).toHaveClass(/pass/);
  await here(page, "twin").click();
  await expect(here(page, "twin")).toHaveText("Back to yours");
  await expect(page.locator(works ? "#twins-works" : "#twins-fails")).toHaveText("1 of 1");
  await here(page, "next").click();
  await expect(status).toContainText("Does it work here?");
});

test("the buttons work while a line is being shown", async ({ page }) => {
  const loaded = page.waitForResponse((r) => r.url().endsWith("/api/twins/next"));
  await page.goto("/training/twins");
  const { question } = await (await loaded).json();
  const pair = pairs.find((p) => p.move === question.move_uci && [p.works, p.fails].includes(question.last_uci));
  const works = pair.works === question.last_uci;
  await here(page, works ? "works" : "fails").click();
  if (!works || pair.works_line.split(" ").length > 2) await here(page, "show").click();
  await here(page, "next").click();
  await expect(page.locator("#twins-status")).toContainText("Does it work here?", { timeout: 2000 });
});

test("thinking goes through four steps, and the first one that broke is named", async ({ page }) => {
  const loaded = page.waitForResponse((r) => r.url().endsWith("/api/thinking/next"));
  await page.goto("/training/thinking");
  const { question } = await (await loaded).json();
  const moves = Object.entries(judged(question.fen)).filter(plain);
  const status = page.locator("#thinking-status");
  const good = moves.find(([, m]) => !m.loss)?.[0];
  const [bad, { replies }] = moves.find(([uci, m]) => m.loss >= 10 && m.replies.some((r) => r.length === 4) && uci !== good);
  await expect(here(page, "listed")).toBeDisabled();
  const list = page.locator("#thinking-list");

  await move(page, bad);
  await expect(list).not.toBeEmpty();
  // Played again it comes off the list.
  await move(page, bad);
  await expect(list).toBeEmpty();
  await move(page, bad);
  await here(page, "listed").click();
  // With one move on the list there is nothing to choose.
  await expect(status).toContainText("answer? Play the best move for them.");
  await here(page, "back").click();
  await expect(list).not.toBeEmpty();
  await here(page, "listed").click();
  await move(page, replies.find((r) => r.length === 4));
  await expect(status).toContainText("How sure are you");
  await here(page, "sure").click();

  const said = page.locator("#thinking-feedback");
  await expect(said).toContainText("was not on your list");
  await expect(said).toContainText("You were sure.");
  await expect(said).toContainText("Next time");
  await expect(page.locator("#thinking-summary")).toContainText("0 of 1 right");
  await here(page, "mine").click();
  await here(page, "next").click();
  await expect(status).toContainText("Play every move worth a look");
});

test("both come up in a session and lead back into it", async ({ page }) => {
  test.setTimeout(90000);
  await page.request.post("/api/today/setup", { data: { rating: 1300, goal: "endgame", minutes: 45 } });
  const seen = new Set();
  let data = {};
  for (let n = 0; n < 12 && seen.size < 2; n += 1) {
    const { question } = await (await page.request.post("/api/today/next", { data })).json();
    data = { after: question.item, seconds: 60 };
    if (!["think", "twin"].includes(question.kind)) continue;
    seen.add(question.kind);
    await page.goto("/session");
    await expect(page).toHaveURL(new RegExp(`/session/${question.kind}\\?`));
    const button = here(page, "leave");
    await expect(button).toBeVisible();
    await button.click();
    await expect(page).not.toHaveURL(new RegExp(`item=${question.item}\\b`));
    data = {};
  }
  expect([...seen].sort()).toEqual(["think", "twin"]);
});
