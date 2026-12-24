import { type Locator, type Page, expect, test } from "@playwright/test";

// Its own signed-in server from playwright.config.ts, with 3,000 emails. Each test builds on the last.
test.use({
  baseURL: "http://127.0.0.1:8797",
  viewport: { width: 1440, height: 900 }, // wide enough for the files to go beside the text
});
test.describe.configure({ mode: "serial" });

const ROW_HEIGHT = 99; // rowHeight() in src/browse/display.ts, for small pictures beside the text

async function openApp(page: Page) {
  await page.goto("/api/session?token=e2e-token");
  await expect(page.locator(".title-count")).toContainText("email", {
    timeout: 15_000,
  });
  await expect(page.locator("article").first()).toBeVisible();
}

const rowAt = (page: Page, index: number): Locator =>
  page.locator(`.list-item[data-index="${index}"] article`);
const remove = (page: Page, index: number) =>
  rowAt(page, index).getByRole("button", { name: /^Remove the files/ });
const goTo = (page: Page, name: RegExp) =>
  page.getByRole("navigation").getByRole("button", { name }).click();

/** How many emails have been decided on, from the app itself. */
const decided = (page: Page, n: number) =>
  expect
    .poll(async () => {
      const state = await (await page.request.get("/api/state")).json();
      return state.review.reviewed;
    })
    .toBe(n);

/** Take the filters off, and wait until that's saved, so the next test doesn't start with them. */
async function showAll(page: Page) {
  const saved = page.waitForResponse((response) => {
    const request = response.request();
    if (!request.url().endsWith("/api/place") || request.method() !== "PUT")
      return false;
    const { filters } = request.postDataJSON();
    return !filters.search && filters.people.length === 0;
  });
  await page.getByRole("button", { name: "Show all emails" }).click();
  await saved;
}

test("decide with the keyboard only", async ({ page }) => {
  await openApp(page);
  await page.keyboard.press("ArrowDown");
  await expect(rowAt(page, 0)).toBeFocused();
  // Quickly, as a person who has got used to it would.
  await page.keyboard.press("k");
  await page.keyboard.press("r");
  await page.keyboard.press("k");
  await decided(page, 3);
  await expect(rowAt(page, 3)).toBeFocused();
  await expect(rowAt(page, 1)).toContainText("Files will be removed");
  await expect(rowAt(page, 0)).toHaveClass(/folded/);
  await page.keyboard.press("Shift+ArrowDown");
  await page.keyboard.press("Shift+ArrowDown");
  await expect(page.getByText("3 emails selected")).toBeVisible();
  await page.screenshot({ path: "test-results/marking.png" });
  await page.keyboard.press("k");
  await decided(page, 6);
  await expect(page.getByText("3 emails will keep their files.")).toBeVisible();

  // Moving on keeps the current row in view.
  for (let i = 0; i < 12; i++) await page.keyboard.press("ArrowDown");
  await expect(rowAt(page, 17)).toBeFocused();
  await expect(rowAt(page, 17)).toBeInViewport({ ratio: 0.95 });
});

test("rows below stay where they are on screen when one above folds", async ({
  page,
}) => {
  await openApp(page);
  await page
    .locator(".content")
    .evaluate((e, y) => e.scrollTo({ top: y }), ROW_HEIGHT * 50);
  await expect(rowAt(page, 51)).toBeVisible();
  const top = async (index: number) =>
    (await rowAt(page, index).boundingBox())!.y;
  const [above, below] = [await top(50), await top(52)];
  await rowAt(page, 51).getByRole("button", { name: /^Keep/ }).click();
  await expect(rowAt(page, 51)).toHaveClass(/folded/);
  expect(await top(50)).toBeCloseTo(above, 0);
  // The one after it moves up, by as much as the row shrank.
  expect(await top(52)).toBeCloseTo(below - (ROW_HEIGHT - 53), 0);
  await rowAt(page, 51).getByRole("button", { name: /^Undo/ }).click();
  await expect(rowAt(page, 51)).not.toHaveClass(/folded/);
  expect(await top(52)).toBeCloseTo(below, 0);
  await decided(page, 6);
});

