import {
  expect,
  test as base,
  type ConsoleMessage,
  type TestInfo,
} from "@playwright/test";

function formatConsoleMessage(message: ConsoleMessage): string {
  const location = message.location();
  const source = location.url
    ? ` (${location.url}:${location.lineNumber ?? 0}:${location.columnNumber ?? 0})`
    : "";
  return `console.${message.type()}: ${message.text()}${source}`;
}

async function attachDiagnostics(testInfo: TestInfo, issues: string[]) {
  if (issues.length === 0) return;
  await testInfo.attach("browser-diagnostics", {
    body: issues.join("\n"),
    contentType: "text/plain",
  });
}

export const test = base.extend<{ browserDiagnostics: void }>({
  browserDiagnostics: [
    async ({ page }, use, testInfo) => {
      const issues: string[] = [];

      page.on("pageerror", (error) => {
        issues.push(`pageerror: ${error.message}`);
      });
      page.on("console", (message) => {
        if (message.type() === "error") {
          issues.push(formatConsoleMessage(message));
        }
      });
      page.on("response", (response) => {
        if (response.status() >= 500 && response.url().includes("/api/")) {
          issues.push(`${response.status()} ${response.request().method()} ${response.url()}`);
        }
      });

      await use();
      await attachDiagnostics(testInfo, issues);
      expect(issues, "The browser reported unexpected errors").toEqual([]);
    },
    { auto: true },
  ],
});

export { expect };
