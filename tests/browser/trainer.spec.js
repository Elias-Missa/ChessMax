const { test, expect, move } = require("./helpers");

const open = async (page, path) => {
  await page.goto(path);
  await expect(page.locator("#board cg-board piece").first()).toBeVisible();
};

test("a promotion puzzle can be solved with a knight", async ({ page }) => {
  await open(page, "/puzzles?theme=underPromotion");
  await move(page, "c7c8");
  await page.getByRole("button", { name: "knight" }).click();
  await expect(page.locator("#status")).toHaveText("Correct.");
  await expect(page.locator("#feedback")).toContainText("not rated");
});

test("cancelling a promotion leaves the position alone", async ({ page }) => {
  await open(page, "/puzzles?theme=underPromotion");
  await move(page, "c7c8");
  await expect(page.locator(".cm-promotion")).toBeVisible();
  await page.keyboard.press("Escape");
  await expect(page.locator(".cm-promotion")).toHaveCount(0);
  await page.locator("#move-input").fill("c8=N");
  await page.keyboard.press("Enter");
  await expect(page.locator("#status")).toHaveText("Correct.");
});

test("calculating moves pieces without answering", async ({ page }) => {
  await open(page, "/puzzles?theme=mateIn2");
  let asked = 0;
  page.on("request", (r) => { if (r.url().includes("/attempt")) asked += 1; });
  await page.locator("#calc-toggle").click();
  for (const uci of ["d5d8", "e7d8", "e1e8"]) await move(page, uci);
  await expect(page.locator("#calc-toggle")).toHaveText("Stop calculating");
  await page.locator("#calc-toggle").click();
  expect(asked).toBe(0);
  await move(page, "d5d8");
  await expect(page.locator("#status")).toHaveText("Right. Find the next move.");
  await move(page, "e1e8");
  await expect(page.locator("#status")).toHaveText("Correct.");
});

test("a miss names the answer, is saved, and comes back in practice", async ({ page }) => {
  await open(page, "/puzzles?theme=testMiss");
  await page.locator("#hint-button").click();
  await expect(page.locator("#status")).toContainText("Move the marked piece");
  await page.locator("#reveal-button").click();
  await expect(page.locator("#feedback")).toContainText("1... Rc1#");
  await page.locator("#retry-button").click();
  await expect(page.locator("#status")).toContainText("no longer counts");
  await page.goto("/training/practice");
  const status = page.locator("#view-practice [data-el=status]");
  await expect(status).toHaveText("Black to move. Find the move.");
  await move(page, "c3c1");
  await expect(status).toHaveText("Correct.");
  await page.locator("#view-practice [data-el=next]").click();
  await expect(status).toContainText("The next one is due in");
});

test("a puzzle says which idea it had, and that it follows your games, only after the move", async ({ page }) => {
  await page.request.post("/test/remembered");
  // Opening the set is what sorts the mistakes and names their ideas.
  await page.goto("/training/mistakes?tactics=allowed");
  await expect(page.locator("#board cg-board piece").first()).toBeVisible();
  const mate = await (await page.request.get("/api/puzzle/practice/next?theme=mateIn1")).json();
  await page.route("**/api/puzzle/next", async (route) => {
    const usual = await (await route.fetch()).json();
    expect(Object.keys(usual).sort()).toEqual(["fen", "position_id", "replay", "side_to_move"]);
    await route.fulfill({ json: { ...mate, replay: false } });
  });
  await open(page, "/puzzles");
  await expect(page.locator("#view-train")).not.toContainText("idea");
  await page.locator("#reveal-button").click();
  const feedback = page.locator("#feedback");
  await expect(feedback).toContainText("There was a tactic here. The idea: mate in one.");
  await expect(feedback).toContainText("1 mistake from your games had this idea, so it comes up more often here.");
});

test("skipping gives another position and is not counted", async ({ page }) => {
  const first = page.waitForResponse(/\/api\/puzzle\/next/);
  await open(page, "/puzzles");
  const id = (await (await first).json()).position_id;
  const second = page.waitForResponse(/\/api\/puzzle\/next/);
  await page.locator("#skip-button").click();
  expect((await (await second).json()).position_id).not.toBe(id);
  await expect(page.locator("#status")).toContainText("Find the best move");
  await expect(page.locator("#session-seen")).toHaveText("0");
});

