import { expect, test } from "./fixtures";

test("market snapshot carries its symbol into the trading ticket", async ({ page }) => {
  await page.goto("/markets");

  await expect(page.getByRole("heading", { name: "AAPL", level: 2 })).toBeVisible();
  await expect(
    page.getByText(
      "Simulated market data. Paper execution may still route to a separate broker provider.",
      { exact: true },
    ),
  ).toBeVisible();

  await page.getByRole("button", { name: /Trade AAPL in paper/ }).click();

  await expect(page).toHaveURL(/\/trading\?symbol=AAPL$/);
  await expect(page.getByRole("heading", { name: "Paper trading", level: 2 })).toBeVisible();
  await expect(page.getByLabel("Symbol")).toHaveValue("AAPL");
});

test("analysis mode permits risk preview but blocks order execution", async ({ page }) => {
  await page.goto("/trading");

  await expect(page.getByLabel("Trading environment: analysis")).toBeVisible();
  await expect(page.getByText("Execution mode is analysis, not paper.")).toBeVisible();

  const preview = page.getByRole("button", { name: "Run server risk preview" });
  await expect(preview).toBeEnabled();
  await preview.click();

  await expect(
    page.getByText(/Policy (allows|rejected) this intent/),
  ).toBeVisible();
  await expect(
    page.getByRole("checkbox", { name: /I explicitly approve this paper order/ }),
  ).toBeDisabled();
  await expect(
    page.getByRole("button", { name: /Create & explicitly approve proposal/ }),
  ).toBeDisabled();
});

test("custom strategy drafts can be created and deleted", async ({ page }) => {
  const name = `E2E RSI draft ${Date.now()}`;
  await page.goto("/strategies");

  await page.getByLabel("Name").fill(name);
  await page.getByLabel("Symbols, comma separated").fill("AAPL, MSFT");
  await page.getByRole("button", { name: "Save strategy draft" }).click();

  await expect(page.getByRole("status").filter({ hasText: name })).toContainText(
    "saved as a durable draft",
  );
  const strategy = page.locator("article.panel").filter({ hasText: name });
  await expect(strategy).toBeVisible();

  await strategy.getByRole("button", { name: `Delete ${name}` }).click();
  await expect(page.getByRole("dialog")).toContainText(name);
  await page.getByRole("button", { name: "Delete strategy" }).click();

  await expect(strategy).toHaveCount(0);
});

test("in-app alerts can be created, tested, and deleted", async ({ page }) => {
  const name = `E2E price alert ${Date.now()}`;
  await page.goto("/alerts");

  await page.getByLabel("Name").fill(name);
  await page.getByLabel("Symbol").fill("AAPL");
  await page.getByLabel("Threshold USD").fill("200");
  await page.getByRole("button", { name: "Create in-app alert" }).click();

  await expect(page.getByText("In-app price rule created.")).toBeVisible();
  const alert = page.locator("article").filter({ hasText: name });
  await expect(alert).toBeVisible();

  await alert.getByRole("button", { name: "Test" }).click();
  await expect(page.locator(".mutation-result")).toBeVisible();

  await alert.getByRole("button", { name: `Delete ${name}` }).click();
  await expect(page.getByRole("dialog")).toContainText(name);
  await page.getByRole("button", { name: "Delete alert" }).click();

  await expect(alert).toHaveCount(0);
});
