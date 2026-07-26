import assert from "node:assert/strict";
import test from "node:test";

import {
  buildIssueBody,
  collectFailures,
  failureFingerprint,
  issueMarker,
} from "./report-playwright-failure.mjs";

const report = {
  suites: [
    {
      title: "workflows.spec.ts",
      specs: [
        {
          title: "market snapshot opens a trading ticket",
          file: "e2e/workflows.spec.ts",
          line: 3,
          tests: [
            {
              title: "chromium",
              results: [
                {
                  status: "failed",
                  error: { message: "Expected trading ticket to be visible" },
                },
              ],
            },
          ],
        },
        {
          title: "healthy route",
          file: "e2e/smoke.spec.ts",
          line: 10,
          tests: [{ title: "chromium", results: [{ status: "passed" }] }],
        },
      ],
    },
  ],
};

test("collectFailures returns only actionable Playwright failures", () => {
  const failures = collectFailures(report);

  assert.equal(failures.length, 1);
  assert.deepEqual(failures[0], {
    file: "e2e/workflows.spec.ts",
    line: 3,
    title:
      "workflows.spec.ts › market snapshot opens a trading ticket › chromium",
    error: "Expected trading ticket to be visible",
  });
});

test("failure fingerprints are stable and test-specific", () => {
  const [failure] = collectFailures(report);
  const first = failureFingerprint(failure);
  const second = failureFingerprint({ ...failure });
  const different = failureFingerprint({ ...failure, line: 50, title: "different" });

  assert.match(first, /^[a-f0-9]{16}$/);
  assert.equal(first, second);
  assert.notEqual(first, different);
  assert.equal(issueMarker(first), `<!-- financier-e2e-fingerprint:${first} -->`);
});

test("issue body links evidence and records safe reproduction context", () => {
  const [failure] = collectFailures(report);
  const body = buildIssueBody(failure, {
    runId: "12345",
    runUrl: "https://github.com/RobNel12/Financier/actions/runs/12345",
    sha: "abc123",
  });

  assert.match(body, /playwright-evidence-12345/);
  assert.match(body, /npx playwright test "e2e\/workflows\.spec\.ts:3"/);
  assert.match(body, /analysis trading mode/);
  assert.match(body, /live trading disabled/);
});
