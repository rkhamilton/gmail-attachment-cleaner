import { type Locator, type Page, expect, test } from "@playwright/test";

// Its own signed-in server from playwright.config.ts, with 3,000 emails. Each test builds on the last.
test.use({ baseURL: "http://127.0.0.1:8797" });
test.describe.configure({ mode: "serial" });

const ROW_HEIGHT = 208; // rowHeight("medium") in src/browse/display.ts

async function openApp(page: Page) {
  await page.goto("/api/session?token=e2e-token");
  await expect(page.locator(".list-summary")).toContainText("email", {
    timeout: 15_000,
  });
  await expect(page.locator("article").first()).toBeVisible();
}

const rowAt = (page: Page, index: number): Locator =>
  page.locator(`.list-item[data-index="${index}"] article`);
const progress = (page: Page, reviewed: string) =>
  expect(page.getByText(`${reviewed} of 3,000 reviewed`)).toBeVisible();

test("review with the keyboard only", async ({ page }) => {
  await openApp(page);
  await page.keyboard.press("ArrowDown");
  await expect(rowAt(page, 0)).toBeFocused();
  // Quickly, as a person who has got used to it would.
  await page.keyboard.press("k");
  await page.keyboard.press("r");
  await page.keyboard.press("k");
  await progress(page, "3");
  await expect(rowAt(page, 3)).toBeFocused();
  await expect(rowAt(page, 1).locator(".badge-remove")).toBeVisible();
  await expect(rowAt(page, 0)).toHaveClass(/leaving/);
  await page.keyboard.press("Shift+ArrowDown");
  await page.keyboard.press("Shift+ArrowDown");
  await expect(page.getByText(/^3 selected/)).toBeVisible();
  await page.screenshot({ path: "test-results/marking.png" });
  await page.keyboard.press("k");
  await progress(page, "6");
  await expect(page.getByText("Marked 3 emails Keep.")).toBeVisible();

  // Moving on keeps the current row in view.
  for (let i = 0; i < 12; i++) await page.keyboard.press("ArrowDown");
  await expect(rowAt(page, 17)).toBeFocused();
  await expect(rowAt(page, 17)).toBeInViewport({ ratio: 0.95 });
});

test("a mark key never touches an email scrolled out of view", async ({
  page,
}) => {
  await openApp(page);
  await page.keyboard.press("ArrowDown");
  const pane = page.locator(".list-scroll");
  await pane.evaluate((e, y) => e.scrollTo({ top: y }), ROW_HEIGHT * 100);
  await expect(rowAt(page, 101)).toBeVisible();
  await page.keyboard.press("k");
  await expect(rowAt(page, 0)).toBeInViewport();
  await page.waitForTimeout(200);
  await progress(page, "6");
});

test("Space on a button scrolled out of view brings its row back and presses nothing", async ({
  page,
}) => {
  await openApp(page);
  const keep = rowAt(page, 0).getByRole("button", { name: "Keep" });
  await keep.focus();
  await page
    .locator(".list-scroll")
    .evaluate((e, y) => e.scrollTo({ top: y }), ROW_HEIGHT * 3);
  await page.waitForTimeout(100);
  await page.keyboard.press("Space");
  await expect(rowAt(page, 0)).toBeInViewport({ ratio: 0.95 });
  await expect(keep).toHaveAttribute("aria-pressed", "false");
  await progress(page, "6");
});

test("the queue is right when opened while a mark is still being saved", async ({
  page,
}) => {
  await openApp(page);
  await page.route("**/api/marks", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 300));
    await route.continue();
  });
  await rowAt(page, 0).getByRole("button", { name: "Remove" }).click();
  await page.getByRole("button", { name: /^Queue/ }).click();
  await expect(page.locator("article")).toHaveCount(2);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.locator("article")).toHaveCount(1);
  await progress(page, "6");
});