test("an arena game can be played, taken back and resigned", async ({ page }) => {
  await page.goto("/training/endgame?study=philidor");
  await expect(page.locator("#eg-status")).toHaveText("Your move.");
  await expect(page.locator("#eg-opponent")).toContainText(/Maia|Stockfish/);
  const legal = await page.evaluate(async () => {
    const { session } = await (await fetch("/api/endgame/active")).json();
    const { Chess } = await import("/vendor/chess.js/dist/esm/chess.js");
    return new Chess(session.fen).moves({ verbose: true }).filter((m) => m.piece === "r")[0];
  });
  await move(page, legal.from + legal.to);
  await expect(page.locator("#eg-status")).toHaveText("Your move.");
  await page.locator("#eg-takeback").click();
  await expect(page.locator("#eg-takebacks")).toHaveText("1");
  await page.locator("#eg-resign").click();
  await expect(page.locator("#eg-result-title")).toHaveText("Not this time");
});

test("an arena game on the clock counts down, survives a reload and is lost at zero", async ({ page }) => {
  await page.goto("/training/endgame?study=philidor&clock=30");
  const left = page.locator("#view-endgame .eg-clock b");
  await expect(left).toHaveText(/^0:(2|30)/);
  await expect(page.locator("#eg-takeback")).toBeHidden();
  await expect(page.locator("#eg-analysis-row")).toBeHidden();
  await expect(left).toHaveText(/^0:2[0-8]$/, { timeout: 8000 });
  await page.reload();
  await expect(left).toHaveText(/^0:[12]/);
  // Jump to the last second instead of waiting for it. The server is asked, and decides.
  await page.route("**/api/endgame/active", async (route) => {
    const response = await route.fetch();
    const { session } = await response.json();
    await route.fulfill({ response, json: { session: { ...session, clock_left: 1 } } });
  });
  await page.route("**/flag", (route) => route.fulfill({ json: {
    session_id: 1, bucket: "drawn", source: "study", user_color: "w", maia_rating: 1500,
    initial_fen: "8/8/8/8/8/4k3/8/4K2R w - - 0 1", fen: "8/8/8/8/8/4k3/8/4K2R w - - 0 1", moves: [],
    status: "finished", result: "loss", passed: false, message: "Your time ran out.", takebacks: 0,
    clock_seconds: 30, clock_left: 0,
  } }));
  await page.reload();
  await expect(page.locator("#eg-result-detail")).toHaveText("Your time ran out.");
  await expect(left).toHaveText("0.0");
});

test("a run of steady moves survives the browser and the server", async ({ page }) => {
  await page.goto("/training/eval-hold");
  const view = page.locator("#view-evalhold");
  await view.getByRole("button", { name: "Start run" }).click();
  await expect(view.locator("[data-el=counter]")).toHaveText("0 / 5", { timeout: 30000 });
  await view.getByRole("button", { name: "Give up" }).click();
  await expect(view.getByRole("button", { name: "Start run" })).toBeVisible();
});

test("a forced line is checked as a whole", async ({ page }) => {
  await page.goto("/training/forced");
  const entered = page.locator("#forced-entered");
  const next = page.locator("#forced-next");
  // The demo bank has one multi-move puzzle, a mate in two.
  await expect(entered).toHaveText("0 / 3");
  // While another one loads, the old board takes no moves that would be lost.
  let resume;
  const loading = new Promise((resolve) => { resume = resolve; });
  await page.route("**/api/forced/next", async (route) => {
    await loading;
    await route.continue();
  }, { times: 1 });
  await next.click();
  try {
    await expect(next).toBeDisabled();
    await move(page, "d5d8");
    await expect(entered).toHaveText("0 / 3");
  } finally {
    resume();
  }
  await expect(next).toBeEnabled();
  // Chessground reports moves asynchronously. Wait for each side's move
  // to appear before clicking on the new position.
  const line = [["d5d8", "Qd8+"], ["e7d8", "Bxd8"], ["e1e8", "Re8#"]];
  for (const [i, [uci, san]] of line.entries()) {
    await move(page, uci);
    await expect(page.locator("#forced-line li").nth(i)).toContainText(san);
  }
  await expect(entered).toHaveText("3 / 3");
  await page.locator("#forced-submit").click();
  await expect(page.locator("#forced-feedback")).toContainText("You saw it all.");
});

