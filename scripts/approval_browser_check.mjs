/** Owned loopback server and real Chrome: approval, restart, permissions and lost acknowledgements. */
import assert from "node:assert/strict";
import fs from "node:fs";
import os from "node:os";
import path from "node:path";
import { spawn } from "node:child_process";
import { createHash } from "node:crypto";
import { createConnection } from "node:net";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
import { chromium } from "../studio-ui/node_modules/playwright/index.mjs";
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const port = process.env.STUDIO_BROWSER_PORT || "8797";
assert(/^\d{4,5}$/.test(port) && +port >= 1024 && +port <= 65535);
const base = `http://127.0.0.1:${port}`;
const output = path.resolve(
  root,
  process.env.STUDIO_BROWSER_OUTPUT_DIR ||
    `provenance/automated-acceptance/${new Date().toISOString().replace(/[:.]/g, "-")}-${process.pid}`,
);
const ui = path.resolve(
  root,
  process.env.STUDIO_BROWSER_UI_DIR || "provenance/chrome-acceptance/ui",
);
const executablePath = process.env.STUDIO_BROWSER_EXECUTABLE;
const checkRedesign = process.env.STUDIO_BROWSER_CHECK_REDESIGN === "1";
const checkApplePolish = process.env.STUDIO_BROWSER_CHECK_APPLE_POLISH === "1";
assert(
  ![8808, 8812].includes(+port),
  "User-owned demonstration ports are reserved",
);
assert(
  !checkApplePolish || checkRedesign,
  "Apple polish requires redesign coverage",
);
fs.mkdirSync(output, { recursive: true });
assert.equal(
  fs.readdirSync(output).length,
  0,
  "Choose an empty evidence directory",
);
const directory = fs.mkdtempSync(
  path.join(os.tmpdir(), "workflow-studio-approval-browser-"),
);
const database = path.join(directory, "studio.sqlite");
const executable = path.join(root, ".venv/bin/python");
const serverArgs = [
  "-m",
  "workflow_studio_server.server",
  "--port",
  port,
  "--database",
  database,
  "--ui-directory",
  ui,
  "--review-fixtures",
];
const report = {
  passed: false,
  checks: [],
  accessibility: [],
  viewports: [],
  externalRequests: [],
  pageErrors: [],
  portClosed: false,
  browser: { executablePath: executablePath ?? null, version: null },
  ui: { directory: ui, indexSha256: null },
  network: {
    httpRequests: 0,
    blockedRefreshes: 0,
    droppedDecisionResponses: 0,
  },
  server: {
    port,
    workingDirectory: root,
    command: [executable, ...serverArgs],
    starts: 0,
    closedPorts: 0,
  },
};
if (checkApplePolish) {
  report.applePolishChecks = [];
  report.applePolishViewports = [];
  report.applePolishAuditCount = 0;
}
let server, browserLaunch, page;
let phase = "configuration";
let codes = {};
const accessCodes = new Set();
const abort = new AbortController();
const interrupt = (signal) => {
  if (abort.signal.aborted) return;
  report.interrupted = signal;
  abort.abort(new Error(`Interrupted by ${signal}`));
};
process.on("SIGINT", interrupt);
process.on("SIGTERM", interrupt);
const interrupted = new Promise((_, reject) => {
  abort.signal.addEventListener("abort", () => reject(abort.signal.reason), {
    once: true,
  });
});

const check = (name) => {
  report.checks.push(name);
  console.log(`PASS ${name}`);
};

function safeMessage(error) {
  let message = error instanceof Error ? error.message : String(error);
  for (const code of accessCodes)
    message = message.replaceAll(code, "[fixture code]");
  // Launch command lines can consume the whole diagnostic budget. Preserve the
  // end as well, where Chromium reports its exit signal and failure reason.
  return message.length <= 4000
    ? message
    : message.slice(0, 1800) +
        "\n… diagnostic truncated …\n" +
        message.slice(-2200);
}

