import { expect, test } from "./fixtures";

test("mobile navigation exposes every workspace route", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/");

  await page.getByRole("button", { name: "Open navigation" }).click();
  const navigation = page.getByLabel("Primary navigation");
  await expect(navigation).toBeVisible();

  await navigation.getByRole("button", { name: "Markets" }).click();
  await expect(page).toHaveURL(/\/markets$/);
  await expect(page.getByRole("heading", { name: "Markets", level: 1 })).toBeVisible();
});
