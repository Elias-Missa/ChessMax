const { test: base, expect } = require("playwright/test");

/** `page` is signed in to a new account, and any script error fails the test. */
const test = base.extend({
  page: async ({ page, request }, use, info) => {
    const errors = [];
    page.on("pageerror", (error) => errors.push(error.message));
    await page.request.post("/api/auth/register", {
      data: { email: `t${Date.now()}-${info.workerIndex}-${info.testId}@example.com`, password: "a long password" },
    });
    await use(page);
    expect(errors).toEqual([]);
  },
});

/** Click two squares on the board inside `host`, whichever way round it is. */
async function move(page, uci, host = "#board") {
  for (const square of [uci.slice(0, 2), uci.slice(2, 4)]) {
    const box = await page.locator(`${host} cg-board`).boundingBox();
    const black = await page.locator(`${host} .orientation-black, ${host}.orientation-black`).count();
    const file = square.charCodeAt(0) - 97;
    const rank = Number(square[1]) - 1;
    const x = black ? 7 - file : file;
    const y = black ? rank : 7 - rank;
    await page.mouse.click(box.x + ((x + 0.5) * box.width) / 8, box.y + ((y + 0.5) * box.height) / 8);
  }
}

module.exports = { test, expect, move };