function deadline(promise, ms, message) {
  return Promise.race([
    promise,
    delay(ms, undefined, { ref: false }).then(() => {
      throw new Error(message);
    }),
  ]);
}

function requireClosedPort() {
  return new Promise((resolve, reject) => {
    const socket = createConnection({ host: "127.0.0.1", port: Number(port) });
    socket.setTimeout(2000, () =>
      socket.destroy(new Error("Loopback port probe timed out")),
    );
    socket.once("connect", () => {
      socket.destroy();
      reject(new Error(`Another process is listening on ${base}`));
    });
    socket.once("error", (error) => {
      if (error.code === "ECONNREFUSED") resolve();
      else reject(error);
    });
  });
}

async function start() {
  abort.signal.throwIfAborted();
  report.portClosed = false;
  await requireClosedPort();
  abort.signal.throwIfAborted();
  codes = {};
  const child = spawn(executable, serverArgs, {
    cwd: root,
    stdio: ["ignore", "pipe", "pipe"],
  });
  const owned = { child, exited: false };
  server = owned;
  report.server.starts++;
  let spawnError = false;
  child.on("error", () => {
    spawnError = true;
  });
  owned.done = new Promise((resolve) => {
    child.once("close", () => {
      owned.exited = true;
      resolve(false);
    });
  });
  let stderr = "";
  child.stderr.setEncoding("utf8").on("data", (chunk) => {
    stderr = (stderr + chunk).slice(-4096);
  });
  const ready = new Promise((resolve) => {
    let remainder = "";
    child.stdout.setEncoding("utf8").on("data", (chunk) => {
      const lines = (remainder + chunk).split(/\r?\n/);
      remainder = lines.pop();
      for (const line of lines) {
        const match =
          /^Synthetic (author|reviewer|observer) access code \(this process only\): ([A-Za-z0-9_-]{32})$/.exec(
            line,
          );
        if (match) {
          codes[match[1]] = match[2];
          accessCodes.add(match[2]);
        }
      }
      if (Object.keys(codes).length === 3) resolve(true);
    });
  });
  const started = await deadline(
    Promise.race([ready, owned.done]),
    15000,
    "Server startup timed out",
  );
  if (started) return;
  report.startupFailure = spawnError
    ? "spawn_failed"
    : /address already in use/i.test(stderr)
      ? "port_in_use"
      : /(?:server_bind|socket\.bind)[\s\S]*permissionerror/i.test(stderr)
        ? "local_bind_denied"
        : "unavailable";
  throw new Error(`Server exited before ready (${report.startupFailure})`);
}

async function stopOwned(owned) {
  let forced = false;
  if (!owned.exited) {
    owned.child.kill("SIGINT");
    try {
      await deadline(owned.done, 15000, "Normal server shutdown timed out");
    } catch {
      forced = true;
      owned.child.kill("SIGKILL");
      await deadline(owned.done, 5000, "Forced server shutdown timed out");
    }
  }
  server = undefined;
  await requireClosedPort();
  report.portClosed = true;
  report.server.closedPorts++;
  assert(!forced, "Owned server required forced shutdown");
}

function stop() {
  if (!server) return;
  server.stopping ??= stopOwned(server);
  return server.stopping;
}
async function audit(name) {
  if (!(await page.evaluate(() => Boolean(window.axe)))) {
    await page.addScriptTag({ url: `${base}/__test_axe.js` });
  }
  const result = await page.evaluate(() =>
    window.axe.run(document, {
      runOnly: {
        type: "tag",
        values: ["wcag2a", "wcag2aa", "wcag21aa", "best-practice"],
      },
    }),
  );
  const violations = result.violations.map((v) => ({
    id: v.id,
    nodes: v.nodes.map((n) => ({
      target: n.target,
      summary: n.failureSummary,
    })),
  }));
  report.accessibility.push({
    name,
    axeVersion: result.testEngine.version,
    passedRules: result.passes.length,
    incompleteRules: result.incomplete.length,
    violations,
  });
  assert(
    result.passes.length > 0,
    `${name} must evaluate applicable axe rules`,
  );
  assert.deepEqual(violations, [], name);
}

