import { createHash } from "node:crypto";
import { readFile } from "node:fs/promises";
import { fileURLToPath } from "node:url";
import path from "node:path";

const API_VERSION = "2022-11-28";
const FINGERPRINT_PREFIX = "financier-e2e-fingerprint";

function compactError(error) {
  return String(error || "No Playwright error message was recorded.")
    .replace(/\u001b\[[0-9;]*m/g, "")
    .replaceAll("```", "'''")
    .slice(0, 3_000);
}

function normalizedFile(file) {
  const candidate = file || "unknown";
  const relative = path.isAbsolute(candidate)
    ? path.relative(process.cwd(), candidate)
    : candidate;
  return relative.replaceAll("\\", "/");
}

export function collectFailures(report) {
  const failures = [];

  function visitSuite(suite, parentTitles = []) {
    const titles = suite.title ? [...parentTitles, suite.title] : parentTitles;

    for (const spec of suite.specs || []) {
      for (const test of spec.tests || []) {
        const failedResults = (test.results || []).filter((result) =>
          ["failed", "timedOut", "interrupted"].includes(result.status),
        );
        if (failedResults.length === 0) continue;

        const result = failedResults.at(-1);
        failures.push({
          file: normalizedFile(spec.file || suite.file),
          line: spec.line || 0,
          title: [...titles, spec.title, test.title]
            .filter(Boolean)
            .join(" › "),
          error: compactError(
            result.error?.message ||
              result.errors?.map((item) => item.message).join("\n") ||
              result.status,
          ),
        });
      }
    }

    for (const child of suite.suites || []) {
      visitSuite(child, titles);
    }
  }

  for (const suite of report.suites || []) {
    visitSuite(suite);
  }
  return failures;
}

export function failureFingerprint(failure) {
  return createHash("sha256")
    .update(`${failure.file}\n${failure.title}`)
    .digest("hex")
    .slice(0, 16);
}

export function issueMarker(fingerprint) {
  return `<!-- ${FINGERPRINT_PREFIX}:${fingerprint} -->`;
}

export function buildIssueBody(failure, context) {
  const fingerprint = failureFingerprint(failure);
  return [
    issueMarker(fingerprint),
    "## Automated Playwright failure",
    "",
    `**Test:** ${failure.title}`,
    `**Location:** \`${failure.file}:${failure.line}\``,
    `**Commit:** \`${context.sha}\``,
    `**Workflow run:** [${context.runId}](${context.runUrl})`,
    `**Evidence artifact:** \`playwright-evidence-${context.runId}\``,
    "",
    "### Error",
    "",
    "```text",
    failure.error,
    "```",
    "",
    "### Reproduction",
    "",
    "```powershell",
    "Set-Location .\\frontend",
    `npx playwright test "${failure.file}:${failure.line}"`,
    "```",
    "",
    "The CI run used deterministic demo data, analysis trading mode, and live trading disabled.",
  ].join("\n");
}

function titleFor(failure, fingerprint) {
  const testTitle = failure.title.length > 140
    ? `${failure.title.slice(0, 137)}...`
    : failure.title;
  return `[E2E:${fingerprint}] ${testTitle}`;
}

async function githubRequest(route, token, options = {}) {
  const {
    allowedStatuses = [],
    headers = {},
    ...requestOptions
  } = options;
  const response = await fetch(`https://api.github.com${route}`, {
    ...requestOptions,
    headers: {
      Accept: "application/vnd.github+json",
      Authorization: `Bearer ${token}`,
      "Content-Type": "application/json",
      "User-Agent": "financier-playwright-triage",
      "X-GitHub-Api-Version": API_VERSION,
      ...headers,
    },
  });

  if (!response.ok && !allowedStatuses.includes(response.status)) {
    const text = await response.text();
    throw new Error(`GitHub API ${response.status} for ${route}: ${text.slice(0, 1_000)}`);
  }
  if (response.status === 204) return null;
  return response.json();
}

async function ensureLabels(repository, token) {
  const labels = [
    {
      name: "automated-e2e",
      color: "B60205",
      description: "Created from a reproducible scheduled Playwright failure",
    },
    {
      name: "needs-codex-fix",
      color: "5319E7",
      description: "Eligible for the supervised Codex repair task",
    },
  ];

  for (const label of labels) {
    await githubRequest(`/repos/${repository}/labels`, token, {
      method: "POST",
      body: JSON.stringify(label),
      allowedStatuses: [422],
    });
  }
}

async function listOpenAutomationIssues(repository, token) {
  const issues = await githubRequest(
    `/repos/${repository}/issues?state=open&labels=automated-e2e&per_page=100`,
    token,
  );
  return issues.filter((issue) => !issue.pull_request);
}

async function reportFailure(failure, context, openIssues) {
  const fingerprint = failureFingerprint(failure);
  const marker = issueMarker(fingerprint);
  const existing = openIssues.find((issue) => issue.body?.includes(marker));
  const body = buildIssueBody(failure, context);

  if (existing) {
    await githubRequest(
      `/repos/${context.repository}/issues/${existing.number}/comments`,
      context.token,
      {
        method: "POST",
        body: JSON.stringify({
          body: [
            `Failure reproduced again on commit \`${context.sha}\`.`,
            "",
            `Workflow run: [${context.runId}](${context.runUrl})`,
            `Evidence artifact: \`playwright-evidence-${context.runId}\``,
          ].join("\n"),
        }),
      },
    );
    console.log(`Updated existing issue #${existing.number}: ${existing.html_url}`);
    return;
  }

  const issue = await githubRequest(
    `/repos/${context.repository}/issues`,
    context.token,
    {
      method: "POST",
      body: JSON.stringify({
        title: titleFor(failure, fingerprint),
        body,
        labels: ["automated-e2e", "needs-codex-fix"],
      }),
    },
  );
  openIssues.push(issue);
  console.log(`Created issue #${issue.number}: ${issue.html_url}`);
}

async function main() {
  const token = process.env.GITHUB_TOKEN || process.env.GH_TOKEN;
  const repository = process.env.GITHUB_REPOSITORY;
  const runId = process.env.GITHUB_RUN_ID;
  const sha = process.env.GITHUB_SHA;
  const serverUrl = process.env.GITHUB_SERVER_URL || "https://github.com";
  const reportPath =
    process.env.PLAYWRIGHT_JSON_REPORT || "test-results/playwright-results.json";

  if (!token || !repository || !runId || !sha) {
    throw new Error(
      "GITHUB_TOKEN, GITHUB_REPOSITORY, GITHUB_RUN_ID, and GITHUB_SHA are required.",
    );
  }

  const report = JSON.parse(await readFile(reportPath, "utf8"));
  const failures = collectFailures(report);
  if (failures.length === 0) {
    throw new Error("Playwright failed, but the JSON report contained no failed tests.");
  }

  const context = {
    token,
    repository,
    runId,
    sha,
    runUrl: `${serverUrl}/${repository}/actions/runs/${runId}`,
  };

  await ensureLabels(repository, token);
  const openIssues = await listOpenAutomationIssues(repository, token);
  for (const failure of failures) {
    await reportFailure(failure, context, openIssues);
  }
}

const invokedPath = process.argv[1] ? path.resolve(process.argv[1]) : "";
if (invokedPath && fileURLToPath(import.meta.url) === invokedPath) {
  main().catch((error) => {
    console.error(error);
    process.exitCode = 1;
  });
}