test("mark everything from one sender with the mouse, undo it, then scroll fast", async ({
  page,
}) => {
  await openApp(page);
  await page.getByRole("button", { name: /^Mom/ }).click();
  await expect(
    page.getByRole("button", { name: "Remove filter: Mom" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "Select all" }).click();
  await page
    .getByRole("region", { name: "Selection" })
    .getByRole("button", { name: "Keep" })
    .click();
  await expect(page.getByText(/^Marked \d+ emails Keep\.$/)).toBeVisible();
  await expect(page.locator(".list-summary")).toContainText("0 emails");

  const pane = page.locator(".list-scroll");
  const height = await pane.evaluate((element) => element.scrollHeight);
  for (let top = 0; top < height; top += 4000) {
    await pane.evaluate((element, y) => element.scrollTo({ top: y }), top);
    await page.waitForTimeout(40);
  }
  await expect(page.locator(".row.loading")).toHaveCount(0);
  for (const item of await page.locator(".list-item").all())
    expect((await item.boundingBox())!.height).toBe(ROW_HEIGHT);

  await page.getByRole("button", { name: "Undo" }).click();
  await progress(page, "6");
  await expect(page.locator(".row.leaving")).toHaveCount(0);
});

test("open a conversation in place", async ({ page }) => {
  await openApp(page);
  const button = page.getByRole("button", {
    name: "1 more in this conversation",
  });
  // Every 25th email in the fake mailbox replies to the one before it.
  await page.getByRole("searchbox").fill("1050");
  await expect(button.first()).toBeVisible();
  await page.getByRole("checkbox").first().check();
  const before = await page.locator("article").count();
  await button.first().click();
  await expect(page.locator("article.inside")).toHaveCount(1);
  expect(await page.locator("article").count()).toBeLessThanOrEqual(before + 1);
  await expect(page.getByText(/^1 selected/)).toBeVisible();
  await page.screenshot({ path: "test-results/conversation.png" });
  await page.getByRole("button", { name: "Hide conversation" }).click();
  await expect(page.locator("article.inside")).toHaveCount(0);
});

test("the queue holds exactly what was queued, and decisions survive reopening", async ({
  page,
}) => {
  await openApp(page);
  await rowAt(page, 0)
    .getByRole("button", { name: "Remove attachments" })
    .click();
  await rowAt(page, 1)
    .getByRole("button", { name: "Remove attachments" })
    .click();
  await expect(page.getByText(/The queue has 3 emails, /)).toBeVisible();
  await page.getByRole("button", { name: "View queue" }).click();
  await expect(page.locator("article")).toHaveCount(3);
  await expect(page.getByRole("searchbox")).toHaveCount(0);
  await expect(page.locator(".row-frees")).toHaveCount(3);
  await page.screenshot({ path: "test-results/queue.png" });
  await page
    .locator("article")
    .first()
    .getByRole("button", { name: "Keep" })
    .click();
  await expect(page.locator("article")).toHaveCount(2);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.locator("article")).toHaveCount(3);

  await page.reload();
  await expect(page.locator(".list-summary")).toContainText("2,992 emails");
  await progress(page, "8");
});

test("run the queue, see it in History, and undo it", async ({ page }) => {
  await openApp(page);
  await page.getByRole("button", { name: /^Queue/ }).click();
  await expect(page.locator("article")).toHaveCount(3);
  const first = page.locator("article").first();
  await first.getByRole("button", { name: "See result" }).click();
  await expect(first.getByText(/Attachments removed:/)).toBeVisible();
  await page.screenshot({ path: "test-results/result.png" });

  await page.getByRole("button", { name: "Run queue" }).click();
  await expect(page.getByRole("alertdialog")).toBeVisible();
  await page.screenshot({ path: "test-results/confirm.png" });
  await page.getByRole("button", { name: "Clean 3 emails" }).click();
  await expect(page.getByRole("progressbar")).toBeVisible();
  await page.screenshot({ path: "test-results/running.png" });
  await expect(
    page.getByText(/^Cleaned 3 emails in \d+ seconds?\./),
  ).toBeVisible();
  await expect(page.getByText("Nothing is queued.")).toBeVisible();
  await progress(page, "8"); // cleaned emails still count

  await page.getByRole("button", { name: "View history" }).click();
  await page.locator(".run-open").click();
  await expect(page.locator(".run-emails li")).toHaveCount(3);
  await page.screenshot({ path: "test-results/history.png" });
  await page
    .getByRole("button", { name: /^Undo “/ })
    .first()
    .click();
  await expect(
    page.getByText(/^Put back 1 email, with attachments in \d+ seconds?\./),
  ).toBeVisible();
  await expect(page.locator(".run-email-state")).toHaveText("Undone");
  await page.getByRole("button", { name: "Undo run" }).click();
  await page.getByRole("button", { name: "Put back" }).click();
  await expect(
    page.getByText(/^Put back 2 emails, with attachments in \d+ seconds?\./),
  ).toBeVisible();
  await expect(page.locator(".run").getByText("Undone").first()).toBeVisible();

  // A scan follows by itself, and the emails can be reviewed again.
  await page.getByRole("button", { name: /^Review/ }).click();
  await expect(page.locator(".list-summary")).toContainText("2,995 emails");
  await progress(page, "5");
});

test("on a narrow screen the list still scrolls by itself, with few rows in the page", async ({
  page,
}) => {
  await page.setViewportSize({ width: 700, height: 900 });
  await openApp(page);
  expect(await page.locator(".list-item").count()).toBeLessThan(30);
  await page.screenshot({ path: "test-results/narrow.png" });
});
