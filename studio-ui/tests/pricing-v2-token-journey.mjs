// Pricing review version 2 with entra-token sign-in, in the real Studio interface against a
// real hosted Studio (lane 9B). Started by scripts/pricing_v2_token_journey.py, which owns the
// server and signs every token with the test suite's synthetic key.
//
// Playwright answers for the Studio's https public origin by forwarding each request to the
// loopback server, and answers the identity provider's authorize and token endpoints itself
// with the signed synthetic token of the person signing in. Every other request is aborted and
// no name resolves. Nothing is seeded: the release owner approves the shipped parts and grants
// each scope and the application's registration explicitly.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
import { chromium } from "playwright";

const {
  backend,
  public: site,
  authority,
  tokens,
  subjects,
  requestId,
  otherDivisionId,
  evidence,
} = JSON.parse(readFileSync(0, "utf8"));
const workflowId = "pricing-v2-token-desk";
const typeLabel = "Pricing change review (version 2)";
const confirmWords = "I have read the summary and it does what I meant";
const division = "SYN-MERCURY";
const root = "/api/pricing-review/v2";
mkdirSync(evidence, { recursive: true });

const button = (scope, name) => scope.getByRole("button", { name, exact: true });
const region = (scope, name) => scope.getByRole("region", { name, exact: true });
const views = (page) => page.getByRole("navigation", { name: "Workspace views" });
const shot = (page, name) => page.screenshot({ path: join(evidence, `${name}.png`), fullPage: true });
const steps = [];
const problems = [];
const calls = {};

const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
  args: ["--host-resolver-rules=MAP * ~NOTFOUND", "--disable-quic"],
});

async function person(role) {
  // Each person in an isolated context, signing in through the interface's own code flow.
  const context = await browser.newContext({ acceptDownloads: true });
  const challenges = new Map();
  const cors = { "Access-Control-Allow-Origin": site };
  calls[role] = [];
  await context.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === new URL(authority).origin) {
      if (url.pathname.endsWith("/oauth2/v2.0/authorize")) {
        const code = `synthetic-code-${role}-${challenges.size + 1}`;
        challenges.set(code, url.searchParams.get("code_challenge"));
        const back = new URL(url.searchParams.get("redirect_uri"));
        assert.equal(back.origin, site);
        back.searchParams.set("code", code);
        back.searchParams.set("state", url.searchParams.get("state") ?? "");
        return route.fulfill({
          contentType: "text/html",
          body: `<!doctype html><script>location.replace(${JSON.stringify(back.href)})</script>`,
        });
      }
      if (url.pathname.endsWith("/oauth2/v2.0/token")) {
        if (request.method() === "OPTIONS") {
          return route.fulfill({
            status: 204,
            headers: {
              ...cors,
              "Access-Control-Allow-Headers": "content-type",
              "Access-Control-Allow-Methods": "POST",
            },
          });
        }
        const form = new URLSearchParams(request.postData() ?? "");
        const verified =
          createHash("sha256").update(form.get("code_verifier") ?? "").digest("base64url") ===
          challenges.get(form.get("code"));
        if (!verified) return route.fulfill({ status: 400, headers: cors, json: { error: "invalid_grant" } });
        return route.fulfill({
          headers: cors,
          json: { access_token: tokens[role], refresh_token: `synthetic-refresh-${role}`, expires_in: 3600 },
        });
      }
      return route.abort();
    }
    if (url.origin !== site) return route.abort();
    if (url.pathname.startsWith("/api/")) {
      calls[role].push({
        method: request.method(),
        path: url.pathname,
        bearer: request.headers()["authorization"] === `Bearer ${tokens[role]}`,
      });
    }
    // Stands in for TLS termination: the same request, sent to the loopback Studio.
    try {
      const response = await route.fetch({ url: `${backend}${url.pathname}${url.search}` });
      return await route.fulfill({ response });
    } catch (error) {
      // Only a request still in flight when its page closes ends here.
      if (!String(error).includes("disposed") && !String(error).includes("closed")) throw error;
    }
  });
  const page = await context.newPage();
  page.on("pageerror", (error) => problems.push(`${role}: ${error.message}`));
  page.on("console", (message) => {
    if (message.type() === "error") problems.push(`${role} console: ${message.text()}`);
  });
  await page.goto(`${site}/`);
  await page.getByText("Entra · synthetic", { exact: true }).waitFor({ timeout: 20_000 });
  assert.deepEqual(await context.cookies(), []);
  return page;
}

async function step(name, fn) {
  const started = Date.now();
  await fn();
  steps.push({ name, seconds: (Date.now() - started) / 1000 });
  console.log(`ok ${steps.length} ${name}`);
}