const button = (name) => page.getByRole("button", { name, exact: true });
const reasonField = () => page.getByLabel("Decision reason", { exact: true });
const approveReason =
  "Checked the synthetic source receipts and exact proposal.";
const rejectReason = "Needs a revised synthetic proposal.";
const mobile = { width: 390, height: 844 };

async function exerciseApplePolish(stage) {
  if (!checkApplePolish) return;
  const { runApplePolishChecks } =
    await import("./apple_polish_browser_check.mjs");
  await runApplePolishChecks({
    stage,
    page,
    output,
    audit: async (name) => {
      await audit(name);
      report.applePolishAuditCount++;
    },
    focused,
    phase: (name) => {
      phase = name;
    },
    checks: report.applePolishChecks,
    viewports: report.applePolishViewports,
  });
}

async function disabledButtons(...names) {
  for (const name of names) assert(await button(name).isDisabled(), name);
}

async function getJson(resource) {
  const response = await page.request.get(`${base}/api/${resource}`, {
    maxRedirects: 0,
  });
  assert.equal(response.status(), 200, `GET ${resource}`);
  return response.json();
}

function sha256(bytes) {
  return createHash("sha256").update(bytes).digest("hex");
}

async function verifyBuild(response) {
  assert(response?.ok(), "Studio document loaded");
  assert.equal(sha256(await response.body()), report.ui.indexSha256);
}

async function displayedFields(container) {
  return page
    .locator(`${container} .result-field`)
    .evaluateAll((fields) =>
      Object.fromEntries(
        fields.map((field) => [
          field.firstElementChild.firstElementChild.textContent,
          field.lastElementChild.textContent,
        ]),
      ),
    );
}

async function measureMobile(name) {
  const size = await page.evaluate(() => ({
    width: innerWidth,
    height: innerHeight,
    documentScrollWidth: document.documentElement.scrollWidth,
    bodyScrollWidth: document.body.scrollWidth,
  }));
  const overflowPixels = Math.max(
    0,
    size.documentScrollWidth - size.width,
    size.bodyScrollWidth - size.width,
  );
  report.viewports.push({ name, ...size, overflowPixels });
  assert.deepEqual({ width: size.width, height: size.height }, mobile);
  assert(
    overflowPixels <= 1,
    `${name} exceeded the one-pixel rounding tolerance`,
  );
}

async function runStatus(label) {
  await page.locator(".run-header").getByText(label, { exact: true }).waitFor();
}

async function openRun(label, id) {
  await button("Open run history").click();
  await page.locator(".history-page").waitFor();
  await runStatus(label);
  assert.equal(await page.locator(".run-header code").innerText(), id);
}

async function focused(locator) {
  // Radix roving focus schedules Arrow-key focus with setTimeout. Check the
  // eventual browser state instead of racing that scheduled focus transition.
  const element = await locator.elementHandle();
  assert(element, "The expected keyboard focus target must exist");
  try {
    await page.waitForFunction(
      (target) => target === document.activeElement,
      element,
      { timeout: 5000 },
    );
  } finally {
    await element.dispose();
  }
}

