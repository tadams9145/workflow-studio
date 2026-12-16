// The pricing review version 2 journey in the real Studio interface, against a real local
// server (lane 9B). Started by scripts/pricing_v2_journey.py, which owns the server.
//
// An analyst creates a version 2 workflow and runs and confirms its cases, a release owner
// activates it, a requester sends a source request ID, and a reviewer opens the packet,
// downloads the pinned attachment and approves. Synthetic data only; no other origin.
import assert from "node:assert/strict";
import {
  existsSync,
  mkdirSync,
  readFileSync,
  renameSync,
  writeFileSync,
} from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright";

const {
  origin,
  codes,
  requestId,
  returnId,
  raiserId,
  evidence,
  compareSdk,
  freshnessControl,
} = JSON.parse(readFileSync(0, "utf8"));
const workflowId = "pricing-v2-desk";
const typeLabel = "Pricing change review (version 2)";
const confirmWords = "I have read the summary and it does what I meant";
const returnReason = "Reconcile the open price change before resubmitting.";
mkdirSync(evidence, { recursive: true });

const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const region = (scope, name) =>
  scope.getByRole("region", { name, exact: true });
const steps = [];
const problems = [];
const expectedDecisionConflicts = new WeakMap();

const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
  args: [
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    "--proxy-server=http://127.0.0.1:1",
    "--proxy-bypass-list=127.0.0.1",
    "--disable-quic",
  ],
});