// A direct call to the Studio with one caller's token, as the browser would send it.
async function api(role, method, path, body) {
  const response = await fetch(`${backend}/api${path}`, {
    method,
    headers: {
      authorization: `Bearer ${tokens[role]}`,
      origin: site,
      ...(body === undefined ? {} : { "content-type": "application/json" }),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  return { status: response.status, body: text ? JSON.parse(text) : null };
}

try {
  const owner = await person("release-owner");
  await step("the release owner approves the shipped version 2 parts", async () => {
    const catalog = await api("release-owner", "GET", "/catalog");
    assert.equal(catalog.status, 200);
    const drafts = catalog.body.filter((record) => record.status === "draft");
    assert.ok(drafts.length > 0, "Shipped operations wait for a release owner.");
    for (const record of drafts) {
      const approved = await api("release-owner", "POST", `/operations/${record.operation.id}/approve`);
      assert.equal(approved.status, 200, JSON.stringify(approved.body));
    }
    const rules = await api("release-owner", "GET", "/logic/approvals");
    const waiting = rules.body.filter((rule) => rule.status !== "approved");
    assert.ok(waiting.some((rule) => rule.logic_id === "pricing-v2-guidelines"));
    for (const rule of waiting) {
      const approved = await api(
        "release-owner",
        "POST",
        `/logic/definitions/${rule.logic_id}/versions/${rule.version}/approval`,
        { digest: rule.digest },
      );
      assert.equal(approved.status, 200, JSON.stringify(approved.body));
    }
  });

  await step("the release owner grants each scope and registers the application on screen", async () => {
    await owner.goto(`${site}/#/access`);
    await owner.getByRole("heading", { name: "Access" }).waitFor();
    const grant = owner.getByRole("form", { name: "Grant a scope" });
    const type = grant.getByRole("combobox", { name: "Type", exact: true });
    assert.deepEqual(await type.selectOption({ label: "Pricing change review" }), ["pricing-review"]);
    for (const role of ["requester", "reviewer", "application"]) {
      await grant.getByLabel("Object ID").fill(subjects[role]);
      const all = grant.getByRole("checkbox", { name: "All values" });
      if (await all.isChecked()) await all.uncheck();
      await grant.getByLabel("Values", { exact: true }).fill(division);
      await button(grant, "Grant scope").click();
      await owner.getByText("Scope granted.").waitFor();
      await owner.getByRole("cell", { name: subjects[role], exact: true }).waitFor();
    }
    const register = owner.getByRole("form", { name: "Register an application" });
    await register.getByLabel("Object ID").fill(subjects.application);
    await register.getByLabel("Display name").fill("Synthetic pricing caller");
    await register.getByLabel("Workflow IDs").fill(workflowId);
    await button(register, "Register application").click();
    await owner.getByText("Application registered.").waitFor();
    const grants = await api("release-owner", "GET", "/access/scope-grants");
    assert.equal(grants.status, 200);
    assert.deepEqual(
      grants.body.map((row) => [row.subject, row.type_id, row.scope, row.values]).sort(),
      ["requester", "reviewer", "application"]
        .map((role) => [subjects[role], "pricing-review", "division", [division]])
        .sort(),
    );
    await shot(owner, "1-access");
  });

  const analyst = await person("analyst");
  await step("the analyst creates a version 2 workflow, runs and confirms its cases and submits it", async () => {
    // An empty workspace shows only New workflow; there is no view to choose yet.
    await button(analyst, "New workflow").click();
    const dialog = analyst.getByRole("dialog", { name: "New workflow" });
    await dialog.getByRole("radio", { name: typeLabel, exact: true }).check();
    for (const optional of ["Extract from documents (AI-proposed)", "Summarise the findings (draft)"])
      await dialog.getByRole("checkbox", { name: optional, exact: true }).check();
    await dialog.getByRole("textbox", { name: "Workflow name" }).fill("Pricing desk by token");
    await dialog.getByRole("textbox", { name: "Workflow ID" }).fill(workflowId);
    await button(dialog, "Create draft").click();
    await dialog.waitFor({ state: "hidden" });
    await analyst.waitForURL((url) => url.hash === `#/workflows/${workflowId}`);
    const panel = region(analyst, "Example cases");
    const [response] = await Promise.all([
      analyst.waitForResponse(
        (answer) =>
          answer.url().endsWith(`/api/workflows/${workflowId}/cases/test`) &&
          answer.request().method() === "POST",
      ),
      button(panel, "Run cases").click(),
    ]);
    assert.equal(response.status(), 200, await response.text());
    assert.ok((await response.json()).run.results.every((row) => row.passed));
    const confirm = button(panel, confirmWords);
    await confirm.waitFor();
    await analyst.waitForFunction(
      (words) =>
        [...document.querySelectorAll("button")].some((b) => b.textContent?.includes(words) && !b.disabled),
      confirmWords,
      { timeout: 60_000 },
    );
    await confirm.click();
    await panel.getByText("Ready to submit for activation.").waitFor();
    await button(panel, "Submit for activation").click();
    await panel.getByText(/^Version [0-9]+ submitted for activation\.$/).waitFor();
    assert.equal(await button(analyst, "Activate").count(), 0);
    await shot(analyst, "2-submitted");
  });

  await step("an independent release owner activates it", async () => {
    await owner.goto(`${site}/#/workflows/${workflowId}`);
    const version = region(owner, "Release for activation");
    await button(version, "Activate").click();
    await version.getByText("Active", { exact: true }).first().waitFor();
    await shot(owner, "3-active");
  });

  const requester = await person("requester");
  await step("the requester sends a request in scope, and one outside it is not available", async () => {
    await button(views(requester), "Run history").click();
    const panel = region(requester, "Pricing requests, version 2");
    await panel.getByRole("combobox", { name: "Workflow" }).selectOption(workflowId);
    for (const [id, words] of [
      [requestId, "waiting for a reviewer"],
      [otherDivisionId, "not available"],
    ]) {
      await panel.getByRole("textbox", { name: "Source request ID" }).fill(id);
      await button(panel, "Send for review").click();
      await panel.getByText(`Request ${id}: ${words}`).waitFor({ timeout: 30_000 });
    }
    await shot(requester, "4-sent");
  });

  const reviewer = await person("reviewer");
  const packet = region(reviewer, "Pricing review packet");
  await step("the reviewer opens the packet, downloads the attachment and approves", async () => {
    await button(views(reviewer), "Review inbox").click();
    const inbox = region(reviewer, "Pricing reviews, version 2");
    await inbox.getByRole("button", { name: new RegExp(`^Request ${requestId} `) }).click();
    await packet.getByRole("heading", { name: `Request ${requestId}` }).waitFor();
    await packet.getByText("Synthetic source data").waitFor();
    const [download] = await Promise.all([
      reviewer.waitForEvent("download"),
      region(packet, "Attachments").getByRole("link").first().click(),
    ]);
    await download.saveAs(join(evidence, "downloaded-attachment.txt"));
    await shot(reviewer, "5-packet");
    await button(packet, "Approve").click();
    await packet.getByText("Decision saved: approved.").waitFor();
    await shot(reviewer, "6-approved");
  });

  await step("the requester sees the decision", async () => {
    const panel = region(requester, "Pricing requests, version 2");
    await button(panel, "Refresh").click();
    await panel.getByText(`Request ${requestId}: approved`).waitFor();
    await shot(requester, "7-approved");
  });

  await step("once the reviewer's scope is removed, the same download is refused on screen", async () => {
    const mine = await api("requester", "GET", `${root.slice(4)}/requests`);
    const runId = mine.body.find((row) => row.request_id === requestId).run_id;
    // An auditor, given the type's scope, reads who has read this request's content.
    const audited = await api("release-owner", "PUT", `/access/scope-grants/pricing-review/${subjects.auditor}`, {
      values: [division],
    });
    assert.equal(audited.status, 200);
    const reads = async () => {
      const answer = await api("auditor", "GET", `/runs/${runId}/access-records`);
      assert.equal(answer.status, 200);
      return answer.body;
    };
    const reviewerDownloads = (records) =>
      records.filter((r) => r.reader === subjects.reviewer && r.content === "attachment").length;
    const before = await reads();
    // Allowed before: the reviewer's earlier download is on record, and the scope is held.
    assert.ok(reviewerDownloads(before) >= 1);
    const held = (grants) =>
      grants.body.some((row) => row.subject === subjects.reviewer && row.type_id === "pricing-review");
    assert.ok(held(await api("release-owner", "GET", "/access/scope-grants")));

    await owner.goto(`${site}/#/access`);
    await button(owner, `Remove pricing-review scope from ${subjects.reviewer}`).click();
    // The removal asks to be confirmed, and only the server's answer commits it.
    const confirm = owner.getByRole("dialog", { name: "Remove scope grant" });
    await confirm.waitFor();
    const [removed] = await Promise.all([
      owner.waitForResponse(
        (response) =>
          response.request().method() === "DELETE" &&
          response.url().endsWith(`/access/scope-grants/pricing-review/${subjects.reviewer}`),
      ),
      button(confirm, "Remove scope grant").click(),
    ]);
    assert.equal(removed.status(), 200);
    await confirm.waitFor({ state: "hidden" });
    await owner.getByText("Scope removed.").waitFor();
    await owner.getByRole("cell", { name: subjects.reviewer, exact: true }).waitFor({ state: "detached" });
    assert.equal(held(await api("release-owner", "GET", "/access/scope-grants")), false);
    let downloaded = false;
    reviewer.on("download", () => (downloaded = true));
    const link = region(packet, "Attachments").getByRole("link").first();
    const name = (await link.innerText()).trim();
    const [answer] = await Promise.all([
      reviewer.waitForResponse((response) => response.url().includes("/attachments/")),
      link.click(),
    ]);
    assert.ok([403, 404].includes(answer.status()), String(answer.status()));
    await region(packet, "Attachments").getByRole("alert").getByText(`${name} could not be downloaded.`).waitFor();
    assert.equal(downloaded, false);
    // The browser logs the one refusal this step expects; nothing else is excused.
    const expected = "reviewer console: Failed to load resource: the server responded with a status of 403 (Forbidden)";
    const at = problems.indexOf(expected);
    if (answer.status() === 403 && at >= 0) problems.splice(at, 1);
    // Rejected after: the reviewer's own next read finds nothing, and no read was recorded.
    const inbox = await api("reviewer", "GET", `${root.slice(4)}/inbox`);
    assert.equal(inbox.status, 200);
    assert.deepEqual(inbox.body, []);
    const after = await reads();
    assert.equal(after.length, before.length);
    assert.equal(reviewerDownloads(after), reviewerDownloads(before));
    await shot(reviewer, "8-refused");
  });

  await step("request content stays a person's: the application and the analyst are refused", async () => {
    const mine = await api("requester", "GET", `${root.slice(4)}/requests`);
    const runId = mine.body.find((row) => row.request_id === requestId).run_id;
    const reference = mine.body.find((row) => row.request_id === requestId).reference;
    // The registered, granted application sends and reads only its own reference.
    const sent = await api("application", "POST", `${root.slice(4)}/requests`, {
      workflow_id: workflowId,
      request_id: requestId,
      key: "token-journey-app-1",
    });
    assert.equal(sent.status, 202, JSON.stringify(sent.body));
    const own = await api("application", "GET", `${root.slice(4)}/requests/${sent.body.reference}`);
    assert.equal(own.status, 200);
    const theirs = await api("application", "GET", `${root.slice(4)}/requests/${reference}`);
    assert.equal(theirs.status, 404);
    for (const path of [
      "/requests",
      "/workflows",
      "/inbox",
      `/runs/${runId}`,
      `/runs/${runId}/packet`,
      `/runs/${runId}/attachments`,
    ]) {
      const read = await api("application", "GET", `${root.slice(4)}${path}`);
      assert.equal(read.status, 403, `application ${path}`);
    }
    // With no scope for the type the analyst sees none of its requests (06-SPECS 3.6): the
    // run answers as one that does not exist, and is not listed.
    assert.equal((await api("analyst", "GET", `${root.slice(4)}/runs/${runId}`)).status, 404);
    const unlisted = await api("analyst", "GET", `${root.slice(4)}/runs`);
    assert.equal(unlisted.status, 200);
    assert.ok(!unlisted.body.some((row) => row.id === runId));
    const scoped = await api("release-owner", "PUT", `/access/scope-grants/pricing-review/${subjects.analyst}`, {
      values: [division],
    });
    assert.equal(scoped.status, 200);
    // Given the scope, the analyst follows the run without its content.
    assert.equal((await api("analyst", "GET", `${root.slice(4)}/runs/${runId}`)).status, 200);
    const listed = await api("analyst", "GET", `${root.slice(4)}/runs`);
    assert.ok(listed.body.some((row) => row.id === runId));
    assert.equal((await api("analyst", "GET", `${root.slice(4)}/runs/${runId}/packet`)).status, 403);
    assert.equal((await api("analyst", "GET", `${root.slice(4)}/inbox`)).status, 403);
  });

  await step("every browser call carried its person's token and no cookie", async () => {
    for (const [role, made] of Object.entries(calls)) {
      assert.ok(made.length > 0, role);
      assert.ok(made.every((call) => call.bearer), `${role}: ${JSON.stringify(made.filter((c) => !c.bearer))}`);
    }
    for (const page of [owner, analyst, requester, reviewer])
      assert.deepEqual(await page.context().cookies(), []);
  });

  assert.deepEqual(problems, []);
  console.log(JSON.stringify({ passed: true, steps, problems }));
} catch (error) {
  for (const [index, context] of browser.contexts().entries())
    for (const page of context.pages())
      await shot(page, `failed-${index}`).catch(() => {});
  console.log(JSON.stringify({ passed: false, steps, problems, error: String(error) }));
  process.exitCode = 1;
} finally {
  await browser.close();
}
