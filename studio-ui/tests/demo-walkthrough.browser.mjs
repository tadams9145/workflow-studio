// Demo walk-through. Run by scripts/demo_walkthrough.py against a seeded loopback --demo.
// Usage: node studio-ui/tests/demo-walkthrough.browser.mjs http://127.0.0.1:PORT EVIDENCE_DIR
// Send the role-to-code JSON object on stdin. Signs each role into its own isolated
// context, opens every screen that role can reach, saves full-page screenshots and
// records console errors, failed requests and uncaught page errors per screen.
import assert from "node:assert/strict";
import { mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const workflow = "finance-acr-demo-v1";
const roles = [
  "analyst",
  "release-owner",
  "requester",
  "reviewer",
  "developer",
  "rule-owner",
];
// The submitter of the seeded requests and the reviewer read their content; nobody else does.
const CONTENT_ROLES = new Set(["requester", "reviewer"]);
const sizes = [
  { width: 1440, height: 900 },
  { width: 1280, height: 720 },
];
const screens = [];
const diagnostics = [];
let browser;
let fatal = null;

const scratch = fileURLToPath(new URL("../../.demo-tmp", import.meta.url));
const supplied = process.argv[2] ?? "";
assert.match(supplied, /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/?$/);
const origin = new URL(supplied).origin;
const evidence = resolve(process.argv[3] ?? "");
assert.ok(evidence.startsWith(scratch + sep));
assert.ok(!process.stdin.isTTY);
const codes = JSON.parse(readFileSync(0, "utf8"));
assert.ok(roles.every((role) => /^[\w-]{16,130}$/.test(codes[role] ?? "")));
const redact = (value) =>
  Object.values(codes).reduce(
    (text, code) => text.split(code).join("[redacted]"),
    String(value),
  );

const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const region = (page, name) => page.getByRole("region", { name, exact: true });
const shown = (locator, timeout = 2500) =>
  locator
    .first()
    .waitFor({ state: "visible", timeout })
    .then(
      () => true,
      () => false,
    );

async function settle(page) {
  await page.waitForLoadState("networkidle", { timeout: 4000 }).catch(() => {});
  await page.waitForTimeout(250);
}

async function signIn(role) {
  const context = await browser.newContext({
    viewport: sizes[0],
    serviceWorkers: "block",
  });
  context.setDefaultTimeout(8000);
  context.setDefaultNavigationTimeout(15000);
  const page = await context.newPage();
  const state = { role, screen: "sign-in", count: 0 };
  const note = (entry) =>
    diagnostics.push({ role, screen: state.screen, ...entry });
  page.on("pageerror", (error) =>
    note({ kind: "page-error", text: redact(error.message).slice(0, 300) }),
  );
  page.on("console", (message) => {
    if (message.type() === "error")
      note({ kind: "console-error", text: redact(message.text()).slice(0, 300) });
  });
  page.on("requestfailed", (request) => {
    const aborted = request.failure()?.errorText === "net::ERR_ABORTED";
    note({
      kind: aborted ? "request-aborted" : "request-failed",
      method: request.method(),
      path: new URL(request.url()).pathname,
    });
  });
  page.on("response", (response) => {
    if (response.status() >= 400)
      note({
        kind: response.status() >= 500 ? "http-5xx" : "http-4xx",
        status: response.status(),
        method: response.request().method(),
        path: new URL(response.url()).pathname,
      });
  });
  await page.goto(origin);
  await page
    .getByRole("heading", { name: "Sign in to Workflow Studio", exact: true })
    .waitFor();
  await button(page, "Switch fixture identity").click();
  const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
  await dialog.getByLabel("Fixture access code").fill(codes[role]);
  await button(dialog, "Use fixture identity").click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await page.locator(".identity-label").innerText(), role);
  mkdirSync(join(evidence, role), { recursive: true });
  return { page, state };
}

// Run one screen: navigate, wait, save a screenshot at each size, and never throw.
async function screen({ page, state }, name, open) {
  state.screen = name;
  state.count += 1;
  const file = `${String(state.count).padStart(2, "0")}-${name}`;
  const entry = { role: state.role, screen: name, reached: true, note: "" };
  try {
    const result = await open();
    if (typeof result === "string") {
      entry.reached = false;
      entry.note = result;
    }
  } catch (error) {
    entry.reached = false;
    entry.note = redact(error.message).split("\n")[0].slice(0, 200);
  }
  if (entry.reached || entry.note.startsWith("!")) {
    await settle(page);
    for (const size of sizes) {
      await page.setViewportSize(size);
      await page.waitForTimeout(150);
      const path = join(evidence, state.role, `${file}-${size.width}.png`);
      await page.screenshot({ path, fullPage: true }).catch(() => {});
    }
    await page.setViewportSize(sizes[0]);
    entry.file = `${state.role}/${file}-1440.png`;
  }
  screens.push(entry);
  return entry.reached;
}