test("any position can be played out, with the right move numbers", async ({ page }) => {
  await page.goto("/training/playout");
  await page.locator("#playout-fen").fill("4k3/8/8/8/8/8/4P3/4K3 b - - 0 30");
  await page.locator("#playout-color").selectOption("b");
  await page.locator("#playout-form button").click();
  await expect(page.locator("#playout-status")).toHaveText("Your move.");
  await move(page, "e8e7");
  await expect(page.locator("#playout-moves li").nth(1)).toContainText("31.");
  await expect(page.locator("#playout-moves li").first()).toContainText("30...Ke7");
  await page.locator("#playout-end-button").click();
  await expect(page.locator("#playout-status")).toContainText("Stopped.");
});

test("a guess is compared with the engine", async ({ page }) => {
  await page.goto("/training/guess-eval");
  await page.locator("#guess-submit").click();
  await expect(page.locator("#guess-reveal")).toContainText("Actual:", { timeout: 30000 });
});

test("a tactic that got through is found for the opponent, then stopped", async ({ page }) => {
  await page.request.post("/test/mistakes");
  await page.goto("/training/mistakes?tactics=allowed");
  const status = page.locator("#view-mistakes [data-el=status]");
  const chip = page.locator("#view-mistakes .set-row a[aria-current]");
  await expect(status).toContainText("look at White first. What are they threatening?");
  await expect(page.locator("#topbar-tagline")).toContainText("What are they threatening?");
  await expect(chip).toHaveText("What are they threatening? 2");
  await move(page, "h5f7");
  await expect(status).toHaveText("Right. Qxf7# is mate. Now play a move that stops it.");
  await move(page, "g7g6");
  await expect(status).toHaveText("Correct.");
  await page.locator("#view-mistakes [data-el=next]").click();
  await expect(status).toHaveText("You played g4 here. What does it allow? Play Black's answer.");
  await move(page, "a7a6");
  await expect(status).toHaveText("Missed.");
  await expect(page.locator("#view-mistakes [data-el=feedback]")).toContainText("It allows Qh4# (green). Qh4# is mate.");
  await page.locator("#view-mistakes [data-el=retry]").click();
  await move(page, "d8h4");
  await expect(status).toHaveText("That is the move.");
  await page.locator("#view-mistakes .set-row a", { hasText: "Tactics you missed" }).click();
  await expect(status).toHaveText("No missed tactic from your games yet.");
  await expect(page).toHaveURL(/tactics=missed$/);
});

const IDEAS = require("../../core/constants/idea_positions.json");

/** Answer the card on the board, then open the new position with the same idea. */
async function followUp(page, moves) {
  const view = page.locator("#view-mistakes");
  const status = view.locator("[data-el=status]");
  let answered;
  for (const [i, uci] of moves.entries()) {
    if (i) await expect(status).toHaveText(/^Right\./);
    answered = page.waitForResponse(/\/attempt$/);
    await move(page, uci);
    await answered;
  }
  const { idea, follow_up: position } = await (await answered).json();
  await expect(status).toHaveText("Correct.");
  await expect(view.locator("[data-el=feedback]")).toContainText(`The idea: ${idea}.`);
  await view.getByRole("button", { name: "Same idea, new position" }).click();
  await expect(view.locator("[data-el=kind]")).toHaveText("Same idea, new position");
  await expect(view.locator("[data-el=remove]")).toBeHidden();
  const line = Object.values(IDEAS).filter(Array.isArray).flat().find((e) => e.fen === position.fen).line.split(" ");
  return { view, status, position, line };
}

test("a remembered tactic is asked to its end, then again on a new board", async ({ page }) => {
  await page.request.post("/test/remembered");
  await page.goto("/training/mistakes?tactics=missed");
  await expect(page.locator("#view-mistakes [data-el=status]")).toHaveText("Black to move. Find 2 moves.");
  const { view, status, position, line } = await followUp(page, ["e4d2", "d2b3"]);
  await expect(status).toContainText("A new position with the same idea.");
  const black = position.side_to_move === "b";
  await expect(page.locator("#board")).toHaveClass(black ? /orientation-black/ : /orientation-white/);
  for (let i = 0; i < line.length; i += 2) {
    if (i) await expect(status).toHaveText("Right. Find the next move.");
    const answered = page.waitForResponse(/\/attempt$/);
    await move(page, line[i]);
    await answered;
  }
  await expect(status).toHaveText("Correct.");
  await expect(view.locator("[data-el=feedback]")).toContainText("The idea: a fork.");
  await view.getByRole("button", { name: "Next", exact: true }).click();
  await expect(status).toHaveText("All caught up here. They come back when they are due.");
});