test("a mark key never touches an email scrolled out of view", async ({
  page,
}) => {
  await openApp(page);
  await page.keyboard.press("ArrowDown");
  const pane = page.locator(".content");
  await pane.evaluate((e, y) => e.scrollTo({ top: y }), ROW_HEIGHT * 100);
  await expect(rowAt(page, 101)).toBeVisible();
  await page.keyboard.press("k");
  await expect(rowAt(page, 0)).toBeInViewport();
  await page.waitForTimeout(200);
  await decided(page, 6);
});

test("Space on a button scrolled out of view brings its row back and presses nothing", async ({
  page,
}) => {
  await openApp(page);
  await rowAt(page, 0).getByRole("button", { name: /^Keep/ }).focus();
  await page
    .locator(".content")
    .evaluate((e, y) => e.scrollTo({ top: y }), ROW_HEIGHT * 7);
  await page.waitForTimeout(100);
  await page.keyboard.press("Space");
  await expect(rowAt(page, 0)).toBeInViewport({ ratio: 0.95 });
  await expect(rowAt(page, 0)).not.toHaveClass(/folded/);
  await decided(page, 6);
});

test("Ready to clean is right when opened while a choice is still being saved", async ({
  page,
}) => {
  await openApp(page);
  await page.route("**/api/marks", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 300));
    await route.continue();
  });
  await remove(page, 0).click();
  await goTo(page, /Ready to clean/);
  await expect(page.locator("article")).toHaveCount(2);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.locator("article")).toHaveCount(1);
  await decided(page, 6);
});

test("decide on everything from one sender with the mouse, undo it, then scroll fast", async ({
  page,
}) => {
  await openApp(page);
  await page.getByRole("checkbox", { name: /^Mom/ }).check();
  await expect(
    page.getByRole("heading", { name: "Emails from Mom" }),
  ).toBeVisible();
  await page.getByRole("checkbox", { name: /^Select all/ }).check();
  await expect(
    page.getByText(/^All [\d,]+ emails from Mom selected$/),
  ).toBeVisible();
  await page.getByRole("button", { name: "Keep files" }).click();
  await expect(
    page.getByRole("heading", { name: / from Mom will keep their files$/ }),
  ).toBeVisible();
  await page.screenshot({ path: "test-results/done.png" });
  await page.getByRole("button", { name: "Undo" }).click();
  await decided(page, 6);

  await expect(page.locator("article").first()).toBeVisible();
  const pane = page.locator(".content");
  const height = await pane.evaluate((element) => element.scrollHeight);
  for (let top = 0; top < height; top += 4000) {
    await pane.evaluate((element, y) => element.scrollTo({ top: y }), top);
    await page.waitForTimeout(40);
  }
  await expect(page.locator(".row.loading")).toHaveCount(0);
  await expect(page.locator(".row.folded")).toHaveCount(0);
  for (const item of await page.locator(".list-item").all())
    expect((await item.boundingBox())!.height).toBe(ROW_HEIGHT);
  await pane.evaluate((element) => element.scrollTo({ top: 0 }));
  await showAll(page);
});

test("open a conversation in place", async ({ page }) => {
  await openApp(page);
  const button = page.getByRole("button", {
    name: "1 more in this conversation",
  });
  // Every 25th email in the fake mailbox replies to the one before it.
  await page.getByRole("searchbox").fill("1050");
  await expect(button.first()).toBeVisible();
  await page.locator("article").first().getByRole("checkbox").check();
  const before = await page.locator("article").count();
  await button.first().click();
  await expect(page.locator("article.inside")).toHaveCount(1);
  expect(await page.locator("article").count()).toBeLessThanOrEqual(before + 1);
  await expect(page.getByText(/1 email selected$/)).toBeVisible();
  await page.screenshot({ path: "test-results/conversation.png" });
  await page.getByRole("button", { name: "Hide conversation" }).click();
  await expect(page.locator("article.inside")).toHaveCount(0);
  await page.getByRole("button", { name: "Cancel" }).click();
  await showAll(page);
});