async function identity(subject) {
  await button("Switch fixture identity").click();
  const field = page.getByLabel("Fixture access code", { exact: true });
  assert.equal(await field.getAttribute("type"), "password");
  await field.fill(codes[subject]);
  await button("Use fixture identity").click();
  await page.getByRole("dialog").waitFor({ state: "hidden" });
  await page
    .locator(".identity-label")
    .getByText(subject, { exact: true })
    .waitFor();
}
async function queue(caseId, status = "Awaiting review") {
  await button("API & SDK").click();
  await page
    .getByRole("combobox", { name: "Saved workflows", exact: true })
    .click();
  await page
    .getByRole("option", {
      name: "Service brief with human review",
      exact: true,
    })
    .click();
  await button("Builder").click();
  await page
    .getByRole("textbox", { name: "Run inputs", exact: true })
    .fill(JSON.stringify({ case_id: caseId }));
  const [result] = await Promise.all([
    page.waitForResponse(
      (r) =>
        r.url() === `${base}/api/submissions` &&
        r.request().method() === "POST",
    ),
    button("Queue durable run").click(),
  ]);
  assert.equal(result.status(), 202);
  const accepted = await result.json();
  await runStatus(status);
  assert.equal(await page.locator(".run-header code").innerText(), accepted.id);
  return getJson(`runs/${accepted.id}`);
}
async function selectReview(id) {
  await button("Review inbox").click();
  await page.locator(".review-list button").filter({ hasText: id }).click();
}
async function exercise() {
  report.ui.indexSha256 = sha256(fs.readFileSync(path.join(ui, "index.html")));
  if (executablePath) fs.accessSync(executablePath, fs.constants.X_OK);

  phase = "start isolated server";
  await start();
  abort.signal.throwIfAborted();
  phase = "launch Chrome";
  browserLaunch = chromium.launch({
    headless: true,
    timeout: 15000,
    handleSIGINT: false,
    handleSIGTERM: false,
    args: [
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1, EXCLUDE localhost",
      "--proxy-server=http://127.0.0.1:1",
      "--proxy-bypass-list=127.0.0.1",
      "--disable-quic",
    ],
    ...(executablePath ? { executablePath } : {}),
  });
  const browser = await browserLaunch;
  abort.signal.throwIfAborted();
  report.browser.version = browser.version();
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1100 },
    reducedMotion: "reduce",
    serviceWorkers: "block",
  });
  context.on("weberror", (error) =>
    report.pageErrors.push(safeMessage(error.error())),
  );
  context.on("request", (request) => {
    const url = new URL(request.url());
    if (!["http:", "https:"].includes(url.protocol)) return;
    report.network.httpRequests++;
    if (url.origin !== base) report.externalRequests.push(url.origin);
  });
  await context.routeWebSocket("**/*", (socket) => {
    const url = new URL(socket.url());
    if (url.origin === base.replace("http:", "ws:")) {
      socket.connectToServer();
      return;
    }
    report.externalRequests.push(url.origin);
    socket.close({ code: 1008, reason: "Outside the test origin" });
  });

  let failRefresh = false;
  let approvalPath;
  let droppedDecision;
  let dropFailure;
  const approvalRequests = [];
  await context.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== base) return route.abort();
    if (url.pathname === "/__test_axe.js") {
      return route.fulfill({
        contentType: "text/javascript",
        body: fs.readFileSync(
          path.join(root, "studio-ui/node_modules/axe-core/axe.min.js"),
          "utf8",
        ),
      });
    }
    if (url.pathname === "/api/reviews" && failRefresh) {
      report.network.blockedRefreshes++;
      return route.abort();
    }
    if (url.pathname === approvalPath && request.method() === "POST") {
      approvalRequests.push(request.postDataJSON());
      if (approvalRequests.length === 1) {
        try {
          const upstream = await route.fetch({
            maxRedirects: 0,
            maxRetries: 0,
            timeout: 10000,
          });
          if (upstream.status() !== 200)
            return route.fulfill({ response: upstream });
          droppedDecision = await upstream.json();
          if (!droppedDecision.decision?.id)
            return route.fulfill({ response: upstream });
          report.network.droppedDecisionResponses++;
        } catch (error) {
          dropFailure = safeMessage(error);
        }
        return route.abort();
      }
    }
    return route.continue();
  });

  phase = "load and scan empty inbox";
  page = await context.newPage();
  page.setDefaultTimeout(15000);
  await verifyBuild(await page.goto(base));
  await exerciseApplePolish("workspace");
  if (checkRedesign) {
    const { exerciseRedesignedBuilder } =
      await import("./redesign_browser_check.mjs");
    report.redesignChecks = [];
    report.providerChecks = await exerciseRedesignedBuilder({
      page,
      base,
      output,
      audit,
      getJson,
      measureMobile,
      mobile,
      focused,
      phase: (name) => {
        phase = name;
      },
      checks: report.redesignChecks,
    });
    phase = "load and scan empty inbox";
  }
  const redesignAudits =
    report.accessibility.length - (report.applePolishAuditCount ?? 0);
  await button("Review inbox").click();
  await page.getByText("No review packets yet", { exact: true }).waitFor();
  await audit("empty inbox");
  check("Empty inbox explains how to create a review");

  phase = "author reads proposal and source evidence";
  const paused = await queue("CASE-1042");
  assert.equal(paused.status, "awaiting_review");
  assert.equal(paused.result, null);
  const reviewId = paused.approval.review_id;
  const before = await getJson(`reviews/${reviewId}`);
  assert.equal(before.status, "pending");
  assert.equal(before.packet.id, reviewId);
  assert.equal(before.packet.run_id, paused.id);
  assert.deepEqual(
    Object.keys(before.packet.receipt_digests).sort(),
    Object.values(paused.receipts).sort(),
  );
  const readSources = () =>
    Promise.all(
      Object.values(paused.receipts).map((id) =>
        getJson(`runs/${paused.id}/evidence/${id}`),
      ),
    );
  const sourceReceipts = await readSources();
  await selectReview(reviewId);
  assert.deepEqual(
    await displayedFields(".review-packet"),
    before.packet.fields,
  );
  await disabledButtons("Approve packet", "Reject packet");
  await page.getByText("Source receipts (3)", { exact: true }).click();
  await button(paused.receipts.case).click();
  await page
    .getByRole("heading", { name: "case.lookup.v1", exact: true })
    .waitFor();
  await audit("author reads proposal and evidence");
  await exerciseApplePolish("review");
  check(
    "Author can trace exact proposal and evidence while both decision controls are disabled",
  );

  phase = "same-database restart";
  await stop();
  await start();
  await verifyBuild(await page.reload());
  await identity("reviewer");
  await selectReview(reviewId);
  assert.deepEqual(await getJson(`reviews/${reviewId}`), before);
  assert.deepEqual(await readSources(), sourceReceipts);
  assert.deepEqual(
    await displayedFields(".review-packet"),
    before.packet.fields,
  );
  await page.getByText(before.packet_digest, { exact: true }).waitFor();
  if (checkRedesign) {
    await page.getByText("Packet details", { exact: true }).click();
    const details = page.locator(".review-packet-details");
    await details
      .getByText(before.packet.release_id, { exact: true })
      .waitFor();
    await details
      .getByText(before.packet.release_digest, { exact: true })
      .waitFor();
  }
  await openRun("Awaiting review", paused.id);
  const resumed = await getJson(`runs/${paused.id}`);
  assert.equal(resumed.id, paused.id);
  assert.equal(resumed.status, "awaiting_review");
  assert.equal(resumed.result, null);
  assert.deepEqual(resumed.approval, paused.approval);
  assert.deepEqual(resumed.receipts, paused.receipts);
  report.restart = {
    runId: paused.id,
    reviewId,
    packetDigest: before.packet_digest,
    sourceReceiptIds: Object.values(paused.receipts),
  };
  check(
    "Same-database restart retains the waiting run, immutable packet, exact proposal and source receipts",
  );

  phase = "reviewer reason validation and refresh recovery";
  await selectReview(reviewId);
  await button("Approve packet").click();
  await page
    .getByText("Enter a reason before recording a decision.", { exact: true })
    .waitFor();
  await focused(reasonField());
  await reasonField().fill(approveReason);
  failRefresh = true;
  await button("Refresh reviews").click();
  await page.getByText(/Reviews could not be refreshed/).waitFor();
  await disabledButtons("Approve packet", "Reject packet");
  assert.equal(await reasonField().inputValue(), approveReason);
  assert.equal(report.network.blockedRefreshes, 1);
  failRefresh = false;
  await button("Refresh reviews").click();
  await page.waitForFunction(
    () => document.querySelector(".review-actions button")?.disabled === false,
  );
  assert.equal(await reasonField().inputValue(), approveReason);
  if (checkRedesign) {
    await button("Run history").click();
    await reasonField().waitFor({ state: "hidden" });
    const [refresh] = await Promise.all([
      page.waitForResponse(
        (response) =>
          response.url() === `${base}/api/reviews` &&
          response.request().method() === "GET",
      ),
      selectReview(reviewId),
    ]);
    assert.equal(refresh.status(), 200);
    await page.waitForFunction(
      () =>
        document.querySelector(".review-actions button")?.disabled === false,
    );
    assert.equal(await reasonField().inputValue(), approveReason);
    report.redesignChecks.push("review_reason_retention");
  }
  await audit("reviewer pending decision");
  await page.screenshot({
    path: path.join(output, "reviewer-packet.png"),
    fullPage: true,
  });
  check(
    "Reviewer reason validation focuses the field and failed refresh preserves the reason",
  );

  phase = "committed approval response loss and same-key replay";
  approvalPath = `/api/reviews/${reviewId}/decisions`;
  await button("Approve packet").click();
  await page.getByText(/local server is unavailable/i).waitFor();
  assert(
    droppedDecision?.decision?.id,
    dropFailure || "An accepted approval response must be dropped",
  );
  assert.equal(report.network.droppedDecisionResponses, 1);
  assert.equal(approvalRequests.length, 1);
  assert.equal(droppedDecision.status, "approved");
  assert.equal(droppedDecision.decision.reason, approveReason);
  assert.deepEqual(droppedDecision.packet, before.packet);
  assert.deepEqual(await getJson(`reviews/${reviewId}`), droppedDecision);
  assert.equal(await reasonField().inputValue(), approveReason);

  const [replay] = await Promise.all([
    page.waitForResponse(
      (response) =>
        response.url() === base + approvalPath &&
        response.request().method() === "POST",
    ),
    button("Approve packet").click(),
  ]);
  assert.equal(replay.status(), 200);
  assert.deepEqual(await replay.json(), droppedDecision);
  assert.equal(approvalRequests.length, 2);
  assert(approvalRequests[0].idempotency_key);
  assert.deepEqual(approvalRequests[0], approvalRequests[1]);
  await page
    .getByRole("heading", { name: "Approval recorded", exact: true })
    .waitFor();
  const decisionId = droppedDecision.decision.id;
  await page.getByText(decisionId, { exact: true }).waitFor();
  report.lostAcknowledgement = {
    committedBeforeRetry: true,
    sameRequestAndKey: true,
    decisionId,
    decisionRequests: approvalRequests.length,
    replayStatus: replay.status(),
  };

  await openRun("Run completed", paused.id);
  const completed = await getJson(`runs/${paused.id}`);
  assert.equal(completed.id, paused.id);
  assert.equal(completed.status, "completed");
  assert.equal(completed.result.review, "approved");
  assert.deepEqual(completed.result.fields, before.packet.fields);
  assert.deepEqual(
    await displayedFields(".saved-result"),
    before.packet.fields,
  );
  for (const [key, value] of Object.entries(paused.receipts))
    assert.equal(completed.receipts[key], value);
  assert.equal(Object.keys(completed.receipts).length, 5);
  assert.equal(completed.result.receipt_id, completed.receipts.publish);
  assert.equal(
    completed.execution.events.filter(
      (event) => event.code === "review_decided",
    ).length,
    1,
  );
  assert.equal(
    completed.steps.filter(
      (step) => step.node_id === "publish" && step.status === "completed",
    ).length,
    1,
  );
  const reviewReceipt = await getJson(
    `runs/${paused.id}/evidence/${completed.receipts.review}`,
  );
  assert.equal(reviewReceipt.integrity, "verified");
  assert.deepEqual(reviewReceipt.payload, {
    review_id: reviewId,
    packet_digest: before.packet_digest,
    decision_id: decisionId,
    outcome: "approved",
  });
  const savedReceipt = await getJson(
    `runs/${paused.id}/evidence/${completed.receipts.publish}`,
  );
  assert.equal(savedReceipt.operation_id, "publish");
  assert.equal(savedReceipt.integrity, "verified");
  assert.deepEqual(savedReceipt.payload, before.packet.fields);
  assert.equal(
    await page.locator(".result-footnote").innerText(),
    "Saved after independent review. No message or source change was sent.",
  );
  report.approval = {
    runId: completed.id,
    reviewReceiptId: reviewReceipt.id,
    resultReceiptId: savedReceipt.id,
  };
  await audit("approved history");
  await exerciseApplePolish("history");
  check(
    "Dropped acknowledgement follows a real commit; same-key replay yields one decision and exact saved result",
  );

  phase = "stale source stops before review";
  await identity("author");
  const existingReviews = (await getJson("reviews"))
    .map(({ packet }) => packet.id)
    .sort();
  const stale = await queue("CASE-STALE", "Run blocked");
  assert.equal(stale.status, "blocked");
  assert.equal(stale.reason.code, "stale_source");
  assert.equal(stale.result, null);
  assert.equal(stale.approval ?? null, null);
  assert(!stale.receipts.publish);
  const staleReviews = await getJson("reviews");
  assert.deepEqual(
    staleReviews.map(({ packet }) => packet.id).sort(),
    existingReviews,
  );
  assert(!staleReviews.some(({ packet }) => packet.run_id === stale.id));
  await page.getByText(/26 hours old; this workflow allows 24 hours/).waitFor();
  await page
    .getByText("A blocked run does not have a saved result.", { exact: true })
    .waitFor();
  await audit("stale source block");
  report.stale = { runId: stale.id, reason: stale.reason.code };
  check("Stale evidence blocks before review or result creation");

  phase = "observer reads evidence while mutation controls are disabled";
  const rejectedRun = await queue("CASE-1043");
  const rejectedReview = rejectedRun.approval.review_id;
  await identity("observer");
  await selectReview(rejectedReview);
  await disabledButtons("Approve packet", "Reject packet");
  await page.getByText("Source receipts (3)", { exact: true }).click();
  await button(rejectedRun.receipts.case).click();
  await page
    .getByRole("heading", { name: "case.lookup.v1", exact: true })
    .waitFor();
  await openRun("Awaiting review", rejectedRun.id);
  await button("Builder").click();
  await page.getByText(/Authoring is read-only/).waitFor();
  await disabledButtons(
    "Duplicate workflow",
    "Save draft",
    "Publish version",
    "Publish & run",
    "Queue durable run",
  );
  if (checkRedesign) {
    const inspector = page.getByRole("complementary", {
      name: "Step configuration",
    });
    assert(
      await inspector
        .getByRole("textbox", { name: "Step name", exact: true })
        .isDisabled(),
    );
    await inspector.getByRole("tab", { name: "Contract", exact: true }).click();
    await inspector
      .getByRole("tabpanel", { name: "Contract", exact: true })
      .waitFor();
  }
  check(
    "Observer can read packet, receipt and history with decision, authoring and submission controls disabled",
  );

  phase = "390-pixel mobile and keyboard rejection";
  await identity("reviewer");
  await selectReview(rejectedReview);
  await reasonField().fill(rejectReason);
  await page.setViewportSize(mobile);
  await measureMobile("mobile reviewer");
  await audit("mobile reviewer");
  await page.screenshot({
    path: path.join(output, "reviewer-mobile.png"),
    fullPage: true,
  });
  await reasonField().focus();
  await page.keyboard.press("Tab");
  await focused(button("Approve packet"));
  await page.keyboard.press("Tab");
  await focused(button("Reject packet"));
  await page.keyboard.press("Enter");
  await page
    .getByRole("heading", { name: "Rejection recorded", exact: true })
    .waitFor();
  const rejection = await getJson(`reviews/${rejectedReview}`);
  assert.equal(rejection.status, "rejected");
  assert.equal(rejection.decision.reason, rejectReason);
  await page.getByText(rejection.decision.id, { exact: true }).waitFor();
  await openRun("Review rejected", rejectedRun.id);
  const rejected = await getJson(`runs/${rejectedRun.id}`);
  assert.equal(rejected.status, "rejected");
  assert.equal(rejected.result, null);
  assert(!rejected.receipts.publish);
  await page
    .getByText("The reviewer rejected this proposal. No result was saved.", {
      exact: true,
    })
    .waitFor();
  const rejectionReceipt = await getJson(
    `runs/${rejected.id}/evidence/${rejected.receipts.review}`,
  );
  assert.equal(rejectionReceipt.integrity, "verified");
  assert.deepEqual(rejectionReceipt.payload, {
    review_id: rejectedReview,
    packet_digest: rejection.packet_digest,
    decision_id: rejection.decision.id,
    outcome: "rejected",
  });
  report.rejection = {
    runId: rejected.id,
    reviewId: rejectedReview,
    decisionId: rejection.decision.id,
    reviewReceiptId: rejectionReceipt.id,
  };
  await measureMobile("rejected history");
  await audit("rejected history");
  await page.screenshot({
    path: path.join(output, "rejected-mobile.png"),
    fullPage: true,
  });
  check(
    "Tab and Enter reject the run without saving a result; both 390-pixel views satisfy the overflow limit",
  );

  phase = "browser monitoring";
  assert.equal(
    report.accessibility.length -
      redesignAudits -
      (report.applePolishAuditCount ?? 0),
    7,
  );
  if (checkRedesign) assert.equal(redesignAudits, 5);
  if (checkApplePolish) {
    assert.equal(report.applePolishAuditCount, 6);
    assert.equal(report.applePolishChecks.length, 7);
  }
  assert(
    report.network.httpRequests > 0,
    "Page network monitoring must observe requests",
  );
  assert.deepEqual(report.externalRequests, []);
  assert.deepEqual(report.pageErrors, []);
  check("No external page requests or uncaught page errors");
}

