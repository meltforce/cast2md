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