test("Ready to clean holds exactly what was chosen, and decisions survive reopening", async ({
  page,
}) => {
  await openApp(page);
  await remove(page, 0).click();
  await remove(page, 1).click();
  await expect(
    page.getByText(/Ready to clean\. Total: 3 emails, /),
  ).toBeVisible();
  await page.getByRole("button", { name: "View", exact: true }).click();
  await expect(page.locator("article")).toHaveCount(3);
  await expect(page.getByRole("searchbox")).toHaveCount(0);
  await page.screenshot({ path: "test-results/ready.png" });
  await page
    .getByRole("button", { name: /^Remove “.*” from the list$/ })
    .first()
    .click();
  await expect(page.locator("article")).toHaveCount(2);
  await page.getByRole("button", { name: "Undo" }).click();
  await expect(page.locator("article")).toHaveCount(3);

  await page.reload();
  await expect(page.locator(".title-count")).toContainText("2,992 emails");
  await decided(page, 8);
});

test("clean, see it in Cleaned, and undo it", async ({ page }) => {
  await openApp(page);
  await goTo(page, /Ready to clean/);
  await expect(page.locator("article")).toHaveCount(3);
  const first = page.locator("article").first();
  await first
    .getByRole("button", { name: /as it will be after cleaning$/ })
    .click();
  await expect(first.getByText(/Attachments removed:/)).toBeVisible();
  await page.screenshot({ path: "test-results/result.png" });

  await page.getByRole("button", { name: "Clean 3 emails" }).click();
  const dialog = page.getByRole("alertdialog");
  await expect(dialog).toBeVisible();
  await page.screenshot({ path: "test-results/confirm.png" });
  await dialog.getByRole("button", { name: "Clean 3 emails" }).click();
  await expect(page.getByRole("progressbar")).toBeVisible();
  await page.screenshot({ path: "test-results/running.png" });
  await expect(
    page.getByRole("heading", { name: "3 emails cleaned" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "Cleaning complete" }),
  ).toBeVisible();
  await expect(page.locator("body")).not.toBeFocused(); // though the dialog and Clean have gone
  await decided(page, 8); // cleaned emails still count

  await page.getByRole("button", { name: "View cleaned emails" }).click();
  await page.getByRole("button", { name: /^Emails cleaned/ }).click();
  await expect(page.locator(".run-emails li")).toHaveCount(3);
  await page.screenshot({ path: "test-results/cleaned.png" });
  await page
    .getByRole("button", { name: /^Undo “/ })
    .first()
    .click();
  await expect(
    page.getByRole("heading", { name: "1 email restored" }),
  ).toBeVisible();
  await expect(page.locator(".run-email-state")).toHaveText("Restored");
  await page.locator(".run-undo").click();
  await page.getByRole("button", { name: "Restore 2 emails" }).click();
  await expect(
    page.getByRole("heading", { name: "2 emails restored" }),
  ).toBeVisible();
  await expect(page.locator(".run-state")).toHaveText("Restored");

  // A scan follows by itself, and the emails can be chosen again.
  await goTo(page, /Choose emails/);
  await expect(page.locator(".title-count")).toContainText("2,995 emails");
  await decided(page, 5);
});