async function person(role) {
  // Each person in an isolated context: their own cookies and session.
  const context = await browser.newContext({ acceptDownloads: true });
  await context.route("**/*", (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort(),
  );
  const page = await context.newPage();
  page.on("pageerror", (error) => problems.push(`${role}: ${error.message}`));
  page.on("console", (message) => {
    if (
      message.location().url === expectedDecisionConflicts.get(page) &&
      /409 \(Conflict\)/.test(message.text())
    )
      return;
    if (message.type() === "error")
      problems.push(`${role} console: ${message.text()}`);
  });
  await page.goto(origin);
  await page
    .getByRole("heading", { name: "Sign in to Workflow Studio" })
    .waitFor();
  await button(page, "Switch fixture identity").click();
  const dialog = page.getByRole("dialog", {
    name: "Switch synthetic identity",
  });
  await dialog.getByLabel("Fixture access code").fill(codes[role]);
  await button(dialog, "Use fixture identity").click();
  await dialog.waitFor({ state: "hidden" });
  assert.equal(await page.locator(".identity-label").innerText(), role);
  return page;
}

async function step(name, fn) {
  const started = Date.now();
  await fn();
  steps.push({ name, seconds: (Date.now() - started) / 1000 });
  console.log(`ok ${steps.length} ${name}`);
}

async function call(page, method, path, data) {
  const { csrf } = await (
    await page.request.get(`${origin}/api/session`)
  ).json();
  return page.request.fetch(`${origin}/api${path}`, {
    method,
    data,
    headers: { "x-studio-csrf": csrf },
    maxRedirects: 0,
  });
}

async function read(page, path) {
  const response = await call(page, "GET", path);
  assert.equal(response.status(), 200);
  return response.json();
}

async function waitForRetry(runId, due, deadline) {
  const marker = `${freshnessControl}.retry`;
  while (performance.now() < deadline) {
    if (existsSync(marker)) {
      const retry = JSON.parse(readFileSync(marker, "utf8"));
      // The installed SDK rehearses a different run on this same server.
      if (retry.run_id === runId) {
        assert.equal(Date.parse(retry.not_before), due);
        return;
      }
    }
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
  throw new Error("The stale pricing reread did not schedule its retry.");
}

async function refreshedPacket(
  page,
  path,
  deadline = performance.now() + 20_000,
) {
  do {
    const packet = await read(page, `${path}/packet`);
    if (packet.freshness.state === "current") return packet;
    assert.equal(packet.freshness.state, "reading_again");
    await new Promise((resolve) => setTimeout(resolve, 200));
  } while (performance.now() < deadline);
  throw new Error("Pricing evidence did not refresh after the retry.");
}

async function sentRun(requester, id) {
  const rows = await read(requester, "/pricing-review/v2/requests");
  const row = rows.find((item) => item.request_id === id);
  assert.ok(row?.run_id, `Expected an admitted run for ${id}`);
  return `/pricing-review/v2/runs/${row.run_id}`;
}

async function releaseFor(requester) {
  const workflows = await read(requester, "/pricing-review/v2/workflows");
  return workflows.find((item) => item.workflow_id === workflowId).release_id;
}

function writeClock(value) {
  const temporary = `${freshnessControl}.next`;
  writeFileSync(temporary, JSON.stringify(value));
  renameSync(temporary, freshnessControl);
}

const views = (page) =>
  page.getByRole("navigation", { name: "Workspace views" });
const shot = (page, name) =>
  page.screenshot({ path: join(evidence, `${name}.png`), fullPage: true });

try {
  const analyst = await person("analyst");
  await step(
    "the analyst creates a version 2 workflow in the New workflow dialog",
    async () => {
      await button(views(analyst), "Builder").click();
      await button(analyst, "New workflow").click();
      const dialog = analyst.getByRole("dialog", { name: "New workflow" });
      await dialog.getByRole("radio", { name: typeLabel, exact: true }).check();
      for (const optional of [
        "Extract from documents (AI-proposed)",
        "Summarise the findings (draft)",
      ])
        await dialog
          .getByRole("checkbox", { name: optional, exact: true })
          .check();
      await dialog
        .getByRole("textbox", { name: "Workflow name" })
        .fill("Pricing desk");
      await dialog
        .getByRole("textbox", { name: "Workflow ID" })
        .fill(workflowId);
      await button(dialog, "Create draft").click();
      await dialog.waitFor({ state: "hidden" });
      await analyst.waitForURL(
        (url) => url.hash === `#/workflows/${workflowId}`,
      );
      await analyst
        .getByRole("heading", { name: `${typeLabel} blocks`, exact: true })
        .waitFor();
      await shot(analyst, "1-created");
    },
  );

  await step(
    "the builder shows the server's refusal of a draft bound to saved data",
    async () => {
      const path = `/workflows/${workflowId}`;
      const before = await call(analyst, "GET", path);
      assert.equal(before.status(), 200);
      const { spec, revision, authoring_surface } = await before.json();
      assert.equal(authoring_surface, "canvas");
      if (compareSdk) {
        const sdk = await call(
          analyst,
          "GET",
          "/workflows/pricing-v2-quickstart",
        );
        assert.equal(sdk.status(), 200);
        const sdkDraft = await sdk.json();
        assert.equal(sdkDraft.authoring_surface, "python");
        const sdkSpec = sdkDraft.spec;
        assert.notEqual(spec.id, sdkSpec.id);
        const inspect = await analyst.context().newPage();
        try {
          await inspect.goto(`${origin}/#/workflows/${sdkSpec.id}`);
          await inspect
            .getByText("This workflow was created in Python.", { exact: false })
            .waitFor();
          const name = inspect.getByRole("textbox", {
            name: "Workflow name",
            exact: true,
          });
          await name.waitFor();
          assert.equal(await name.inputValue(), sdkSpec.name);
          assert.ok(await name.isDisabled());
          assert.equal(await button(inspect, "Save draft").count(), 0);
          await shot(inspect, "1-python-read-only");
        } finally {
          await inspect.close();
        }
        const graph = ({
          nodes,
          edges,
          inputs,
          certified_type,
          logic_definitions,
        }) => ({ nodes, edges, inputs, certified_type, logic_definitions });
        assert.deepEqual(graph(spec), graph(sdkSpec));
      }
      const saveLabel = "Save the reviewed request";
      const publish = analyst.getByRole("listitem", {
        name: saveLabel,
        exact: true,
      });
      const fields = publish.getByRole("group", {
        name: `Fields ${saveLabel} reads from other blocks`,
      });
      const saveOnScreen = async () => {
        const [response] = await Promise.all([
          analyst.waitForResponse(
            (answer) =>
              answer.url().endsWith(`/api/logic${path}`) &&
              answer.request().method() === "PUT",
          ),
          button(analyst, "Save draft").click(),
        ]);
        assert.equal(response.status(), 200, await response.text());
        return response.json();
      };
      await fields.locator("summary").click();
      await fields
        .getByLabel(`${saveLabel} reads`, { exact: true })
        .selectOption("summarise|summary");
      await button(fields, "Read field").click();
      const changedDraft = await saveOnScreen();
      assert.ok(changedDraft.revision > revision);
      const changed = changedDraft.spec;
      const save = changed.nodes.find((node) => node.id === "save");
      assert.deepEqual(save.bindings.summary, {
        source: "summarise",
        field: "summary",
        path: [],
      });
      const validation = await call(
        analyst,
        "POST",
        "/logic/validate",
        changed,
      );
      assert.equal(validation.status(), 200);
      const result = await validation.json();
      assert.equal(result.valid, false);
      const refusal = result.issues.find(
        (issue) =>
          issue.node_id === save.id && issue.code === "draft_authority",
      );
      assert.ok(refusal, JSON.stringify(result.issues));
      await publish.getByText(refusal.message, { exact: true }).waitFor();
      await shot(analyst, "2-draft-refused");
      if (
        !(await fields
          .locator("summary")
          .evaluate((element) => element.parentElement.open))
      ) {
        await fields.locator("summary").click();
      }
      await button(fields, "Stop reading summary").click();
      const fixed = await saveOnScreen();
      assert.ok(fixed.revision > changedDraft.revision);
      assert.deepEqual(
        fixed.spec.nodes.find((node) => node.id === "save").bindings,
        spec.nodes.find((node) => node.id === "save").bindings,
      );
      await analyst
        .getByText("The server found no problems with this draft.")
        .waitFor();
    },
  );

  await step(
    "the analyst authors three cases, observes a mismatch, confirms and submits",
    async () => {
      const panel = region(analyst, "Example cases");
      const names = [
        "routine-approval",
        "senior-approval",
        "return-open-change",
      ];
      const group = (index) =>
        panel.getByRole("group", { name: `Case ${index + 1}`, exact: true });
      const first = group(0);
      const expected = first.getByRole("combobox", {
        name: "Expected recommended route",
        exact: true,
      });
      const chooseRoute = async (route) => {
        await expected.click();
        await analyst.getByRole("option", { name: route, exact: true }).click();
      };
      const runCases = async () => {
        const [response] = await Promise.all([
          analyst.waitForResponse(
            (answer) =>
              answer
                .url()
                .endsWith(`/api/workflows/${workflowId}/cases/test`) &&
              answer.request().method() === "POST",
          ),
          button(panel, "Run cases").click(),
        ]);
        assert.equal(response.status(), 200, await response.text());
        return (await response.json()).run.results;
      };
      for (const index of [5, 4, 3])
        await button(group(index), "Remove case").click();
      for (const [index, name] of names.entries()) {
        await group(index)
          .getByRole("textbox", { name: "Name", exact: true })
          .fill(name);
      }
      await chooseRoute("Senior review");
      const disputed = await runCases();
      assert.equal(disputed.length, 3);
      assert.equal(disputed[0].passed, false);
      assert.equal(disputed[0].expected.route, "senior-review");
      assert.equal(disputed[0].observed.route, "standard-review");
      await region(panel, "Case results")
        .locator('tr[data-passed="false"]')
        .filter({ hasText: names[0] })
        .waitFor();
      assert.equal(
        await button(panel, "Submit for activation").isDisabled(),
        true,
      );
      await chooseRoute("Standard review");
      assert.ok((await runCases()).every((row) => row.passed));
      const results = region(panel, "Case results");
      for (const name of names) {
        await results
          .getByRole("row")
          .filter({ hasText: name })
          .getByText("Passed", { exact: true })
          .waitFor();
      }
      assert.equal(await results.locator("tbody tr").count(), 3);
      const summary = region(panel, "Plain-language summary");
      for (const name of [
        "What it reads",
        "What AI drafts",
        "Which rules apply",
        "Who decides",
        "What is saved",
      ]) {
        await summary.getByRole("heading", { name, exact: true }).waitFor();
      }
      const confirm = button(panel, confirmWords);
      await confirm.waitFor();
      await assert.doesNotReject(() =>
        analyst.waitForFunction(
          (words) =>
            [...document.querySelectorAll("button")].some(
              (b) => b.textContent?.includes(words) && !b.disabled,
            ),
          confirmWords,
          { timeout: 60_000 },
        ),
      );
      await confirm.click();
      await panel.getByText("Ready to submit for activation.").waitFor();
      await button(panel, "Submit for activation").click();
      await panel
        .getByText(/^Version [0-9]+ submitted for activation\.$/)
        .waitFor();
      assert.equal(await button(analyst, "Activate").count(), 0);
      await shot(analyst, "2-submitted");
    },
  );

  const owner = await person("release-owner");
  await step("an independent release owner activates it", async () => {
    await owner.goto(`${origin}/#/workflows/${workflowId}`);
    const version = region(owner, "Release for activation");
    await button(version, "Activate").click();
    await version.getByText("Active", { exact: true }).first().waitFor();
    await shot(owner, "3-active");
  });

  const requester = await person("requester");
  await step(
    "the requester sends a source request ID to the active workflow",
    async () => {
      await button(views(requester), "Run history").click();
      const panel = region(requester, "Pricing requests, version 2");
      await panel
        .getByRole("combobox", { name: "Workflow" })
        .selectOption(workflowId);
      await panel
        .getByRole("textbox", { name: "Source request ID" })
        .fill(requestId);
      await button(panel, "Send for review").click();
      await panel
        .getByText(`Request ${requestId}: waiting for a reviewer`)
        .waitFor({ timeout: 30_000 });
      await shot(requester, "4-sent");
    },
  );

  const reviewer = await person("reviewer");
  const packet = region(reviewer, "Pricing review packet");
  await step(
    "the reviewer opens the packet and downloads the attachment",
    async () => {
      await button(views(reviewer), "Review inbox").click();
      const inbox = region(reviewer, "Pricing reviews, version 2");
      await inbox
        .getByRole("button", { name: new RegExp(`^Request ${requestId} `) })
        .click();
      await packet
        .getByRole("heading", { name: `Request ${requestId}` })
        .waitFor();
      await packet.getByText("Return to the preparer").first().waitFor();
      const compared = region(packet, "Source values beside extracted values");
      assert.ok(
        (await compared.locator('tr[data-difference="true"]').count()) >= 1,
      );
      await compared.getByText("Differs from the request").first().waitFor();
      await packet.getByRole("heading", { name: "AI draft" }).waitFor();
      await packet
        .getByText("Model: scripted-model@2", { exact: true })
        .waitFor();
      await packet.getByText("Synthetic source data").waitFor();
      const attachments = region(packet, "Attachments");
      const [download] = await Promise.all([
        reviewer.waitForEvent("download"),
        attachments.getByRole("link").first().click(),
      ]);
      const saved = join(evidence, "downloaded-attachment.txt");
      await download.saveAs(saved);
      await shot(reviewer, "5-packet");
    },
  );

  if (freshnessControl) {
    await step(
      "a stale source watermark keeps both decisions disabled and saves no result",
      async () => {
        const path = await sentRun(requester, requestId);
        const releaseId = await releaseFor(requester);
        const current = await read(reviewer, `${path}/packet`);
        const clocks = JSON.parse(readFileSync(freshnessControl, "utf8"));
        clocks.clock = new Date(
          Date.parse(clocks.clock) + 61_000,
        ).toISOString();
        writeClock(clocks);
        await reviewer.reload();
        const stale = packet.getByText(
          "The source evidence is too old. Reading the source again.",
        );
        await stale.waitFor();
        await packet
          .getByRole("textbox", { name: "Reason for return" })
          .fill(returnReason);
        assert.equal(await button(packet, "Approve").isDisabled(), true);
        assert.equal(await button(packet, "Return").isDisabled(), true);
        const again = await read(reviewer, `${path}/packet`);
        assert.equal(again.freshness.as_of, current.freshness.as_of);
        assert.equal(again.freshness.state, "reading_again");
        const denied = await call(reviewer, "POST", `${path}/decision`, {
          action: "approve",
          packet_digest: current.digest,
        });
        assert.equal(denied.status(), 409);
        assert.equal((await denied.json()).code, "review_evidence_stale");
        const result = await call(
          requester,
          "GET",
          `${path}/result?release_id=${releaseId}`,
        );
        assert.equal(result.status(), 409);
        assert.equal((await result.json()).code, "pricing_result_unavailable");
        await shot(reviewer, "5-stale");

        // Keep both clocks frozen until the worker commits the stale reread.
        const deadline = performance.now() + 20_000;
        const due = Date.parse(clocks.clock) + 60_000;
        await waitForRetry(path.split("/").at(-1), due, deadline);
        clocks.clock = new Date(due).toISOString();
        writeClock({ clock: clocks.clock, source: clocks.clock });
        await refreshedPacket(reviewer, path, deadline);
        await button(packet, "Check for refreshed evidence").click();
        await stale.waitFor({ state: "hidden" });
        const repinned = await read(reviewer, `${path}/packet`);
        assert.equal(repinned.freshness.state, "current");
        assert.equal(
          Date.parse(repinned.freshness.as_of),
          Date.parse(clocks.clock),
        );
        assert.equal(repinned.digest, current.digest);
        assert.deepEqual(repinned.evidence.receipts, current.evidence.receipts);
        await shot(reviewer, "5-current");
      },
    );

    await step(
      "a stale tab is refused and the replacement shows the changed source price",
      async () => {
        const path = await sentRun(requester, requestId);
        const releaseId = await releaseFor(requester);
        const old = await read(reviewer, `${path}/packet`);
        const oldSource = old.comparison.find((line) => line.source).source;
        const before = `${oldSource.requested_price} ${oldSource.currency}`;
        const staleTab = await person("reviewer");
        await staleTab.goto(reviewer.url());
        const stalePacket = region(staleTab, "Pricing review packet");
        await stalePacket
          .getByRole("heading", { name: "AI draft", exact: true })
          .waitFor();
        const { clock } = JSON.parse(readFileSync(freshnessControl, "utf8"));
        const later = new Date(Date.parse(clock) + 61_000).toISOString();
        writeClock({
          clock: later,
          source: later,
          price_change: { request_id: requestId, price: "0.13" },
        });
        const changed = await refreshedPacket(reviewer, path);
        assert.notEqual(changed.digest, old.digest);
        assert.notEqual(
          changed.evidence.source_digest,
          old.evidence.source_digest,
        );
        assert.equal(changed.draft, null);
        assert.ok(changed.notes.some((note) => note.includes("model budget")));

        const decisionUrl = `${origin}/api${path}/decision`;
        expectedDecisionConflicts.set(staleTab, decisionUrl);
        const [refused] = await Promise.all([
          staleTab.waitForResponse(
            (response) =>
              response.url() === decisionUrl &&
              response.request().method() === "POST",
          ),
          button(stalePacket, "Approve").click(),
        ]);
        assert.equal(refused.status(), 409);
        assert.equal((await refused.json()).code, "review_superseded");
        await staleTab
          .getByRole("alert")
          .filter({ hasText: "Review the current packet" })
          .waitFor();
        const changes = stalePacket.getByRole("table", {
          name: "Changed source values",
        });
        const prices = changes
          .getByRole("row")
          .filter({ hasText: "Requested price" });
        await prices.getByRole("cell", { name: before, exact: true }).waitFor();
        await prices
          .getByRole("cell", {
            name: `0.13 ${oldSource.currency}`,
            exact: true,
          })
          .waitFor();
        await stalePacket
          .getByRole("heading", { name: "No AI draft", exact: true })
          .waitFor();
        await stalePacket.getByText("Synthetic source data").waitFor();
        assert.equal(
          (
            await call(
              requester,
              "GET",
              `${path}/result?release_id=${releaseId}`,
            )
          ).status(),
          409,
        );
        await shot(staleTab, "5-source-price-changed");
        await staleTab.context().close();
        await reviewer.reload();
        await packet
          .getByRole("table", { name: "Changed source values" })
          .waitFor();
      },
    );
  }

  await step(
    "the independent reviewer approves the current packet",
    async () => {
      const reason = packet.getByRole("textbox", { name: "Reason for return" });
      await reason.fill(returnReason);
      await button(packet, "Approve").click();
      const approval = packet.getByRole("group", { name: "Confirm approval" });
      await approval
        .getByText("Approving will discard the return reason.")
        .waitFor();
      await button(approval, "Keep editing").click();
      assert.equal(await reason.inputValue(), returnReason);
      const path = await sentRun(requester, requestId);
      const releaseId = await releaseFor(requester);
      assert.equal(
        (
          await call(requester, "GET", `${path}/result?release_id=${releaseId}`)
        ).status(),
        409,
      );
      await button(packet, "Approve").click();
      await button(approval, "Approve and discard reason").click();
      await packet.getByText("Decision saved: approved.").waitFor();
      await shot(reviewer, "6-approved");
    },
  );

  await step("the requester sees the decision", async () => {
    const panel = region(requester, "Pricing requests, version 2");
    await button(panel, "Refresh").click();
    await panel.getByText(`Request ${requestId}: approved`).waitFor();
    await shot(requester, "7-approved");
  });

  await step("a second request is returned with a visible reason", async () => {
    const sent = region(requester, "Pricing requests, version 2");
    await sent
      .getByRole("textbox", { name: "Source request ID" })
      .fill(returnId);
    await button(sent, "Send for review").click();
    await sent
      .getByText(`Request ${returnId}: waiting for a reviewer`)
      .waitFor();
    await reviewer.reload();
    const inbox = region(reviewer, "Pricing reviews, version 2");
    await inbox
      .getByRole("button", { name: new RegExp(`^Request ${returnId} `) })
      .click();
    const packet = region(reviewer, "Pricing review packet");
    await packet
      .getByRole("heading", { name: `Request ${returnId}` })
      .waitFor();
    assert.equal(await button(packet, "Return").isDisabled(), true);
    await packet
      .getByRole("textbox", { name: "Reason for return" })
      .fill(returnReason);
    await button(packet, "Return").click();
    await packet.getByText("Decision saved: returned.").waitFor();
    await button(sent, "Refresh").click();
    await sent.getByText(`Request ${returnId}: returned`).waitFor();
    await sent.getByText(`Return reason: ${returnReason}`).waitFor();
    await shot(requester, "8-returned");
  });

  await step(
    "the source raiser can read the packet and sees that another reviewer must decide",
    async () => {
      const sent = region(requester, "Pricing requests, version 2");
      await sent
        .getByRole("textbox", { name: "Source request ID" })
        .fill(raiserId);
      await button(sent, "Send for review").click();
      await sent
        .getByText(`Request ${raiserId}: waiting for a reviewer`)
        .waitFor();
      await reviewer.reload();
      const inbox = region(reviewer, "Pricing reviews, version 2");
      await inbox
        .getByRole("button", { name: new RegExp(`^Request ${raiserId} `) })
        .click();
      await packet
        .getByText("Another reviewer must decide this request.")
        .waitFor();
      assert.equal(await button(packet, "Approve").count(), 0);
      assert.equal(await button(packet, "Return").count(), 0);
      const path = await sentRun(requester, raiserId);
      const opened = await read(reviewer, `${path}/packet`);
      assert.equal(opened.decision_eligibility, "not_independent");
      assert.equal(Object.hasOwn(opened.request, "raiser_directory_id"), false);
      const refused = await call(reviewer, "POST", `${path}/decision`, {
        action: "approve",
        packet_digest: opened.digest,
      });
      assert.equal(refused.status(), 403);
      assert.equal((await refused.json()).code, "reviewer_not_independent");
      await shot(reviewer, "9-raiser-ineligible");
    },
  );

  await step(
    "the analyst can follow both runs without request content",
    async () => {
      const mine = await call(requester, "GET", "/pricing-review/v2/requests");
      assert.equal(mine.status(), 200);
      const sent = await mine.json();
      await button(views(analyst), "Run history").click();
      await button(analyst, "Show pricing run history").click();
      const history = region(analyst, "Pricing run history, version 2");
      for (const [id, status] of [
        [requestId, "approved"],
        [returnId, "returned"],
      ]) {
        const { run_id: runId } = sent.find((row) => row.request_id === id);
        const route = `/pricing-review/v2/runs/${runId}`;
        const outline = await call(analyst, "GET", route);
        assert.equal(outline.status(), 200);
        const body = await outline.json();
        assert.equal(body.status, status);
        assert.equal(body.version, 2);
        assert.equal(body.content.visible, false);
        assert.equal(body.decision.reviewer, "reviewer");
        assert.ok(body.recommended_route.label);
        assert.equal(
          body.steps.find((step) => step.id === "save").status,
          status === "approved" ? "completed" : "skipped",
        );
        assert.ok(!JSON.stringify(body).includes(id));
        assert.ok(!JSON.stringify(body).includes(returnReason));
        assert.equal(
          (await call(analyst, "GET", `${route}/packet`)).status(),
          403,
        );
        const summary = history.locator("summary").filter({ hasText: runId });
        await summary.click();
        const details = summary.locator("..");
        await details
          .getByText(`Recommended route: ${body.recommended_route.label}`)
          .waitFor();
        await details.getByText(/Reviewed by reviewer/).waitFor();
        await details
          .getByText(
            new RegExp(
              `Save: ${status === "approved" ? "Completed" : "Skipped"}`,
            ),
          )
          .waitFor();
        await shot(analyst, `outline-${status}`);
      }
    },
  );

  assert.deepEqual(problems, []);
  console.log(JSON.stringify({ passed: true, steps, problems }));
} catch (error) {
  console.log(
    JSON.stringify({ passed: false, steps, problems, error: String(error) }),
  );
  process.exitCode = 1;
} finally {
  await browser.close();
}
