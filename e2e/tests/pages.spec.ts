import { test, expect } from "@playwright/test";

// The instance holds the fixtures of src/cast2md/fixtures.py. Searches name
// mode=keyword: the other modes load the embedding model.

// A page that logs an uncaught exception has a script that stopped half way.
test.beforeEach(async ({ page }) => {
  page.on("pageerror", (error) => {
    throw error;
  });
});

test("the start page lists the episodes of every feed, newest first", async ({ page }) => {
  await page.goto("/");
  await expect(page).toHaveURL(/\/episodes$/);
  await expect(page.getByRole("heading", { name: "Episodes", level: 1 })).toBeVisible();
  const text = await page.locator("main").innerText();
  const newest = text.indexOf("An Episode Nobody Queued");
  const oldest = text.indexOf("The Download That Failed");
  expect(newest).toBeGreaterThanOrEqual(0);
  expect(oldest).toBeGreaterThan(newest);
  expect(text).toContain("Brot und Zeit");
});

test("a feed leads to its episodes and a transcript is readable", async ({ page }) => {
  await page.goto("/feeds");
  await page.getByRole("link", { name: "Fixture Engineering" }).first().click();
  await expect(page.getByRole("heading", { name: "Fixture Engineering", level: 1 })).toBeVisible();
  await page.getByRole("link", { name: "Consensus Without Tears" }).first().click();
  await expect(page.getByRole("heading", { name: "Consensus Without Tears", level: 1 })).toBeVisible();
  await expect(page.getByText("A replicated log is only useful").first()).toBeVisible();
});

test("keyword search finds a passage of a transcript", async ({ page }) => {
  await page.goto("/search?mode=keyword");
  await page.locator("#searchQuery").fill("write-ahead");
  await page.getByRole("button", { name: "Search", exact: true }).click();
  await expect(page).toHaveURL(/q=write-ahead/);
  await expect(page.getByText("Consensus Without Tears").first()).toBeVisible();
});

for (const [path, heading] of [
  ["/status", "Status"],
  ["/queue", "Queue"],
  ["/settings", "Settings"],
]) {
  test(`${path} renders`, async ({ page }) => {
    await page.goto(path);
    await expect(page.getByRole("heading", { name: heading, level: 1 })).toBeVisible();
  });
}

test("a position inside a passage opens the transcript there", async ({ page }) => {
  await page.goto("/feeds");
  await page.getByRole("link", { name: "Fixture Engineering" }).first().click();
  await page.getByRole("link", { name: "Consensus Without Tears" }).first().click();
  await page.goto(`${new URL(page.url()).pathname}?t=100`);
  await expect(page.locator(".cue.is-hit")).toContainText("A replicated log is only useful");
});

test("saving the settings sends only what was changed", async ({ page }) => {
  await page.goto("/admin/settings?tab=transcription");
  await expect(page.getByLabel("Whisper Backend")).toBeVisible();
  let sent: Record<string, string> = {};
  // Answered here, so the instance keeps its settings.
  await page.route("**/api/settings", async (route) => {
    if (route.request().method() !== "PUT") return route.continue();
    sent = route.request().postDataJSON().settings;
    await route.fulfill({ json: { message: "saved" } });
  });
  await page.getByLabel("Whisper Backend").selectOption("mlx");
  await page.getByRole("button", { name: "Save", exact: true }).click();
  await expect(page.getByText("saved")).toBeVisible();
  expect(sent).toEqual({ whisper_backend: "mlx" });
});

test("the add dialog shows why a feed was refused", async ({ page }) => {
  await page.goto("/episodes");
  await page.getByRole("button", { name: "Add feed" }).first().click();
  await page.route("**/api/feeds", (route) =>
    route.fulfill({ status: 400, json: { detail: "Not a podcast feed" } }),
  );
  await page.getByLabel("Podcast name, RSS URL or Apple Podcasts link").fill("https://example.invalid/a.xml");
  await page.getByRole("button", { name: "Add podcast from URL" }).click();
  await expect(page.getByText("Not a podcast feed")).toBeVisible();
});

test("the node test shows an offline node as an error and an online one as a success", async ({ page }) => {
  const node = { id: "node-t", name: "mac-studio", url: "http://localhost:8001", status: "online", priority: 10 };
  await page.route("**/api/nodes", (route) => route.fulfill({ json: { nodes: [node], total: 1 } }));
  let result = { online: false, message: "Node 'mac-studio' is offline, last heartbeat 3 h ago" };
  await page.route("**/api/nodes/node-t/test", (route) => route.fulfill({ json: result }));

  await page.goto("/admin/settings?tab=nodes");
  const button = page.getByRole("button", { name: "Test", exact: true });
  await button.click();
  await expect(page.getByRole("alert")).toContainText("is offline, last heartbeat 3 h ago");

  result = { online: true, message: "Node 'mac-studio' is online, last heartbeat 12 s ago" };
  await button.click();
  await expect(page.getByRole("status").filter({ hasText: "is online" })).toBeVisible();
  await expect(page.getByRole("alert")).toHaveCount(0);
});
