/** Owned foreground server sessions; real restart and browser status rehearsal. */
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn, spawnSync } from "node:child_process";
import { fileURLToPath } from "node:url";
import { chromium } from "../studio-ui/node_modules/playwright/index.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const port = process.env.STUDIO_BROWSER_PORT || "8789";
assert(/^\d{4,5}$/.test(port) && Number(port) >= 1024 && Number(port) <= 65535);
const base = `http://127.0.0.1:${port}`;
const output = path.resolve(
  root,
  process.env.STUDIO_BROWSER_OUTPUT_DIR || "provenance/milestone2/browser-durable",
);
const uiDirectory = path.resolve(
  root,
  process.env.STUDIO_BROWSER_UI_DIR || "provenance/milestone2/ui",
);
fs.mkdirSync(output, { recursive: true });
const temporary = fs.mkdtempSync(
  path.join(os.tmpdir(), "workflow-studio-durable-browser-"),
);
const database = path.join(temporary, "studio.sqlite");
const python = path.join(root, ".venv/bin/python");
const report = {
  passed: false,
  checks: [],
  externalRequests: [],
  pageErrors: [],
  accessibility: [],
  server: {
    port,
    command: ".venv/bin/python -m workflow_studio_server.server",
    workingDirectory: root,
    uiDirectory,
  },
};
let server, browser;
const check = (name) => {
  report.checks.push(name);
  console.log(`PASS ${name}`);
};
function child(action, ...extra) {
  const result = spawnSync(
    python,
    [
      "scripts/recovery_demo.py",
      "--child",
      action,
      "--database",
      database,
      ...extra,
    ],
    { cwd: root, encoding: "utf8", timeout: 30000 },
  );
  assert([0, 73].includes(result.status), "Guarded fixture child failed");
  return result;
}
async function closed() {
  await assert.rejects(fetch(`${base}/api/session`));
}
async function start(noWorker) {
  await closed();
  server = spawn(
    python,
    [
      "-m",
      "workflow_studio_server.server",
      "--port",
      port,
      "--database",
      database,
      "--ui-directory",
      uiDirectory,
      ...(noWorker ? ["--no-worker"] : []),
    ],
    { cwd: root, stdio: ["ignore", "pipe", "pipe"] },
  );
  await new Promise((resolve, reject) => {
    const timer = setTimeout(
      () => reject(Error("Server startup timeout")),
      15000,
    );
    server.once("exit", () => {
      clearTimeout(timer);
      reject(Error("Server exited before ready"));
    });
    server.stdout.on("data", (data) => {
      if (data.toString().includes("Workflow Studio:")) {
        clearTimeout(timer);
        resolve();
      }
    });
  });
}
async function stop() {
  if (!server || server.exitCode !== null) return;
  const process = server;
  const exit = new Promise((resolve, reject) => {
    const timer = setTimeout(() => {
      process.kill("SIGKILL");
      reject(Error("Server failed normal shutdown"));
    }, 15000);
    process.once("exit", () => {
      clearTimeout(timer);
      resolve();
    });
  });
  process.kill("SIGINT");
  await exit;
  server = undefined;
  await closed();
}
try {
  const prepared = JSON.parse(child("prepare").stdout);
  assert.equal(
    child("work", "--stage", "after_commit", "--node", "case").status,
    73,
  );
  await start(true);
  browser = await chromium.launch({
    headless: true,
    args: [
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost",
      "--proxy-server=http://127.0.0.1:1",
      "--proxy-bypass-list=127.0.0.1",
      "--disable-quic",
    ],
    ...(process.env.STUDIO_BROWSER_EXECUTABLE
      ? { executablePath: process.env.STUDIO_BROWSER_EXECUTABLE }
      : {}),
  });
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1100 },
    reducedMotion: "reduce",
  });
  let loseResponse = false;
  await context.route("**/*", async (route) => {
    const url = new URL(route.request().url());
    if (url.origin !== base) {
      report.externalRequests.push(url.origin);
      return route.abort();
    }
    if (url.pathname === "/__test_axe.js")
      return route.fulfill({
        contentType: "text/javascript",
        body: fs.readFileSync(
          path.join(root, "studio-ui/node_modules/axe-core/axe.min.js"),
          "utf8",
        ),
      });
    if (url.pathname === "/api/submissions" && loseResponse) {
      loseResponse = false;
      await route.fetch();
      return route.abort();
    }
    return route.continue();
  });
  const page = await context.newPage();
  page.on("pageerror", (error) => report.pageErrors.push(error.message));
  async function audit(name) {
    await page.addScriptTag({ url: `${base}/__test_axe.js` });
    const result = await page.evaluate(() =>
      window.axe.run(document, {
        runOnly: {
          type: "tag",
          values: ["wcag2a", "wcag2aa", "wcag21aa", "best-practice"],
        },
      }),
    );
    report.accessibility.push({
      name,
      violations: result.violations.map((v) => v.id),
    });
    assert.equal(result.violations.length, 0);
  }
  await page.goto(base);
  await page.getByRole("button", { name: /^Run history/ }).click();
  await page.locator(".history-row").first().click();
  await page.getByText("Run recovering", { exact: true }).waitFor();
  assert(
    (await page.locator(".run-header").innerText()).includes(prepared.run.id),
  );
  await page.getByText("Execution events", { exact: true }).click();
  await page.getByText(/recovery queued/).waitFor();
  await audit("recovering");
  await page.screenshot({
    path: path.join(output, "recovering.png"),
    fullPage: true,
  });
  check(
    "A real crash after receipt commit appears as recovering with retained evidence and events",
  );
  await page.getByRole("button", { name: "Builder", exact: true }).click();
  loseResponse = true;
  await page
    .getByRole("button", { name: "Queue durable run", exact: true })
    .click();
  await page.getByText(/local server is unavailable/i).waitFor();
  await page
    .getByRole("button", { name: "Queue durable run", exact: true })
    .click();
  await page.getByText("Run queued", { exact: true }).waitFor();
  assert.equal(
    await page
      .getByText("A blocked run does not have a saved result.", { exact: true })
      .count(),
    0,
  );
  const queuedId = await page.locator(".run-header code").innerText();
  await page.getByRole("button", { name: /^Run history/ }).click();
  assert.equal(await page.locator(".history-row").count(), 2);
  check(
    "A lost acceptance response replays the same durable run without a duplicate",
  );
  await page.locator(".history-row").first().click();
  await page.setViewportSize({ width: 390, height: 844 });
  await audit("queued-mobile");
  assert(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth + 1,
    ),
  );
  await page
    .getByRole("button", { name: "Refresh run status", exact: true })
    .focus();
  await page.keyboard.press("Enter");
  await page.getByText("Run queued", { exact: true }).waitFor();
  await page.screenshot({
    path: path.join(output, "queued-mobile.png"),
    fullPage: true,
  });
  check(
    "Queued history supports keyboard refresh and narrow layout without fake progress",
  );
  await stop();
  await start(false);
  await page.reload();
  await page.getByRole("button", { name: /^Run history/ }).click();
  await page.locator(".history-row").first().click();
  await page
    .getByText("Run completed", { exact: true })
    .waitFor({ timeout: 15000 });
  assert.equal(await page.locator(".run-header code").innerText(), queuedId);
  await page.locator(".history-row").nth(1).click();
  await page
    .locator(".run-header code")
    .filter({ hasText: prepared.run.id })
    .waitFor();
  await page.getByText("Run completed", { exact: true }).waitFor();
  assert.equal(
    await page.locator(".run-header code").innerText(),
    prepared.run.id,
  );
  await page.getByText("Execution events", { exact: true }).click();
  await page.getByText(/recovery queued/).waitFor();
  const recoveredText = await page.locator(".run-inspector").innerText();
  assert(/attempt\s+2\s+of\s+3/i.test(recoveredText), recoveredText);
  await page.setViewportSize({ width: 1440, height: 1100 });
  await page.waitForFunction(() =>
    [...document.querySelectorAll(".history-row .status-word")].every(
      (node) => node.textContent === "completed",
    ),
  );
  await audit("recovered");
  await page.screenshot({
    path: path.join(output, "recovered.png"),
    fullPage: true,
  });
  check(
    "Restart drains queued and recoverable work into the same run IDs with one saved result",
  );
  await page.getByRole("button", { name: "Builder", exact: true }).click();
  await page
    .getByRole("combobox", { name: "Demo scenario", exact: true })
    .click();
  await page
    .getByRole("option", { name: "Stale case · safely blocked", exact: true })
    .click();
  await page
    .getByRole("button", { name: "Queue durable run", exact: true })
    .click();
  await page.getByText("Run blocked", { exact: true }).waitFor();
  await page.getByText("Run blocked. See the reason below.", { exact: true }).waitFor();
  assert.equal(await page.locator(".execution-details").getByText(/Next step:/).count(), 0);
  await page.getByText(/26 hours old/).waitFor();
  await page
    .getByText("A blocked run does not have a saved result.", { exact: true })
    .waitFor();
  await audit("blocked");
  await page.locator(".run-inspector").screenshot({
    path: path.join(output, "blocked.png"),
  });
  check("Durable stale run shows the retained diagnosis without a saved result");
  assert.deepEqual(report.externalRequests, []);
  assert.deepEqual(report.pageErrors, []);
  report.passed = true;
} finally {
  if (browser) await browser.close();
  await stop();
  report.portClosed = true;
  fs.writeFileSync(
    path.join(output, "report.json"),
    JSON.stringify(report, null, 2),
  );
  fs.rmSync(temporary, { recursive: true, force: true });
}
