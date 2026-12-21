import { expect, test } from "@playwright/test";

const key = JSON.stringify({
  installed: {
    client_id: "id.apps.googleusercontent.com",
    client_secret: "secret",
    auth_uri: "https://accounts.google.com/o/oauth2/auth",
    token_uri: "https://oauth2.googleapis.com/token",
  },
});

test("first run: add the key, sign in, scan, see the list, sign out", async ({
  page,
}) => {
  await page.goto("/api/session?token=e2e-token");
  await expect(page).toHaveURL("/");
  await expect(
    page.getByRole("heading", { name: "Set up Gmail Attachment Cleaner" }),
  ).toBeVisible();

  // A wrong file is explained.
  await page.locator("input[type=file]").setInputFiles({
    name: "photo.jpg",
    mimeType: "image/jpeg",
    buffer: Buffer.from("not a key"),
  });
  await expect(page.getByRole("alert")).toContainText(
    "This isn't the file from Google.",
  );

  await page.locator("input[type=file]").setInputFiles({
    name: "client_secret_123.json",
    mimeType: "application/json",
    buffer: Buffer.from(key),
  });
  await page.getByRole("link", { name: "Sign in with Google" }).click();

  await expect(
    page.getByRole("heading", { name: "Finding your emails with attachments" }),
  ).toBeVisible();
  await expect(page.getByRole("progressbar")).toBeVisible();
  await page.screenshot({ path: "test-results/scanning.png" });

  await expect(
    page.getByRole("heading", { name: "Emails with attachments" }),
  ).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.locator(".list-summary")).toContainText("1,500 emails");
  await expect(page.getByText(/Last checked today at/)).toBeVisible();
  await page.screenshot({ path: "test-results/browse-after-first-scan.png" });

  await page.getByRole("button", { name: "Check for new emails" }).click();
  await expect(
    page.getByRole("button", { name: "Check for new emails" }),
  ).toBeVisible();

  await page.getByRole("button", { name: /Account:/ }).click();
  await page.getByRole("menuitem", { name: "Sign out" }).click();
  await page
    .getByRole("alertdialog")
    .getByRole("button", { name: "Sign out" })
    .click();
  await expect(
    page.getByRole("link", { name: "Sign in with Google" }),
  ).toBeVisible();
  await page.screenshot({ path: "test-results/signed-out.png" });
});

test("a page opened without the start command says so", async ({ browser }) => {
  const page = await (await browser.newContext()).newPage();
  await page.goto("/");
  await expect(
    page.getByRole("heading", { name: "Open the app with the start command" }),
  ).toBeVisible();
});