test("make pictures smaller, saving the full-size ones first", async ({
  page,
}) => {
  await openApp(page);
  await goTo(page, /Choose emails/);
  await page.getByRole("checkbox", { name: /^1 to 5 MB/ }).check(); // too small to hold a video
  await page
    .getByRole("button", { name: /^Downsize the pictures/ })
    .first()
    .click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("radio", { name: "1 MP" }).click();
  await expect(dialog.getByText(/will free about/)).toBeVisible();
  await page.screenshot({ path: "test-results/downsize.png" });
  await dialog.getByRole("button", { name: "Downsize" }).click();
  await goTo(page, /Ready to clean/);
  await expect(page.getByText("1 MP, 80%")).toBeVisible();
  await page.getByRole("checkbox", { name: /Save the files/ }).click();
  await expect(page.getByText(/in a folder for each sender/)).toBeVisible();
  await page.screenshot({ path: "test-results/options.png" });
  await page.getByRole("button", { name: "Clean 1 email" }).click();
  const asking = page.getByRole("alertdialog");
  await expect(asking).toContainText(
    /Until Trash is emptied, this uses about [\d.]+ [KM]B more storage\./,
  );
  await asking.getByRole("button", { name: "Clean 1 email" }).click();
  await expect(
    page.getByRole("heading", { name: "1 email cleaned" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "View cleaned emails" }).click();
  await page
    .getByRole("button", { name: /^Emails cleaned/ })
    .first()
    .click();
  await expect(
    page.getByText(/Downsized: .* to .*Saved to this computer$/),
  ).toBeVisible();
  await page.screenshot({ path: "test-results/downsized.png" });
  await page
    .getByRole("button", { name: /^Undo “/ })
    .first()
    .click();
  await expect(
    page.getByRole("heading", { name: "1 email restored" }),
  ).toBeVisible();
});

test("make a video smaller", async ({ page }) => {
  await openApp(page);
  await goTo(page, /Choose emails/);
  await page.getByRole("checkbox", { name: /^5 to 10 MB/ }).check(); // mostly a video by itself
  await page.getByRole("checkbox", { name: /^Videos/ }).check();
  await page
    .getByRole("button", { name: /^Downsize the videos/ })
    .first()
    .click();
  const dialog = page.getByRole("dialog");
  await dialog.getByRole("radio", { name: "720p" }).click();
  await expect(dialog.getByText(/will free about/)).toBeVisible();
  await page.screenshot({ path: "test-results/downsize-video.png" });
  await dialog.getByRole("button", { name: "Downsize" }).click();
  await goTo(page, /Ready to clean/);
  await expect(page.getByText("720p, balanced")).toBeVisible();
  await page.getByRole("button", { name: "Clean 1 email" }).click();
  await page
    .getByRole("alertdialog")
    .getByRole("button", { name: "Clean 1 email" })
    .click();
  await expect(
    page.getByRole("heading", { name: "1 email cleaned" }),
  ).toBeVisible();
  await page.getByRole("button", { name: "View cleaned emails" }).click();
  await page
    .getByRole("button", { name: /^Emails cleaned/ })
    .first()
    .click();
  await expect(page.getByText(/Downsized: clip_/)).toBeVisible();
  await page
    .getByRole("button", { name: /^Undo “/ })
    .first()
    .click();
  await expect(
    page.getByRole("heading", { name: "1 email restored" }),
  ).toBeVisible();
});

test("downsize one email after another with D and Enter", async ({ page }) => {
  await openApp(page);
  const state = async () =>
    (await (await page.request.get("/api/state")).json()).review.queue.downsize;
  const before = await state();
  await page.keyboard.press("ArrowDown");
  let done = 0;
  for (let i = 0; i < 12 && done < 2; i++) {
    const row = rowAt(page, i);
    await expect(row).toBeFocused(); // the dialog gave the keyboard on to the next email
    if (await row.getByRole("button", { name: /^Downsize the/ }).count()) {
      await page.keyboard.press("d");
      await expect(page.getByRole("dialog")).toBeVisible();
      await page.keyboard.press("Enter");
      await expect(page.getByRole("dialog")).toBeHidden();
      done += 1;
    } else await page.keyboard.press("ArrowDown");
  }
  expect(done).toBe(2);
  await expect.poll(state).toBe(before + 2);
  await page.getByRole("button", { name: "Undo", exact: true }).click();
  await expect.poll(state).toBe(before + 1);
});

test("on a narrow screen the list still scrolls by itself, with few rows in the page", async ({
  page,
}) => {
  await page.setViewportSize({ width: 700, height: 900 });
  await openApp(page);
  expect(await page.locator(".list-item").count()).toBeLessThan(30);
  await page.screenshot({ path: "test-results/narrow.png" });
});
