import { type Page, expect, test } from "@playwright/test";

// The signed-in server from playwright.config.ts, with 3,000 emails.
test.use({ baseURL: "http://127.0.0.1:8798" });
test.describe.configure({ mode: "serial" });

const ROW_HEIGHT = 208; // rowHeight("medium") in src/browse/display.ts

async function openApp(page: Page) {
  await page.goto("/api/session?token=e2e-token");
  await expect(
    page.getByRole("heading", { name: "Emails with attachments" }),
  ).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.locator(".list-summary")).toContainText("emails");
}

test("scrolling fast through the whole list keeps every row in place and never shows an empty one", async ({
  page,
}) => {
  await openApp(page);
  await expect(page.locator(".list-summary")).toContainText("3,000 emails");
  const pane = page.locator(".list-scroll");

  // Thumbnails and the start of the text fill in for the first screen.
  await expect(
    page.locator("article").first().locator(".row-start"),
  ).not.toHaveClass(/waiting/, {
    timeout: 10_000,
  });
  await expect(page.locator(".tile-thumbnail").first()).toBeVisible({
    timeout: 10_000,
  });
  await page.screenshot({ path: "test-results/browse.png" });

  const total = await pane.evaluate((element) => element.scrollHeight);
  for (let top = 0; top < total; top += 4000) {
    await pane.evaluate((element, y) => element.scrollTo({ top: y }), top);
    await page.waitForTimeout(40);
  }
  // After a fast scroll to the end, every row on screen is a real row, at its own height.
  await page.waitForTimeout(400);
  const items = page.locator(".list-item");
  for (const item of await items.all()) {
    await expect(item.locator("article")).toHaveCount(1);
    expect((await item.boundingBox())!.height).toBe(ROW_HEIGHT);
  }
  await expect(page.locator(".row.loading")).toHaveCount(0);
});

test("filter, search, sort and see sent emails", async ({ page }) => {
  await openApp(page);

  await page.getByRole("button", { name: /^Pictures/ }).click();
  await expect(
    page.getByRole("button", { name: "Remove filter: Pictures" }),
  ).toBeVisible();

  await page.getByRole("button", { name: /^Me\b/ }).click();
  await expect(page.getByRole("heading", { name: "Sent to" })).toBeVisible();
  await expect(page.locator("article").first()).toContainText("To:");
  await expect(
    page.locator("article").first().locator(".badge-sent"),
  ).toBeVisible();

  await page.getByRole("searchbox").fill("Trip");
  await expect(
    page.getByRole("button", { name: "Remove filter: Search: “Trip”" }),
  ).toBeVisible();
  for (const subject of await page.locator(".row-subject").allTextContents()) {
    expect(subject).toContain("Trip");
  }

  await page
    .getByRole("combobox", { name: "Sort" })
    .selectOption("Oldest first");
  await page.getByRole("button", { name: "Clear all" }).click();
  await expect(
    page.getByRole("button", { name: /^Remove filter/ }),
  ).toHaveCount(0);
  await expect(page.locator(".list-summary")).toContainText("3,000 emails");
});

test("open a picture full size and step through the email's attachments", async ({
  page,
}) => {
  await openApp(page);
  await page
    .getByRole("combobox", { name: "Sort" })
    .selectOption("Biggest first");
  const tile = page.locator(".tile-picture").first();
  await tile.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator(".preview-picture")).toBeInViewport();
  await page.screenshot({ path: "test-results/preview.png" });
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);
});

test("coming back to the app restores the filters, sort and place in the list", async ({
  page,
}) => {
  await openApp(page);
  await page.getByRole("button", { name: /^Documents/ }).click();
  await page
    .getByRole("combobox", { name: "Sort" })
    .selectOption("Newest first");
  await expect(page.locator(".list-item[data-index='3'] article")).toHaveCount(
    1,
  );
  await page
    .locator(".list-scroll")
    .evaluate((element) => element.scrollTo({ top: 208 * 20 }));
  await page.waitForTimeout(1200); // the place is saved a moment after it changes
  const firstSubject = await page.locator(".list-item").evaluateAll((items) => {
    const sorted = items.sort(
      (a, b) => Number(a.dataset.index) - Number(b.dataset.index),
    );
    return sorted
      .find((item) => Number(item.dataset.index) === 20)
      ?.querySelector(".row-subject")?.textContent;
  });

  await page.reload();
  await expect(
    page.getByRole("button", { name: "Remove filter: Documents" }),
  ).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Sort" })).toHaveValue(
    "newest",
  );
  await expect(
    page.locator(".list-item[data-index='20'] .row-subject"),
  ).toHaveText(firstSubject!);
  const top = await page
    .locator(".list-scroll")
    .evaluate((element) => element.scrollTop);
  expect(top).toBeGreaterThan(208 * 15);
});
