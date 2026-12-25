const { test, expect } = require("./helpers");

/** A browser with a push service, which the one in the tests does not have. */
async function withPush(page) {
  await page.context().grantPermissions(["notifications"]);
  await page.addInitScript(() => {
    let device = null;
    const text = (raw) => btoa(String.fromCharCode(...new Uint8Array(raw))).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
    Notification.requestPermission = async () => "granted";
    Object.defineProperty(Notification, "permission", { get: () => "granted" });
    PushManager.prototype.getSubscription = async () => device;
    PushManager.prototype.subscribe = async (options) => {
      if (options.applicationServerKey.length !== 65) throw new Error("not a key");
      const pair = await crypto.subtle.generateKey({ name: "ECDH", namedCurve: "P-256" }, true, ["deriveBits"]);
      const keys = { p256dh: text(await crypto.subtle.exportKey("raw", pair.publicKey)), auth: text(new Uint8Array(16)) };
      const endpoint = `https://fcm.googleapis.com/fcm/send/${crypto.randomUUID()}`;
      device = { endpoint, toJSON: () => ({ endpoint, keys }), unsubscribe: async () => { device = null; } };
      return device;
    };
  });
}

test("reminders are turned on, set and removed", async ({ page }) => {
  await withPush(page);
  await page.goto("/profile");
  const form = page.locator("#pfPush");
  const status = page.locator("#pfPushStatus");
  await form.getByRole("button", { name: "Turn on for this device" }).click();
  await expect(status).toHaveText("On. You can send a test to see one.");
  await expect(page.locator("#pfDevices li")).toContainText("(this one)");
  await expect(form.locator("[name=after_game]")).toBeChecked();
  await expect(form.locator("[name=time]")).toBeDisabled();
  await form.locator("[name=daily]").check();
  await expect(status).toHaveText("Saved.");
  await form.locator("[name=time]").fill("20:15");
  await expect(status).toHaveText("Saved.");
  await expect.poll(async () => (await (await page.request.get("/api/reminders")).json()).settings.daily_at).toBe("20:15");
  await page.locator("#pfDevices").getByRole("button", { name: "Remove" }).click();
  await expect(status).toHaveText("Removed.");
  await expect(page.locator("#pfPushSet")).toBeHidden();
});

test("signing out stops reminders on that browser", async ({ page }) => {
  await withPush(page);
  await page.goto("/profile");
  await page.getByRole("button", { name: "Turn on for this device" }).click();
  await expect(page.locator("#pfDevices li")).toHaveCount(1);
  const forgotten = page.waitForResponse((r) => r.url().endsWith("/api/reminders/devices/forget"));
  await page.locator("#logout-btn").click();
  expect((await forgotten).ok()).toBe(true);
});

test("a message becomes a notification", async ({ page }) => {
  await page.context().grantPermissions(["notifications"]);
  await page.goto("/profile");
  await page.evaluate(() => navigator.serviceWorker.ready.then(() => true));
  const [worker] = page.context().serviceWorkers();
  // This browser has nowhere to show a notification, so note what was asked for.
  const shown = await worker.evaluate(() => new Promise((done) => {
    self.registration.showNotification = async (title, options) => done([title, options.body, options.tag, options.data.url]);
    self.dispatchEvent(new PushEvent("push", {
      data: JSON.stringify({ title: "Two minutes on your last game?", body: "You lost.", url: "/training/debrief", tag: "game" }),
    }));
  }));
  expect(shown).toEqual(["Two minutes on your last game?", "You lost.", "game", "/training/debrief"]);
});
