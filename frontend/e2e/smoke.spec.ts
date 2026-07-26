import { expect, test } from "./fixtures";

const pages = [
  ["/", "Overview"],
  ["/markets", "Markets"],
  ["/trading", "Trading"],
  ["/portfolio", "Portfolio"],
  ["/strategies", "Strategies"],
  ["/agent-lab", "Agent Lab"],
  ["/alerts", "Alerts"],
  ["/audit", "Audit"],
  ["/settings", "Settings"],
] as const;

test("isolated API is healthy and locked to demo analysis mode", async ({ request }) => {
  const health = await request.get("http://127.0.0.1:8000/health");
  expect(health.ok()).toBeTruthy();
  await expect(health.json()).resolves.toMatchObject({
    status: "ok",
    mode: "analysis",
  });

  const runtime = await request.get("http://127.0.0.1:8000/api/v1/runtime");
  expect(runtime.ok()).toBeTruthy();
  await expect(runtime.json()).resolves.toMatchObject({
    runtime: "server",
    environment: "analysis",
    demo_mode: true,
  });
});

for (const [path, title] of pages) {
  test(`${title} route loads without browser or server errors`, async ({ page }) => {
    await page.goto(path);

    await expect(page.getByRole("heading", { name: title, level: 1 })).toBeVisible();
    await expect(page.getByLabel("Application runtime status")).toContainText(
      "Local engine ready",
    );
    await expect(page.getByText("Backend unavailable")).toHaveCount(0);
  });
}
