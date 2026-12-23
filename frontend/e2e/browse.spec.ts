import { type Page, expect, test } from "@playwright/test";

// The signed-in server from playwright.config.ts, with 3,000 emails.
test.use({
  baseURL: "http://127.0.0.1:8798",
  viewport: { width: 1440, height: 900 }, // wide enough for the files to go beside the text
});
test.describe.configure({ mode: "serial" });

const ROW_HEIGHT = 99; // rowHeight() in src/browse/display.ts, for small pictures beside the text

async function openApp(page: Page) {
  await page.goto("/api/session?token=e2e-token");
  await expect(
    page.getByRole("heading", { name: "Emails with attachments" }),
  ).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.locator(".title-count")).toContainText("emails");
}

test("scrolling fast through the whole list keeps every row in place and never shows an empty one", async ({
  page,
}) => {
  await openApp(page);
  await expect(page.locator(".title-count")).toContainText("3,000 emails");
  const pane = page.locator(".content");

  // Pictures and the start of the text fill in for the first screen.
  await expect(
    page.locator("article").first().locator(".bone.waiting"),
  ).toHaveCount(0, { timeout: 10_000 });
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
  // The bar above the emails is still in reach.
  await expect(
    page.getByRole("checkbox", { name: "Select all 3,000" }),
  ).toBeInViewport();
});

test("every size of picture and window gives rows of the height worked out for them", async ({
  page,
}) => {
  await openApp(page);
  for (const [width, size, height] of [
    [1440, "Large", 251],
    [1024, "Large", 251],
    [1024, "Small", 167],
    [1440, "Small", ROW_HEIGHT],
  ] as const) {
    await page.setViewportSize({ width, height: 900 });
    await page.getByRole("button", { name: `${size} pictures` }).click();
    const rows = page.locator(".list-item:has(article)");
    await expect
      .poll(async () => (await rows.nth(1).boundingBox())?.height)
      .toBe(height);
    // Nothing in a row reaches outside it.
    expect(
      await rows
        .nth(1)
        .locator("article")
        .evaluate(
          (row) =>
            row.scrollWidth <= row.clientWidth &&
            row.scrollHeight <= row.clientHeight,
        ),
    ).toBe(true);
  }
});

test("filter, search, sort and see sent emails", async ({ page }) => {
  await openApp(page);

  await page.getByRole("checkbox", { name: /^Pictures/ }).check();
  await expect(
    page.getByRole("button", { name: "Remove filter: Pictures" }),
  ).toBeVisible();

  await page.getByText("More filters").click();
  await page.getByRole("checkbox", { name: /^Sent by you/ }).check();
  await expect(page.getByRole("heading", { name: "Sent to" })).toBeVisible();
  await expect(page.locator("article").first()).toContainText("To:");
  await expect(
    page.locator("article").first().getByText("Sent", { exact: true }),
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
  await page.getByRole("button", { name: "Show all emails" }).click();
  await expect(
    page.getByRole("button", { name: /^Remove filter/ }),
  ).toHaveCount(0);
  await expect(page.locator(".title-count")).toContainText("3,000 emails");
});

test("open a picture full size and step through the email's files", async ({
  page,
}) => {
  await openApp(page);
  await page
    .getByRole("combobox", { name: "Sort" })
    .selectOption("Biggest first");
  const tile = page.locator(".tile-picture").first();
  await expect(tile.locator("img")).toBeVisible(); // until it's loaded, a click only loads it
  await tile.click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.locator(".preview-picture")).toBeInViewport();
  await page.screenshot({ path: "test-results/preview.png" });
  // It gets the whole window, apart from the bars above and below it.
  const window = page.viewportSize()!;
  const stage = (await dialog.locator(".preview-stage").boundingBox())!;
  expect(stage.width).toBe(window.width);
  expect(stage.height).toBeGreaterThan(window.height - 160);
  await page.keyboard.press("Escape");
  await expect(dialog).toHaveCount(0);

  await tile.click();
  await expect(dialog.locator(".preview-picture")).toBeInViewport();
  await dialog.locator(".preview-stage").click({ position: { x: 20, y: 20 } });
  await expect(dialog).toHaveCount(0);
});

test("coming back to the app restores the filters, sort and place in the list", async ({
  page,
}) => {
  await openApp(page);
  await page.getByRole("checkbox", { name: /^Documents/ }).check();
  await page
    .getByRole("combobox", { name: "Sort" })
    .selectOption("Newest first");
  await expect(page.locator(".list-item[data-index='3'] article")).toHaveCount(
    1,
  );
  await page
    .locator(".content")
    .evaluate((element, y) => element.scrollTo({ top: y }), ROW_HEIGHT * 40);
  await page.waitForTimeout(1200); // the place is saved a moment after it changes
  const subject = page.locator(".list-item[data-index='40'] .row-subject");
  const before = (await subject.textContent())!;

  await page.reload();
  await expect(
    page.getByRole("button", { name: "Remove filter: Documents" }),
  ).toBeVisible();
  await expect(page.getByRole("combobox", { name: "Sort" })).toHaveValue(
    "newest",
  );
  await expect(subject).toHaveText(before);
  const top = await page
    .locator(".content")
    .evaluate((element) => element.scrollTop);
  expect(top).toBeGreaterThan(ROW_HEIGHT * 35);
});