function recordFailure(location, error) {
  const failure = { phase: location, message: safeMessage(error) };
  (report.failures ??= []).push(failure);
  console.error(`${failure.phase}: ${failure.message}`);
}

async function closeBrowser() {
  const browser = await browserLaunch?.catch(() => {});
  if (browser)
    await deadline(browser.close(), 35000, "Chrome shutdown timed out");
}

let checksPassed = false;
try {
  await Promise.race([exercise(), interrupted]);
  checksPassed = true;
} catch (error) {
  recordFailure(phase, error);
  if (page && !report.interrupted) {
    await page
      .screenshot({
        path: path.join(output, "failure.png"),
        fullPage: true,
        timeout: 3000,
        mask: [page.getByLabel("Fixture access code", { exact: true })],
      })
      .catch(() => {});
  }
} finally {
  const cleanup = await Promise.allSettled([closeBrowser(), stop()]);
  for (const [index, outcome] of cleanup.entries()) {
    if (outcome.status === "rejected") {
      recordFailure(
        ["close owned Chrome", "stop owned server"][index],
        outcome.reason,
      );
    }
  }
  if (!server || server.exited) {
    try {
      fs.rmSync(directory, { recursive: true, force: true });
    } catch (error) {
      recordFailure("remove disposable workspace", error);
    }
  }
  report.passed =
    checksPassed &&
    !report.interrupted &&
    !report.failures &&
    report.portClosed &&
    report.server.starts === 2 &&
    report.server.closedPorts === 2;
  fs.writeFileSync(
    path.join(output, "report.json"),
    JSON.stringify(report, null, 2),
  );
  process.off("SIGINT", interrupt);
  process.off("SIGTERM", interrupt);
  process.exitCode =
    report.interrupted === "SIGINT"
      ? 130
      : report.interrupted === "SIGTERM"
        ? 143
        : Number(!report.passed);
}