async function walk(role) {
  const session = await signIn(role);
  const { page } = session;
  const open = async (hash) => {
    await page.goto(`${origin}/${hash}`);
    await settle(page);
  };
  const runs = await page.evaluate(async () => {
    const response = await fetch("/api/runs");
    return response.ok ? response.json() : [];
  });
  const run = (status) =>
    runs.find((item) =>
      status === "waiting"
        ? !["completed", "rejected", "failed"].includes(item.status)
        : item.status === status,
    );

  await screen(session, "builder-pricing-review", async () => {
    await open(`#/workflows/${workflow}`);
    if (!(await shown(region(page, "Pricing review canvas"), 6000)))
      return "!The pricing canvas is not shown for this role.";
  });
  await screen(session, "cases-panel", async () => {
    const cases = region(page, "Example cases");
    if (!(await shown(cases))) return "Not shown for this role.";
    await cases.scrollIntoViewIfNeeded();
  });
  await screen(session, "version-panel", async () => {
    const release = region(page, "Release for activation");
    if (!(await shown(release))) return "Not shown for this role.";
    await release.scrollIntoViewIfNeeded();
  });
  await screen(session, "request-form", async () => {
    const request = region(page, "Pricing request");
    if (!(await shown(request))) return "Not shown for this role.";
    await request.scrollIntoViewIfNeeded();
  });
  await screen(session, "new-workflow-dialog", async () => {
    const start = button(page, "New workflow");
    if (!(await shown(start))) return "Not shown for this role.";
    await start.click();
    await page.getByRole("dialog", { name: "New workflow" }).waitFor();
  });
  await page.keyboard.press("Escape");

  await screen(session, "review-inbox", async () => {
    await open("#/reviews");
    await region(page, "Review inbox").waitFor();
  });
  await screen(session, "review-waiting-packet", async () => {
    const pending = page
      .getByRole("navigation", { name: "Review packets" })
      .getByRole("button")
      .filter({ hasText: "Pending" });
    if (!(await shown(pending))) return "No waiting packet is listed for this role.";
    await pending.first().click();
    await page.getByRole("article", { name: "Selected review packet" }).waitFor();
  });

  await screen(session, "run-history", async () => {
    await open("#/runs");
  });
  for (const [name, status] of [
    ["run-approved", "completed"],
    ["run-returned", "rejected"],
    ["run-waiting", "waiting"],
  ]) {
    await screen(session, name, async () => {
      const item = run(status);
      if (!item) return "No such run is listed for this role.";
      await open(`#/runs/${item.id}`);
      // Request content goes to its submitter, reviewers and auditors (06-SPECS.md section
      // 14). Every other role opens the run's outline, with no content in it.
      const outline = page.locator(`[data-run-outline="${item.id}"]`);
      const history = region(page, "Pricing step history");
      if (!CONTENT_ROLES.has(role)) {
        if (!(await shown(outline, 6000))) return "!The run's outline did not open.";
        if (await history.count()) return "!The request's content was shown to this role.";
        return;
      }
      if (!(await shown(history, 6000))) return "!The step history did not open.";
      if (await outline.count()) return "!The outline replaced content this role may read.";
    });
  }

  await screen(session, "api-and-sdk", async () => {
    await open("#/api");
  });

  await screen(session, "rule-editor", async () => {
    await open(`#/workflows/${workflow}`);
    const browse = button(page, "Browse rules");
    if (!(await shown(browse))) return "Browse rules is not shown for this role.";
    await browse.click();
    await page.getByRole("dialog", { name: "Custom logic" }).waitFor();
  });
  const dialog = page.getByRole("dialog", { name: "Custom logic" });
  if (await shown(dialog, 500)) {
    await screen(session, "rule-editor-rule-selected", async () => {
      const rule = dialog.getByLabel("Rule", { exact: true });
      const options = await rule.locator("option").allInnerTexts();
      const target = options.find((label) => /support queue/i.test(label));
      if (!target) return "!The seeded rule is not listed.";
      await rule.selectOption({ label: target });
    });
    for (const [name, wanted] of [
      ["rule-version-approved", /^Approved by/],
      ["rule-version-waiting", /^Waiting for approval/],
    ]) {
      await screen(session, name, async () => {
        const version = dialog.getByLabel("Published version", { exact: true });
        if (!(await shown(version))) return "!No version control is shown.";
        const values = await version
          .locator("option")
          .evaluateAll((items) => items.map((item) => item.value));
        for (const value of values) {
          await version.selectOption(value);
          if (await shown(dialog.getByText(wanted), 1500)) return undefined;
        }
        return "!No version shows this approval state.";
      });
    }
  }
  await page.context().close();
}

try {
  delete process.env.DEBUG;
  delete process.env.PWDEBUG;
  const { chromium } = await import("playwright");
  browser = await chromium.launch({
    headless: true,
    executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
    args: [
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
      "--proxy-server=http://127.0.0.1:1",
      "--proxy-bypass-list=127.0.0.1",
      "--disable-quic",
    ],
  });
  for (const role of roles) {
    try {
      await walk(role);
    } catch (error) {
      screens.push({
        role,
        screen: "walk",
        reached: false,
        note: redact(error.message).split("\n")[0].slice(0, 200),
      });
    }
  }
} catch (error) {
  fatal = redact(error.message).split("\n")[0].slice(0, 200);
  process.exitCode = 1;
} finally {
  if (browser) await browser.close().catch(() => {});
  const count = (kind) => diagnostics.filter((item) => item.kind === kind).length;
  const report = {
    fatal,
    totals: {
      screenshots: screens.filter((item) => item.file).length,
      "console-error": count("console-error"),
      "page-error": count("page-error"),
      "request-failed": count("request-failed"),
      "http-5xx": count("http-5xx"),
      "http-4xx": count("http-4xx"),
      "request-aborted": count("request-aborted"),
    },
    screens,
    diagnostics,
  };
  writeFileSync(join(evidence, "report.json"), JSON.stringify(report, null, 2));
  console.log(JSON.stringify({ fatal, totals: report.totals }));
}