test("an allowed tactic comes back on a new board, seen from the side it happens to", async ({ page }) => {
  await page.request.post("/test/remembered");
  await page.goto("/training/mistakes?tactics=allowed");
  await expect(page.locator("#view-mistakes [data-el=status]")).toContainText("What does it allow?");
  const { view, status, position, line } = await followUp(page, ["d8h4", "e2e4"]);
  const [them, you] = position.side_to_move === "w" ? ["White", "Black"] : ["Black", "White"];
  await expect(status).toHaveText(`You are ${you} and have just moved. What does it allow? Play ${them}'s move.`);
  await expect(page.locator("#board")).toHaveClass(new RegExp(`orientation-${you.toLowerCase()}`));
  const other = await page.evaluate(async ([fen, best]) => {
    const { Chess } = await import("/vendor/chess.js/dist/esm/chess.js");
    return new Chess(fen).moves({ verbose: true }).map((m) => m.from + m.to)
      .find((uci, _i, all) => uci.slice(0, 2) !== best.slice(0, 2) && all.filter((u) => u === uci).length === 1);
  }, [position.fen, line[0]]);
  await move(page, other);
  await expect(status).toHaveText("Missed.");
  await expect(view.locator("[data-el=feedback]")).toContainText("It is in Practice now.");
  await expect(view.locator("[data-el=next]")).toHaveText("Next");
  const { summary } = await (await page.request.get("/api/practice/next")).json();
  expect(summary.by_kind.puzzle.total).toBe(1);
});

test("a move is judged safe or not, and an unsafe one has to be proved", async ({ page }) => {
  await page.request.post("/test/safe");
  await page.goto("/training/safe");
  const ask = page.locator("#safe-status");
  const button = (name) => page.locator("#board-actions").getByRole("button", { name, exact: true });
  for (let i = 0; i < 2; i += 1) {
    await expect(ask).toContainText("Is it safe?");
    const queen = (await ask.textContent()).includes("Qxf6") || (await ask.textContent()).includes("Qf6");
    await button(queen ? "Not safe" : "Safe").click();
    if (queen) {
      await expect(ask).toHaveText("Right, Qf6 is not safe. Play Black's answer.");
      await move(page, "g8f6");
      await expect(page.locator("#safe-feedback")).toContainText("Nxf6 wins a queen.");
    } else {
      await expect(ask).toContainText("Right, Bxc6 is safe. Nothing is lost in the end.");
      await expect(page.locator("#safe-feedback")).toContainText("Nothing is lost in the end.");
    }
    if (!i) await button("Next").click();
  }
  await expect(page.locator("#safe-caught")).toHaveText("1 of 1");
  await expect(page.locator("#safe-trusted")).toHaveText("1 of 1");
});

test("the stats page says whether practice shows in the games, and how sure that is", async ({ page }) => {
  await page.goto("/training/stats");
  await expect(page.locator("#skills-status")).toContainText("This needs reviewed games");
  await page.request.post("/test/skills");
  await page.reload();
  const tactics = page.locator('[data-skill="found"]');
  await expect(tactics.locator(".skill-verdict").first()).toHaveText("Improved");
  await expect(tactics).toContainText("0% before, 92% since of the tactics that mattered, found");
  await expect(tactics).toContainText("12 games before, 12 games since");
  await tactics.getByText("By idea").click();
  await expect(tactics.getByRole("row", { name: "a fork" }).getByRole("cell")).toHaveText([/a fork\s+Improved/, "0 of 12", "11 of 12"]);
  await expect(page.locator("#skills-note")).toContainText("not why");
  const rest = page.locator("#skills-rest");
  await expect(rest.locator("summary")).toHaveText("Not practiced yet (6)");
  await rest.locator("summary").click();
  await expect(rest).toContainText("Endgames");
  await tactics.getByRole("button", { name: "a fork" }).click();
  await expect(page).toHaveURL(/\/game-review\?game=skill.*ply=1/);
});

