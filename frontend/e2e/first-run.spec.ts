import { expect, test } from "@playwright/test";

const keyFile = (client: string) => ({
  name: "client_secret_123.json",
  mimeType: "application/json",
  buffer: Buffer.from(
    JSON.stringify({
      installed: {
        client_id: `${client}.apps.googleusercontent.com`,
        client_secret: "secret",
        auth_uri: "https://accounts.google.com/o/oauth2/auth",
        token_uri: "https://oauth2.googleapis.com/token",
      },
    }),
  ),
});

test("first run: add the key, sign in, scan, see the list, use a second account, sign out", async ({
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

  await page.locator("input[type=file]").setInputFiles(keyFile("id"));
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
  await expect(page.locator(".title-count")).toContainText("1,500 emails");
  await expect(page.getByText(/Checked today at/)).toBeVisible();
  await page.screenshot({ path: "test-results/browse-after-first-scan.png" });

  await page.getByRole("button", { name: "Check Gmail" }).click();
  await expect(page.getByRole("button", { name: "Check Gmail" })).toBeVisible();

  // A second account has its own emails and choices.
  const account = page.getByRole("button", { name: /Account:/ });
  const emails = page.locator(".title-count");
  await page
    .getByRole("article")
    .first()
    .getByRole("button", { name: /Keep/ })
    .click();
  await expect(emails).toContainText("1,499 emails");
  await account.click();
  await page.getByRole("menuitem", { name: "Add another account" }).click();
  await expect(
    page.getByRole("heading", { name: "Add another account" }),
  ).toBeVisible();
  await page.screenshot({ path: "test-results/add-account.png" });
  await page.getByRole("button", { name: "Cancel" }).click();
  await expect(emails).toContainText("1,499 emails");

  await account.click();
  await page.getByRole("menuitem", { name: "Add another account" }).click();
  await page.locator("input[type=file]").setInputFiles(keyFile("second"));
  await page.getByRole("link", { name: "Sign in with Google" }).click();
  await expect(emails).toContainText("20 emails");
  await expect(account).toHaveAccessibleName("Account: second@example.com");

  await account.click();
  await expect(
    page.getByRole("menuitem", { name: "person@example.com" }),
  ).toBeVisible();
  await page.screenshot({ path: "test-results/accounts.png" });
  await page.getByRole("menuitem", { name: "person@example.com" }).click();
  await expect(emails).toContainText("1,499 emails");
  await expect(account).toHaveAccessibleName("Account: person@example.com");

  await account.click();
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