test("a lost game is looked back on in two minutes", async ({ page }) => {
  await page.request.post("/test/game");
  await page.goto("/training/debrief");
  const status = page.locator("#debrief-status");
  await expect(status).toHaveText("Move 2 · White to play. What would you choose?");
  await move(page, "h2h4");
  await expect(status).toHaveText("Not h4. Try once more, or ask to be shown.");
  await move(page, "g1f3");
  await expect(status).toHaveText("Yes, Nf3. Why did you play Qh5?");
  await expect(page.locator("#debrief-feedback")).toContainText("Qh5");
  await page.getByRole("button", { name: "Play the reply" }).click();
  await page.getByRole("button", { name: "Play the better line" }).click();
  await page.locator("#board-actions").getByRole("button", { name: "I moved too fast" }).click();
  await expect(status).toContainText("For your next game: Once you have chosen a move");
  await expect(page.locator("#debrief-end")).toContainText("Because you said: I moved too fast.");
  await page.goto("/");
  await expect(page.locator("#tdGames li")).toHaveCount(1);
  await expect(page.locator("#tdGo")).toHaveText("Start");
  await expect(page.locator("#tdLesson")).not.toContainText("First, your loss"); // it was looked at already
});

test("a master's moves are guessed in a pawn structure", async ({ page }) => {
  await page.goto("/training/plans");
  const status = page.locator("#plans-status");
  const button = (name) => page.locator("#board-actions").getByRole("button", { name, exact: true });
  await expect(page.locator("#plans-list li")).toHaveCount(3);
  await page.locator("#plans-cards .plan-card").nth(1).click();
  await expect(page).toHaveURL(/structure=/);
  const [answer] = await Promise.all([
    page.waitForResponse((r) => r.url().includes("/api/plans/next")),
    button("Guess a master’s moves").click(),
  ]);
  const { questions } = await answer.json();
  for (let number = 1; number <= questions; number += 1) {
    await expect(status).toContainText("What did", { timeout: 20000 });
    await expect(page.locator("#plans-count")).toHaveText(`${number} of ${questions}`);
    // Any legal move will do: the first piece that can go somewhere.
    const board = page.locator("#board cg-board");
    const pieces = await board.locator("piece").evaluateAll((nodes) => nodes.map((node) => {
      const at = node.getBoundingClientRect();
      return [at.x + at.width / 2, at.y + at.height / 2];
    }));
    for (const [x, y] of pieces) {
      await page.mouse.click(x, y);
      const to = await board.locator("square.move-dest").first().boundingBox({ timeout: 150 }).catch(() => null);
      if (!to) continue;
      await page.mouse.click(to.x + to.width / 2, to.y + to.height / 2);
      const queen = page.locator(".cm-promotion button, #promotion button").first();
      if (await queen.isVisible().catch(() => false)) await queen.click();
      break;
    }
    await expect(page.locator("#plans-feedback")).toBeVisible();
    await expect(status).toContainText("played");
    await button("Next").click();
  }
  await expect(status).toContainText(`of ${questions} good moves`);
  await expect(button("Another game")).toBeVisible();
});

test("only opponents this computer has are offered", async ({ page }) => {
  let offered = [1100, 1300, 1500, 1700, 1900];
  await page.route("**/api/user", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), rating: 2210 } });
  });
  await page.route("**/api/playout/capabilities", async (route) => {
    const response = await route.fetch();
    await route.fulfill({ response, json: { ...(await response.json()), offered_ratings: offered } });
  });

  const lists = { "/training/playout": "#playout-rating", "/training/eval-hold": "#view-evalhold select.maia-ratings" };
  for (const [path, list] of Object.entries(lists)) {
    offered = [1100, 1300, 1500, 1700, 1900];
    await page.goto(path);
    await expect(page.locator(list)).toHaveValue("1900");
    await expect(page.locator(`${list} option`)).toHaveCount(5);

    offered = [...offered, 2000, 2100, 2200, 2300];
    await page.reload();
    await expect(page.locator(list)).toHaveValue("2200");
    await expect(page.locator(`${list} option`)).toHaveCount(9);
  }
});
