// The whole journey for a certified type that is not the pricing review: the ticket review.
// An analyst starts it from the type list, edits and rehearses its cases, confirms the
// summary and submits it; a release owner reads the evidence and activates it; a requester
// fills its form; a reviewer approves; run details show the saved result.
//
// Every /api request is answered by the real Studio app, in-process in a short Python helper
// (certified-type-fixture.py) that keeps one throwaway store for the whole check, offers the
// ticket review type and installs its operation and rule as two other people. Each page is
// one demo role, so each request is answered for that role. The only answer changed here is
// one lost acknowledgement: the requester's first request reaches the Studio and is recorded,
// and its answer is then dropped before the page receives it.
import assert from "node:assert/strict";
import { execFile, spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { checkInvoiceReview, checkPricingComparison } from "./certified-invoice-comparison.mjs";

const fromHere = (path) => fileURLToPath(new URL(path, import.meta.url));
const worktree = fromHere("../../");
const python =
  process.env.STUDIO_FIXTURE_PYTHON || fromHere("../../.venv/bin/python");
const origin = "http://127.0.0.1:45931";
// Created inside the cleanup boundary below, so it is removed whatever fails.
let store = "";
// Header screenshots taken by the label part, kept in the scratch folder for the report.
const shots = process.env.STUDIO_SHOTS ?? tmpdir();
const environment = {
  ...process.env,
  STUDIO_WORKTREE: worktree,
  // A throwaway key for the throwaway store only.
  STUDIO_STORE_MAC_KEY: randomBytes(32).toString("hex"),
};
delete environment.STUDIO_STORE_MAC_KEY_FILE;

// One request at a time, so the store sees them in the order the pages sent them.
// Reuse the fixture's Python process so simultaneous browser reads do not each pay for
// interpreter and module startup before the real request can reach Studio.
let queue = Promise.resolve();
let fixture;
function startFixture() {
  const child = spawn(python, [fromHere("./certified-type-fixture.py"), store, "--stream"], {
    cwd: worktree,
    env: environment,
    stdio: ["pipe", "pipe", "inherit"],
  });
  const replies = createInterface({ input: child.stdout })[Symbol.asyncIterator]();
  const closed = new Promise((resolve) => child.once("close", resolve));
  // End-of-stream or the write callback reports failure to the current request.
  child.on("error", () => undefined);
  child.stdin.on("error", () => undefined);
  return { child, replies, closed };
}

function studio(role, method, path, body, surface = "canvas", sessionSurface = "canvas") {
  const answer = queue.then(async () => {
    fixture ??= startFixture();
    const { child, replies, closed } = fixture;
    try {
      await new Promise((resolve, reject) => {
        child.stdin.write(JSON.stringify([role, method, path, body ?? null, surface, sessionSurface]) + "\n", (error) =>
          error ? reject(error) : resolve(),
        );
      });
      const reply = await within(replies.next(), 120000, `${method} ${path} fixture reply`);
      if (reply.done) throw new Error(`${method} ${path}: the Studio fixture stopped.`);
      return JSON.parse(reply.value);
    } catch (error) {
      // The failed call may have reached Studio. Only future calls get a new worker.
      fixture = undefined;
      child.kill("SIGKILL");
      await within(closed, 5000, "the failed Studio fixture to close");
      throw error;
    }
  });
  queue = answer.catch(() => undefined);
  return answer;
}

let browser;
const errors = [];
const sent = [];
// Every answer the Studio gave, in order: which role asked, what was sent and what came back.
const answers = [];
// Answers to hold back until a part releases them. Each is used once.
const holds = [];
// Hand-written answers given instead of the Studio's, for a refusal the Studio cannot yet give.
// Each is used once, and the request never reaches the Studio.
const instead = [];
let closing = false;
/**
 * Holds the next answer that `test` matches after the Studio has given it, until `release` is
 * called. `seen` settles with the answer once it is held. `release` may be given a function
 * that rewrites the answer before the page receives it.
 */
function holdNext(test) {
  let release;
  let seen;
  const hold = {
    test,
    used: false,
    gate: new Promise((resolve) => (release = resolve)),
    seen: new Promise((resolve) => (seen = resolve)),
  };
  hold.notify = seen;
  holds.push(hold);
  return {
    get seen() {
      return within(hold.seen, 30_000, "the expected Studio response");
    },
    release: (rewrite) => release(rewrite),
  };
}
/** Waits for `promise`, failing after `ms` with `what` rather than waiting for ever. */
function within(promise, ms, what) {
  let timer;
  return Promise.race([
    promise,
    new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(`Timed out waiting for ${what}.`)), ms);
    }),
  ]).finally(() => clearTimeout(timer));
}
/** Waits for an answer, given after `from` answers had already been given, that `test` matches. */
async function answered(test, from = 0, timeout = 60000) {
  const until = Date.now() + timeout;
  for (;;) {
    const found = answers.slice(from).find(test);
    if (found) return found;
    if (Date.now() > until) throw new Error("No matching answer arrived.");
    await new Promise((resolve) => setTimeout(resolve, 100));
  }
}
// The sessions this check keeps for the Studio, as a browser would see them: each has a cookie
// token, one person and its own CSRF token. A page's cookie decides whose session a request
// is answered in, and every request's cookie and CSRF header are logged as it is sent.
const sessions = new Map();
const requestLog = [];
let sessionCount = 0;
let pageCount = 0;
function newSession(role) {
  const token = `s${++sessionCount}-${randomBytes(6).toString("hex")}`;
  sessions.set(token, { role, csrf: randomBytes(12).toString("hex") });
  return token;
}
// Answers held before they reach the Studio: released to go on, or to fail at the network.
const preHolds = [];
function holdBefore(test) {
  let release;
  let seen;
  const hold = {
    test,
    used: false,
    gate: new Promise((resolve) => (release = resolve)),
    seen: new Promise((resolve) => (seen = resolve)),
  };
  hold.notify = seen;
  preHolds.push(hold);
  return { seen: hold.seen, release: (action) => release(action ?? "continue") };
}

/**
 * One page signed in as one demo role, or "anonymous" for a page that signs in itself.
 * `drop` decides which answers are lost on the way; `sessionDelay` delays every session read.
 */
async function signIn(signedIn, drop = () => false, { sessionDelay = 0 } = {}) {
  const id = ++pageCount;
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
    serviceWorkers: "block",
  });
  const page = await context.newPage();
  page.id = id;
  page.on("pageerror", (error) => errors.push(`${signedIn}: ${error.message}`));
  await context.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin !== origin) return route.abort();
    if (!url.pathname.startsWith("/api/")) {
      // Each time the page asks for a whole new document, as on a reload. A change of the
      // address's hash alone asks for nothing. Every other request outside the API, a script,
      // a style or the API reference's own document, is logged too, as it is sent.
      if (request.isNavigationRequest()) requestLog.push({ page: id, navigation: true, url: url.href });
      else requestLog.push({ page: id, asset: true, method: request.method(), path: url.pathname });
      const asset = url.pathname === "/" ? "/index.html" : url.pathname;
      return route.fulfill({
        path: fromHere(`../dist${asset}`),
      });
    }
    const method = request.method();
    const path = url.pathname + url.search;
    // Record dispatch before reading headers, which can finish out of order.
    const logged = { page: id, method, path: url.pathname };
    requestLog.push(logged);
    const headers = await request.allHeaders();
    const cookie = /(?:^|;\s*)studio_session=([^;]+)/.exec(headers.cookie ?? "")?.[1];
    let token = cookie && sessions.has(cookie) ? cookie : null;
    let setCookie = null;
    if (!token) {
      token = newSession(signedIn);
      setCookie = token;
    }
    const session = sessions.get(token);
    const role = session.role;
    const csrf = headers["x-studio-csrf"];
    Object.assign(logged, {
      cookie: token,
      role,
      csrf,
      // Whether the CSRF header is the one issued for the session whose cookie came with it.
      belongs: csrf === session.csrf,
    });
    if (method !== "GET") sent.push(`${role} ${method} ${url.pathname}`);
    const body = request.postData();
    const sentBody = body ? JSON.parse(body) : undefined;
    const before = preHolds.find(
      (item) => !item.used && item.test({ page: id, role, method, path: url.pathname, sent: sentBody }),
    );
    if (before) {
      before.used = true;
      before.notify(logged);
      if ((await before.gate) === "network") return route.abort("failed").catch(() => undefined);
    }
    if (method === "GET" && url.pathname === "/api/session" && sessionDelay)
      await new Promise((resolve) => setTimeout(resolve, sessionDelay));
    const written = instead.find(
      (item) => !item.used && item.test({ role, method, path: url.pathname, sent: sentBody }),
    );
    if (written) {
      written.used = true;
      answers.push({ role, method, path: url.pathname, search: url.search, sent: sentBody, ...written.answer });
      return route.fulfill({ status: written.answer.status, json: written.answer.body });
    }
    let answer;
    try {
      answer = await studio(role, method, path, body, headers["x-studio-authoring-surface"] ?? null);
    } catch (error) {
      // A request still in flight when the check ends has no store left to answer it.
      if (!closing) errors.push(`${role}: ${error.message}`);
      return route.abort().catch(() => undefined);
    }
    // The session read answers with this session's own CSRF token.
    if (method === "GET" && url.pathname === "/api/session" && answer.status === 200)
      answer.body = { ...answer.body, csrf: session.csrf };
    // An accepted switch begins a new session for the person signed in now.
    if (url.pathname === "/api/session/identity" && answer.status === 200 && answer.body?.subject) {
      setCookie = newSession(answer.body.subject);
      answer.body = { ...answer.body, csrf: sessions.get(setCookie).csrf };
    }
    const record = {
      page: id,
      role,
      method,
      path: url.pathname,
      search: url.search,
      sent: sentBody,
      status: answer.status,
      body: answer.body,
      // Which session's token the page sent with it.
      csrf,
      cookie: token,
    };
    const hold = holds.find((item) => !item.used && item.test(record));
    if (hold) {
      hold.used = true;
      hold.notify(record);
      const rewrite = await hold.gate;
      // What the Studio itself answered, kept beside what the page is given instead.
      record.original = answer.body;
      if (rewrite) Object.assign(answer, rewrite(answer));
      record.body = answer.body;
      record.status = answer.status;
    }
    answers.push(record);
    if (drop(method, url.pathname, answer.status))
      return route.abort("connectionreset");
    return route
      .fulfill({
        status: answer.status,
        json: answer.body,
        headers: setCookie ? { "set-cookie": `studio_session=${setCookie}; Path=/; SameSite=Strict` } : {},
      })
      .catch(() => undefined);
  });
  return page;
}
const button = (scope, name) => scope.getByRole("button", { name, exact: true });
/** Moves to another workspace view through the navigation rail. */
const goTo = (page, name) =>
  page
    .getByRole("navigation", { name: "Workspace views" })
    .getByRole("button", { name, exact: true })
    .click();
const failures = [];
async function part(name, run) {
  // STUDIO_PARTS, when set, runs only the parts whose names match it.
  if (process.env.STUDIO_PARTS && !new RegExp(process.env.STUDIO_PARTS).test(name)) return;
  try {
    await run();
    console.log(`ok ${name}`);
  } catch (error) {
    failures.push(`${name}: ${error.message.split("\n").slice(0, 6).join(" ")}`);
    console.log(`FAIL ${name}`);
    console.log(`  ${error.message.split("\n").slice(0, 3).join(" ").slice(0, 400)}`);
  }
}

const typeHeading = (page) =>
  page.getByRole("heading", { name: "Ticket review blocks", exact: true });
const block = (page, label) =>
  page.getByRole("list", { name: "Ticket review blocks" }).getByRole("listitem", { name: label, exact: true });

try {
  store = await mkdtemp(join(tmpdir(), "certified-type-"));
  browser = await chromium.launch({
    executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
    args: [
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
      "--proxy-server=http://127.0.0.1:1",
      "--proxy-bypass-list=127.0.0.1",
      "--disable-quic",
    ],
  });
  // Two drafts exist before the analyst signs in: one saved elsewhere with its Review block
  // removed, and one workflow that is not a certified type at all.
  const created = await studio(
    "analyst",
    "POST",
    "/api/workflow-types/ticket-review/workflows",
    JSON.stringify({ id: "ticket-broken", name: "Ticket desk without review", optional: ["summary"] }),
  );
  assert.equal(created.status, 201, JSON.stringify(created.body));
  const broken = structuredClone(created.body.spec);
  broken.nodes = broken.nodes.filter((node) => node.id !== "review");
  broken.edges = [
    { source: "calculate", target: "summary", port: "next" },
    { source: "summary", target: "publish", port: "next" },
  ];
  const savedBroken = await studio(
    "analyst",
    "PUT",
    "/api/logic/workflows/ticket-broken",
    JSON.stringify({ spec: broken, revision: 1 }),
  );
  assert.equal(savedBroken.status, 200, JSON.stringify(savedBroken.body));
  const { content } = JSON.parse(
    await readFile(fromHere("../../examples/service_brief.bundle.json"), "utf8"),
  );
  const plain = { ...content.workflow, id: "plain-flow", name: "Plain service flow" };
  const savedPlain = await studio(
    "developer",
    "PUT",
    "/api/workflows/plain-flow",
    JSON.stringify({ spec: plain, revision: 0 }),
  );
  assert.equal(savedPlain.status, 200, JSON.stringify(savedPlain.body));

  const analyst = await signIn("analyst");

  await part("an analyst starts a workflow from the type list", async () => {
    await analyst.goto(`${origin}/#/workflows/ticket-broken`);
    await typeHeading(analyst).waitFor({ timeout: 30000 });
    await button(analyst, "New workflow").click();
    const dialog = analyst.getByRole("dialog", { name: "New workflow" });
    await dialog.waitFor();
    assert.equal(await dialog.getByRole("radio", { name: "Blank workflow" }).count(), 0);
    await dialog.getByRole("radio", { name: "Pricing change review" }).waitFor();
    await dialog.getByRole("radio", { name: "Ticket review" }).check();
    const optional = dialog.getByRole("checkbox", { name: "AI summary (draft)" });
    assert.equal(await optional.isChecked(), true);
    await dialog.getByText("The AI summary block.").waitFor();
    await dialog.getByRole("textbox", { name: "Workflow name" }).fill("Ticket desk");
    // The server refuses an ID that is taken, and says so beside the ID.
    await dialog.getByRole("textbox", { name: "Workflow ID" }).fill("ticket-broken");
    await button(dialog, "Create draft").click();
    const taken = dialog.locator("#new-workflow-id-error");
    await taken.waitFor();
    assert.equal(await taken.innerText(), "A workflow already uses this ID. Choose another ID.");
    await dialog.getByRole("textbox", { name: "Workflow ID" }).fill("ticket-desk");
    await button(dialog, "Create draft").click();
    await dialog.waitFor({ state: "hidden" });
    await analyst.waitForURL(/#\/workflows\/ticket-desk$/);
  });

  await part("the builder shows the type's blocks by role, with the AI draft labelled", async () => {
    await typeHeading(analyst).waitFor();
    const blocks = analyst.getByRole("list", { name: "Ticket review blocks" });
    assert.deepEqual(
      await blocks.getByRole("heading", { level: 4 }).allInnerTexts(),
      ["Queue rule", "AI summary (draft)", "Review", "Save result"],
    );
    await block(analyst, "AI summary (draft)").getByText("Optional", { exact: true }).waitFor();
    await block(analyst, "Queue rule").getByText("Required", { exact: true }).waitFor();
    await block(analyst, "Queue rule").getByText("The Queue rule block.").waitFor();
    // Every block, required ones included, offers a control that removes it (BU-01).
    await button(block(analyst, "Review"), "Remove Review").waitFor();
    await analyst.getByText("The server found no problems with this draft.").waitFor();
    // A picture of the same blocks sits above the list. It is one image with words for
    // what it shows, it points to the list, and nothing in it can take the keyboard.
    const figure = analyst.getByRole("figure", {
      name: /^How the blocks connect\. The list below has the same blocks/,
    });
    const image = figure.getByRole("img");
    const words = await image.getAttribute("aria-label");
    assert.match(words, /^Diagram of 4 blocks and 3 connections\. /);
    assert.match(words, / ends the workflow\.$/);
    assert.equal(await image.getAttribute("aria-details"), await blocks.getAttribute("id"));
    assert.equal(await figure.locator("[data-block-id]").count(), 4);
    assert.equal(await figure.locator(".react-flow__edge").count(), 3);
    assert.equal(await figure.locator("[inert]").count(), 1);
    assert.equal(
      await figure.evaluate(
        (node) =>
          [...node.querySelectorAll("*")].filter(
            (element) => element.tabIndex >= 0 && !element.closest("[inert]"),
          ).length,
      ),
      0,
      "nothing in the picture is a tab stop",
    );
    // Every block drawn is named in the words, by the name the list shows for it.
    const drawn = await figure
      .locator("[data-block-id] .node-heading strong")
      .allInnerTexts();
    assert.equal(drawn.length, 4);
    for (const name of drawn) assert.ok(words.includes(name), name);
    // The whole picture is inside its frame.
    assert.equal(
      await figure.evaluate((node) => {
        const frame = node.querySelector(".type-picture-flow").getBoundingClientRect();
        return [...node.querySelectorAll("[data-block-id]")].every((card) => {
          const box = card.getBoundingClientRect();
          return box.left >= frame.left && box.right <= frame.right &&
            box.top >= frame.top && box.bottom <= frame.bottom;
        });
      }),
      true,
      "every block is drawn inside the frame",
    );
    // Removing and restoring the optional block gives the type's other accepted graph. Each
    // result is read only after the server has answered for that exact draft.
    const checked = (withSummary, from) =>
      answered(
        (item) =>
          item.path === "/api/logic/validate" &&
          item.sent.nodes.some((node) => node.id === "summary") === withSummary,
        from,
      );
    let from = answers.length;
    await button(analyst, "Remove AI summary (draft)").click();
    await button(analyst, "Add AI summary (draft)").waitFor();
    assert.match(await block(analyst, "AI summary (draft)").innerText(), /This draft has no AI summary \(draft\) block\./);
    assert.deepEqual((await checked(false, from)).body.issues, []);
    await analyst.getByText("The server found no problems with this draft.").waitFor();
    from = answers.length;
    await button(analyst, "Add AI summary (draft)").click();
    assert.deepEqual((await checked(true, from)).body.issues, []);
    await analyst.getByText("The server found no problems with this draft.").waitFor();
  });

  await part("PC-03: an analyst removes, adds back, disconnects and connects blocks; each refusal is shown on its block", async () => {
    const review = block(analyst, "Review");
    const summary = block(analyst, "AI summary (draft)");
    const lastCheck = (test, from) => answered((item) => item.path === "/api/logic/validate" && test(item.sent), from);
    // Removing a required block: the server's refusal is shown on that block's empty row.
    let from = answers.length;
    await button(review, "Remove Review").click();
    const missing = await lastCheck((sent) => !sent.nodes.some((node) => node.id === "review"), from);
    assert.ok(missing.body.issues.some((issue) => issue.code === "type_block_missing"));
    await review.getByText("This draft has no Review block.").waitFor();
    await review
      .getByText("This ticket review has no Review block. Every ticket review needs one. Add the Review block and connect it.")
      .waitFor();
    assert.equal(
      await analyst.locator("#type-general-problem-list").getByText(/has no Review block/).count(),
      0,
    );
    // Adding it back restores the type's own connections, and the draft fits again.
    from = answers.length;
    await button(review, "Add Review").click();
    assert.deepEqual(
      (await lastCheck((sent) => sent.nodes.some((node) => node.id === "review"), from)).body.issues,
      [],
    );
    await analyst.getByText("The server found no problems with this draft.").waitFor();
    // Disconnecting the reviewer's approval from the saved result is refused on the Review block.
    const leads = review.getByRole("group", { name: "Connections from Review" });
    await leads.getByText("on approval").waitFor();
    from = answers.length;
    await button(leads, "Remove connection to Publish result").click();
    const cut = await lastCheck((sent) => !sent.edges.some((edge) => edge.source === "review"), from);
    const cutIssue = cut.body.issues.find((issue) => issue.node_id === "review");
    assert.ok(cutIssue, JSON.stringify(cut.body.issues));
    await review.getByText(cutIssue.message).waitFor();
    await leads.getByText("Not connected to another block.").waitFor();
    // Connecting it again by the way a review leads out clears the refusal.
    from = answers.length;
    await leads.getByRole("combobox", { name: "Connect Review to" }).selectOption({ label: "Publish result" });
    await button(leads, "Connect").click();
    assert.deepEqual(
      (await lastCheck((sent) => sent.edges.some((edge) => edge.source === "review" && edge.port === "approved"), from)).body.issues,
      [],
    );
    await analyst.getByText("The server found no problems with this draft.").waitFor();
    // Connecting the AI draft straight to the saved result is refused on the AI draft's block.
    const draftLeads = summary.getByRole("group", { name: "Connections from AI summary (draft)" });
    from = answers.length;
    await draftLeads.getByRole("combobox", { name: "Connect AI summary (draft) to" }).selectOption({ label: "Publish result" });
    await button(draftLeads, "Connect").click();
    const wired = await lastCheck(
      (sent) => sent.edges.some((edge) => edge.source === "summary" && edge.target === "publish"),
      from,
    );
    const wiredIssue = wired.body.issues.find((issue) => issue.node_id === "summary");
    assert.ok(wiredIssue, JSON.stringify(wired.body.issues));
    await summary.getByText(wiredIssue.message).waitFor();
    // The draft is not saved with the refusal: removing the connection makes it fit again.
    from = answers.length;
    await button(draftLeads, "Remove connection to Publish result").click();
    assert.deepEqual(
      (await lastCheck((sent) => !sent.edges.some((edge) => edge.source === "summary" && edge.target === "publish"), from)).body.issues,
      [],
    );
    await analyst.getByText("The server found no problems with this draft.").waitFor();
    // The saved result reading the AI draft's text is refused on the saved result's block.
    const saveRow = block(analyst, "Save result");
    const reads = saveRow.getByRole("group", { name: "Fields Save result reads from other blocks" });
    await reads.locator("summary").click();
    from = answers.length;
    await reads.getByLabel("Save result reads", { exact: true }).selectOption({ label: "Draft a ticket summary · brief" });
    await button(reads, "Read field").click();
    const readsDraft = (sent) =>
      Object.values(sent.nodes.find((node) => node.id === "publish").bindings).some((binding) => binding.source === "summary");
    const authority = await lastCheck(readsDraft, from);
    const authorityIssue = authority.body.issues.find((issue) => issue.code === "draft_authority");
    assert.equal(authorityIssue?.node_id, "publish", JSON.stringify(authority.body.issues));
    await saveRow.getByText(authorityIssue.message).waitFor();
    from = answers.length;
    await button(reads, "Stop reading brief").click();
    assert.deepEqual((await lastCheck((sent) => !readsDraft(sent), from)).body.issues, []);
    await analyst.getByText("The server found no problems with this draft.").waitFor();
  });

  await part("a check is shown only for the draft it was made for, and a save locks the fields", async () => {
    const name = analyst.getByRole("textbox", { name: "Workflow name", exact: true });
    // The answer for the renamed draft is held: until it arrives, the earlier result is not shown.
    const check = holdNext((item) => item.path === "/api/logic/validate" && item.sent?.name === "Ticket desk draft");
    await name.fill("Ticket desk draft");
    await check.seen;
    await analyst.getByText("Checking the draft…").waitFor();
    assert.equal(await analyst.getByText("The server found no problems with this draft.").count(), 0);
    check.release();
    await analyst.getByText("The server found no problems with this draft.").waitFor();
    await name.fill("Ticket desk");
    await analyst.getByText("The server found no problems with this draft.").waitFor();
    // While the save is answered, nothing on the builder can be changed.
    const saving = holdNext((item) => item.method === "PUT" && item.path === "/api/logic/workflows/ticket-desk");
    await button(analyst, "Save draft").click();
    await saving.seen;
    assert.equal(await name.isDisabled(), true);
    assert.equal(await analyst.getByRole("textbox", { name: "Block name" }).first().isDisabled(), true);
    saving.release();
    await analyst.getByText("Draft saved in Studio.").waitFor();
    assert.equal(await name.inputValue(), "Ticket desk");
    assert.equal(await name.isDisabled(), false);
  });

  const cases = analyst.getByRole("region", { name: "Example cases" }).or(
    analyst.locator("section", { has: analyst.getByRole("heading", { name: "Example cases", exact: true }) }),
  );
  const caseGroup = (number) => cases.getByRole("group", { name: `Case ${number}`, exact: true });
  const results = () => analyst.getByRole("region", { name: "Case results" });

  await part("C: while a rehearsal from a closed panel runs, a reopened panel runs, edits and discards nothing", async () => {
    await caseGroup(1).waitFor({ timeout: 30000 });
    const age = () => caseGroup(1).getByRole("textbox", { name: "Age in minutes" });
    await age().fill("81");
    // Held before the Studio has run or saved anything.
    const rehearsal = holdBefore(
      (item) => item.page === analyst.id && item.method === "POST" && item.path === "/api/workflows/ticket-desk/cases/test",
    );
    await button(cases, "Run cases").click();
    await within(rehearsal.seen, 60000, "the rehearsal");
    await goTo(analyst, "Run history");
    await goTo(analyst, "Builder");
    await caseGroup(1).waitFor({ timeout: 30000 });
    assert.equal(await age().inputValue(), "81");
    // One rehearsal at a time: the reopened panel offers nothing that changes the cases.
    const running = cases.getByRole("button", { name: "Running cases…", exact: true });
    await running.waitFor({ timeout: 30000 });
    const controls = {
      run: running,
      add: button(cases, "Add case"),
      discard: button(cases, "Discard case changes"),
      confirm: button(cases, "I have read the summary and it does what I meant"),
      submit: button(cases, "Submit for activation"),
    };
    for (const [name, control] of Object.entries(controls)) {
      assert.equal(await control.count(), 1, `${name} is shown`);
      assert.equal(await control.isDisabled(), true, `${name} is disabled`);
    }
    const fields = cases.locator(".pricing-case input, .pricing-case button[role=combobox], .pricing-case button");
    assert.ok((await fields.count()) > 0);
    for (const field of await fields.all()) assert.equal(await field.isDisabled(), true, "every case field is disabled");
    // The rehearsal now reaches the Studio, which runs and saves it; its answer goes to the
    // closed panel. This one reads the results and shows them, without leaving again.
    const from = answers.length;
    rehearsal.release();
    await answered((item) => item.path === "/api/workflows/ticket-desk/cases/test", from);
    await cases.getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 30000 });
    await results().waitFor({ timeout: 30000 });
    assert.equal(await age().inputValue(), "81");
    assert.equal(await button(cases, "Run cases").isDisabled(), false);
    assert.equal(await age().isDisabled(), false);
    // Put the case back as the rest of the journey expects it.
    await age().fill("0");
  });

  await part("an expectation is required, and its refusal is shown beside the field", async () => {
    await caseGroup(2).waitFor({ timeout: 30000 });
    assert.equal(await cases.getByText("Leave empty to state no expectation.").count(), 0);
    await button(cases, "Add case").click();
    const added = caseGroup(4);
    const expected = added.getByRole("textbox", { name: "Expected queue" });
    assert.equal(await expected.inputValue(), "");
    assert.equal(await expected.getAttribute("aria-required"), "true");
    // The Studio's own refusal, which names the case and the field.
    const words = "Case “case-4” needs expected values for queue.";
    const from = answers.length;
    await button(cases, "Run cases").click();
    const refused = await answered(
      (item) => item.method === "POST" && item.path === "/api/workflows/ticket-desk/cases/test",
      from,
    );
    assert.deepEqual([refused.status, refused.body.code, refused.body.message], [422, "type_invalid_cases", words]);
    // A blank expectation is not sent as a value.
    assert.deepEqual(refused.sent.cases[3].expected, {});
    await added.getByText(words).waitFor({ timeout: 30000 });
    assert.equal(await expected.getAttribute("aria-invalid"), "true");
    // Only the empty field is marked.
    assert.equal(await caseGroup(1).getByText(words).count(), 0);
    await button(added, "Remove case").click();
    await added.waitFor({ state: "detached" });
  });

  await part("an analyst edits a case, runs the rehearsal and reads the server's judgement", async () => {
    await caseGroup(2).waitFor({ timeout: 30000 });
    // A starting case keeps form values, so its request is edited through the type's form.
    const age = caseGroup(2).getByRole("textbox", { name: "Age in minutes" });
    assert.equal(await age.inputValue(), "50");
    await age.fill("70");
    await caseGroup(2).getByRole("combobox", { name: "Severity" }).waitFor();
    await cases.getByText("Cases changed. Run them again to update results.").waitFor();
    // Unrun edits are kept while the analyst looks at another view and comes back.
    await goTo(analyst, "Run history");
    await analyst.getByRole("heading", { name: "Ticket review blocks" }).waitFor({ state: "detached" });
    await goTo(analyst, "Builder");
    await caseGroup(2).waitFor({ timeout: 30000 });
    assert.equal(await caseGroup(2).getByRole("textbox", { name: "Age in minutes" }).inputValue(), "70");
    await cases.getByText("Cases changed. Run them again to update results.").waitFor();
    await button(cases, "Run cases").click();
    const aging = results().getByRole("row", { name: /aging-ticket/ });
    await aging.waitFor({ timeout: 60000 });
    assert.match(await aging.innerText(), /urgent \(expected standard\)/);
    assert.match(await aging.innerText(), /Failed/);
    await aging.getByText("Expected queue to be standard, but it was urgent.").waitFor();
    await cases.getByText("At least three cases must pass.").waitFor();
    // A space can be typed inside an expectation; values are trimmed only when sent.
    const expected = caseGroup(2).getByRole("textbox", { name: "Expected queue" });
    await expected.fill("");
    await expected.pressSequentially("very urgent");
    assert.equal(await expected.inputValue(), "very urgent");
    // The expectation is corrected; the server then passes every case.
    await expected.fill(" urgent ");
    await button(cases, "Run cases").click();
    await cases.getByRole("status").getByText("Cases ran: 3 of 3 passed.").waitFor({ timeout: 60000 });
    await results().getByRole("row", { name: /aging-ticket/ }).getByText("Passed").waitFor({ timeout: 60000 });
    assert.equal(await results().getByText("Failed").count(), 0);
    const summary = analyst.getByRole("region", { name: "Plain-language summary" });
    await summary.getByRole("heading", { name: "Ticket desk" }).waitFor();
    await summary.getByText(/Draft a ticket summary \(draft\)/).first().waitFor();
    await summary.getByText("Written by code from the workflow definition. No model wrote it.").waitFor();
  });

  await part("submitting is offered only once the server says the draft is ready", async () => {
    await cases.getByText("Read and confirm the summary for these results.").waitFor();
    assert.equal(await button(cases, "Submit for activation").isDisabled(), true);
  });

  /** Runs the cases again elsewhere, with one renamed, as another window of the analyst would. */
  const rerunElsewhere = async (from, to) => {
    const held = await studio("analyst", "GET", "/api/workflows/ticket-desk/cases?revision=2");
    const renamed = held.body.cases.map((item) => (item.name === from ? { ...item, name: to } : item));
    const rerun = await studio(
      "analyst",
      "POST",
      "/api/workflows/ticket-desk/cases/test",
      JSON.stringify({ revision: 2, cases: renamed }),
    );
    assert.equal(rerun.status, 200, JSON.stringify(rerun.body));
  };

  await part("a confirmation refused because the results changed reloads them", async () => {
    await rerunElsewhere("disputed-ticket", "disputed-ticket-b");
    await button(cases, "I have read the summary and it does what I meant").click();
    await cases
      .getByRole("alert")
      .getByText("The case results changed. Read them again before confirming.")
      .waitFor({ timeout: 30000 });
    await results().getByRole("row", { name: /disputed-ticket-b/ }).waitFor({ timeout: 30000 });
    assert.equal(
      await button(cases, "I have read the summary and it does what I meant").isDisabled(),
      false,
    );
  });

  await part("an analyst confirms the summary and submits the draft", async () => {
    await button(cases, "I have read the summary and it does what I meant").click();
    await cases.getByText(/^Summary confirmed by analyst at /).waitFor({ timeout: 30000 });
    await cases.getByRole("status").getByText("Summary confirmed.").waitFor();
    await cases.getByText("Ready to submit for activation.").waitFor();
    // Elsewhere, the cases are run again with one renamed, so the confirmed summary no longer
    // matches the results. The screen still shows the draft as ready; the gate refuses it.
    const held = await studio("analyst", "GET", "/api/workflows/ticket-desk/cases?revision=2");
    const renamed = held.body.cases.map((item) =>
      item.name === "new-ticket" ? { ...item, name: "fresh-ticket" } : item,
    );
    const rerun = await studio(
      "analyst",
      "POST",
      "/api/workflows/ticket-desk/cases/test",
      JSON.stringify({ revision: 2, cases: renamed }),
    );
    assert.equal(rerun.status, 200, JSON.stringify(rerun.body));
    assert.equal(rerun.body.ready, false);
    assert.equal(await button(cases, "Submit for activation").isDisabled(), false);
    await button(cases, "Submit for activation").click();
    await cases
      .getByRole("alert")
      .getByText(
        "This workflow cannot be submitted yet. Read and confirm the summary for these results.",
      )
      .waitFor({ timeout: 30000 });
    // The panel reads the server's state again, so the new results can be confirmed.
    await results().getByRole("row", { name: /fresh-ticket/ }).waitFor({ timeout: 30000 });
    assert.equal(await button(cases, "Submit for activation").isDisabled(), true);
    await button(cases, "I have read the summary and it does what I meant").click();
    await cases.getByText("Ready to submit for activation.").waitFor({ timeout: 30000 });
    // The submission's answer is held while the analyst asks for another draft.
    const submitting = holdNext((item) => item.method === "POST" && item.path === "/api/workflows/ticket-desk/publish");
    await button(cases, "Submit for activation").click();
    await submitting.seen;
    await analyst.evaluate(() => {
      window.location.hash = "#/workflows/ticket-broken";
    });
    // The other draft waits for the submission, and its answer is not shown there.
    submitting.release();
    await analyst.getByRole("heading", { name: "Ticket desk without review", level: 1 }).waitFor({ timeout: 30000 });
    await typeHeading(analyst).waitFor();
    await analyst.waitForTimeout(500);
    assert.equal(await analyst.getByText("Version 1 submitted for activation.").count(), 0);
    assert.equal(await analyst.getByRole("heading", { name: "Release for activation" }).count(), 0);
    // Back on the submitted draft, its version is there.
    await analyst.evaluate(() => {
      window.location.hash = "#/workflows/ticket-desk";
    });
    await analyst.getByRole("heading", { name: "Release for activation" }).waitFor({ timeout: 30000 });
  });

  const release = (page) =>
    page.locator("section", {
      has: page.getByRole("heading", { name: "Release for activation", exact: true }),
    });

  await part("the analyst who submitted is told why they cannot activate", async () => {
    const panel = release(analyst);
    await panel.getByText("Submitted, waiting for activation").waitFor({ timeout: 30000 });
    await panel
      .getByText(
        "Your role cannot activate versions. A release owner activates this version after reading its evidence.",
      )
      .waitFor();
    assert.equal(await button(panel, "Activate").count(), 0);
  });

  const releaseOwner = await signIn("release-owner");
  await part("a release owner reads the stored evidence and activates the version", async () => {
    await releaseOwner.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = release(releaseOwner);
    await panel.waitFor({ timeout: 30000 });
    const evidence = panel.getByRole("region", { name: "Case results" });
    await evidence.getByRole("row", { name: /aging-ticket/ }).getByText("Passed").waitFor({ timeout: 30000 });
    await panel.getByText(/^Evidence recorded at .* for draft revision 2\. Summary confirmed by analyst at /).waitFor();
    await panel.getByText(/reads severity, queue through the scripted-model connection/).first().waitFor();
    await button(panel, "Activate").click();
    await panel.getByText("Active", { exact: true }).first().waitFor({ timeout: 30000 });
    assert.equal(await button(panel, "Activate").count(), 0);
  });

  // The first request the requester sends reaches the Studio, but its answer is lost.
  let dropRequest = true;
  const requester = await signIn("requester", (method, path, status) => {
    if (method === "POST" && /^\/api\/releases\/[^/]+\/requests$/.test(path) && status === 202 && dropRequest) {
      dropRequest = false;
      return true;
    }
    return false;
  });
  const requestPanel = () =>
    requester.locator("section", {
      has: requester.getByRole("heading", { name: "Ticket review request", exact: true }),
    });
  let runId = "";

  await part("a requester's value the form does not allow is refused in plain words", async () => {
    await requester.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = requestPanel();
    await panel.waitFor({ timeout: 30000 });
    const age = panel.getByRole("textbox", { name: "Age in minutes" });
    assert.equal(await age.inputValue(), "10");
    await panel.getByRole("combobox", { name: "Severity" }).waitFor();
    await panel.getByRole("textbox", { name: "Contract tier" }).waitFor();
    await button(panel, "Submit ticket review request").waitFor();
    await age.fill("twelve");
    await button(panel, "Submit ticket review request").click();
    await panel.getByRole("alert").getByText("Use values allowed by the request form.").waitFor({ timeout: 30000 });
    // As for any definite refusal, a new request is started from the refused values.
    assert.equal(await button(panel, "Retry same request").count(), 0);
    await button(panel, "Start a new request").click();
    assert.equal(await age.inputValue(), "twelve");
    assert.equal(await age.isEditable(), true);
  });

  await part("the active version is looked up again when a request is submitted", async () => {
    const panel = requestPanel();
    await panel.getByRole("textbox", { name: "Age in minutes" }).fill("12");
    // After the form opened, the release owner suspends the active version elsewhere.
    const listed = await studio("release-owner", "GET", "/api/releases");
    const version = listed.body.find((item) => item.workflow_id === "ticket-desk");
    const base = `/api/releases/${version.id}`;
    assert.equal((await studio("release-owner", "POST", `${base}/quarantine`, "{}")).status, 200);
    const before = answers.length;
    await button(panel, "Submit ticket review request").click();
    await panel
      .getByRole("alert")
      .getByText("No version is active, so nothing was submitted.")
      .waitFor({ timeout: 30000 });
    assert.equal(
      answers.slice(before).filter((item) => item.method === "POST" && /\/requests$/.test(item.path)).length,
      0,
      "nothing was sent",
    );
    // The version is restored and activated again; the form then offers it.
    assert.equal((await studio("release-owner", "POST", `${base}/restore`, "{}")).status, 200);
    assert.equal((await studio("release-owner", "POST", `${base}/activate`, "{}")).status, 200);
    await goTo(requester, "Run history");
    await goTo(requester, "Builder");
    await button(requestPanel(), "Submit ticket review request").waitFor({ timeout: 30000 });
    await requestPanel().getByRole("button", { name: "Submit ticket review request", disabled: false }).waitFor({ timeout: 30000 });
  });

  await part("a lost acknowledgement is recovered by retrying the same request", async () => {
    const panel = requestPanel();
    await panel.getByRole("textbox", { name: "Age in minutes" }).fill("12");
    await panel.getByRole("combobox", { name: "Severity" }).click();
    await requester.getByRole("option", { name: "Critical" }).click();
    await button(panel, "Submit ticket review request").click();
    await panel
      .getByText("The request acknowledgement is unavailable. Retry the same request to recover its status.")
      .waitFor({ timeout: 30000 });
    // The prepared request is kept exactly; only a retry is offered.
    assert.equal(await panel.getByRole("textbox", { name: "Age in minutes" }).isDisabled(), true);
    // Leaving the form and coming back keeps the request whose outcome is unknown.
    await goTo(requester, "Run history");
    await requestPanel().waitFor({ state: "detached" });
    await goTo(requester, "Builder");
    await button(requestPanel(), "Retry same request").waitFor({ timeout: 30000 });
    const kept = requestPanel().getByRole("textbox", { name: "Age in minutes" });
    assert.equal(await kept.inputValue(), "12");
    assert.equal(await kept.isDisabled(), true);
    assert.equal(await button(requestPanel(), "Submit ticket review request").count(), 0);
    assert.equal(await button(requestPanel(), "Start a new request").count(), 0);
    await requestPanel()
      .getByText("The request acknowledgement is unavailable. Retry the same request to recover its status.")
      .waitFor();
    await button(requestPanel(), "Retry same request").click();
    const status = requester.getByRole("region", { name: "Ticket review request status" });
    await status.waitFor({ timeout: 30000 });
    runId = (await status.getByText(/^Run run_/).innerText()).replace(/^Run /, "");
    await status.getByRole("heading", { name: "Awaiting review" }).waitFor({ timeout: 30000 });
    // The button that was pressed is gone, so focus moves to the request's status.
    assert.equal(
      await requester.evaluate(() => document.activeElement?.getAttribute("id")),
      "type-request-status-ticket-review",
    );
    // The deadline names the day as well when it falls on another day in UTC.
    await status.getByText(/^A reviewer must decide by .* UTC( on .+)?\.$/).waitFor({ timeout: 30000 });
    // Both sends carried the identical request, key included.
    const sends = answers.filter(
      (item) => item.role === "requester" && item.method === "POST" && /\/requests$/.test(item.path) && item.status === 202,
    );
    assert.equal(sends.length, 2);
    assert.deepEqual(sends[1].sent, sends[0].sent);
    assert.equal(sends[1].sent.idempotency_key, sends[0].sent.idempotency_key);
    assert.deepEqual(sends[0].sent.form, { age_minutes: "12", severity: "critical", contract_tier: "standard" });
    // The retry answered with the run the lost request had started: there is only one.
    const runs = await studio("requester", "GET", "/api/runs");
    assert.deepEqual(
      runs.body.filter((item) => item.workflow_name === "Ticket desk").map((item) => item.id),
      [runId],
    );
  });

  await part("after a definite refusal the request is corrected and sent with a new key", async () => {
    const status = requester.getByRole("region", { name: "Ticket review request status" });
    const opened = answers.length;
    const versionsRead = (item) =>
      item.role === "requester" && item.method === "GET" &&
      item.path === "/api/workflows/ticket-desk/current-release";
    await button(status, "Start a new request").click();
    // Starting anew looks the active version up once; that read is let through.
    await answered(versionsRead, opened);
    const panel = requestPanel();
    await panel.getByRole("textbox", { name: "Age in minutes" }).fill("20");
    // The active version is looked up when the request is sent; it is suspended just after.
    const lookup = holdNext(versionsRead);
    const from = answers.length;
    await button(panel, "Submit ticket review request").click();
    await lookup.seen;
    const listed = await studio("release-owner", "GET", "/api/releases");
    const version = listed.body.find((item) => item.workflow_id === "ticket-desk");
    const base = `/api/releases/${version.id}`;
    assert.equal((await studio("release-owner", "POST", `${base}/quarantine`, "{}")).status, 200);
    lookup.release();
    await panel
      .getByRole("alert")
      .getByText(
        "This version is no longer active, so nothing was submitted. Start a new request to use the active version.",
      )
      .waitFor({ timeout: 30000 });
    const refused = answers.slice(from).find((item) => item.method === "POST" && /\/requests$/.test(item.path));
    assert.equal(refused.status, 409);
    // A refused request is not sent again under its key: only a new request is offered.
    assert.equal(await button(panel, "Retry same request").count(), 0);
    assert.equal(await panel.getByRole("textbox", { name: "Age in minutes" }).isDisabled(), true);
    assert.equal((await studio("release-owner", "POST", `${base}/restore`, "{}")).status, 200);
    assert.equal((await studio("release-owner", "POST", `${base}/activate`, "{}")).status, 200);
    await button(panel, "Start a new request").click();
    const age = panel.getByRole("textbox", { name: "Age in minutes" });
    assert.equal(await age.inputValue(), "20", "the values are kept to be corrected");
    await age.fill("21");
    const next = answers.length;
    await button(panel, "Submit ticket review request").click();
    await requester.getByRole("region", { name: "Ticket review request status" }).getByRole("heading", { name: /Awaiting review|Queued|Running checks/ }).waitFor({ timeout: 30000 });
    const accepted = answers.slice(next).find((item) => item.method === "POST" && /\/requests$/.test(item.path));
    assert.equal(accepted.status, 202);
    assert.notEqual(accepted.sent.idempotency_key, refused.sent.idempotency_key);
    assert.equal(accepted.sent.form.age_minutes, "21");
  });

  /**
   * On a fresh requester page: sends a request whose answer is held, leaves the form for
   * another view and comes back while the answer is still held.
   */
  const inFlightOnReturn = async (age) => {
    const page = await signIn("requester");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = () =>
      page.locator("section", { has: page.getByRole("heading", { name: "Ticket review request", exact: true }) });
    await button(panel(), "Submit ticket review request").waitFor({ timeout: 30000 });
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill(age);
    const held = holdNext(
      (item) => item.role === "requester" && item.method === "POST" && /\/requests$/.test(item.path) && item.sent.form.age_minutes === age,
    );
    const from = answers.length;
    await button(panel(), "Submit ticket review request").click();
    await held.seen;
    await goTo(page, "Run history");
    await panel().waitFor({ state: "detached" });
    await goTo(page, "Builder");
    await panel().getByText("Submitting the request for review…").waitFor({ timeout: 30000 });
    // While it is in flight, no fresh request is offered and the values stay as sent.
    assert.equal(await button(panel(), "Submit ticket review request").count(), 0);
    for (const control of await panel().getByRole("button", { name: "Retry same request" }).all())
      assert.equal(await control.isDisabled(), true);
    assert.equal(await panel().getByRole("textbox", { name: "Age in minutes" }).inputValue(), age);
    assert.equal(await panel().getByRole("textbox", { name: "Age in minutes" }).isDisabled(), true);
    const sends = () =>
      answers.slice(from).filter((item) => item.method === "POST" && /\/requests$/.test(item.path));
    return { page, panel, held, sends };
  };

  await part("a typed request still in flight on return: answered unknown, then retried", async () => {
    const flight = await inFlightOnReturn("31");
    // Rewritten here: the Studio recorded the request, and its answer is lost on the way.
    flight.held.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await flight
      .panel()
      .getByText("The request acknowledgement is unavailable. Retry the same request to recover its status.")
      .waitFor({ timeout: 30000 });
    assert.equal(await button(flight.panel(), "Retry same request").isDisabled(), false);
    await button(flight.panel(), "Retry same request").click();
    await flight.page
      .getByRole("region", { name: "Ticket review request status" })
      .waitFor({ timeout: 30000 });
    const [first, second] = flight.sends();
    assert.equal(flight.sends().length, 2);
    assert.deepEqual(second.sent, first.sent);
    assert.equal(second.body.id, first.original.id, "the retry answered with the run first started");
    await flight.page.context().close();
  });

  await part("PC-03: a reload keeps an unanswered typed request; its retry sends the same key and finds the one run", async () => {
    const flight = await inFlightOnReturn("33");
    // The Studio recorded the request, and its answer is lost on the way.
    flight.held.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await flight
      .panel()
      .getByText("The request acknowledgement is unavailable. Retry the same request to recover its status.")
      .waitFor({ timeout: 30000 });
    const kept = await flight.page.evaluate(() => sessionStorage.getItem("workflow-studio.unanswered-requests.v1"));
    assert.ok(kept && kept.includes(flight.sends()[0].sent.idempotency_key), "the request's key is kept for a reload");
    // The page is reloaded. Leaving it is asked about, because work is held; the person leaves.
    flight.page.once("dialog", (dialog) => void dialog.accept());
    await flight.page.reload();
    const panel = flight.panel();
    await button(panel, "Retry same request").waitFor({ timeout: 30000 });
    await panel
      .getByText("This request was sent before the page was reloaded, and its answer was not seen. Retry the same request to recover its status, or check Run history.")
      .waitFor();
    assert.equal(await panel.getByRole("textbox", { name: "Age in minutes" }).inputValue(), "33");
    assert.equal(await panel.getByRole("textbox", { name: "Age in minutes" }).isDisabled(), true);
    assert.equal(await button(panel, "Submit ticket review request").count(), 0);
    await button(panel, "Stop waiting for this request").waitFor();
    await button(panel, "Retry same request").click();
    await flight.page.getByRole("region", { name: "Ticket review request status" }).waitFor({ timeout: 30000 });
    const [first, second] = flight.sends();
    assert.equal(flight.sends().length, 2);
    assert.deepEqual(second.sent, first.sent);
    assert.equal(second.body.id, first.original.id, "the retry answered with the run first started");
    // Once answered, nothing is kept for a reload.
    assert.equal(
      await flight.page.evaluate(() => sessionStorage.getItem("workflow-studio.unanswered-requests.v1")),
      null,
    );
    await flight.page.context().close();
  });

  await part("stopping after a lost answer recovers an already accepted request", async () => {
    const flight = await inFlightOnReturn("34");
    flight.held.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    const panel = flight.panel();
    await button(panel, "Stop waiting for this request").waitFor({ timeout: 30000 });
    await panel
      .getByText("Check whether Studio recorded this request. To start over, wait for Studio to confirm it has closed this key.")
      .waitFor();
    const before = flight.sends().length;
    const observed = answers.length;
    await button(panel, "Stop waiting for this request").click();
    await flight.page.getByRole("region", { name: "Ticket review request status" }).waitFor();
    const giveUp = answers.slice(observed).find((item) => item.path === "/api/submissions/by-key/give-up");
    assert.deepEqual(giveUp.sent, { key: flight.sends()[0].sent.idempotency_key });
    assert.equal(giveUp.body.run_id, flight.sends()[0].original.id);
    assert.equal(await button(panel, "Submit ticket review request").count(), 0);
    assert.equal(flight.sends().length, before);
    assert.equal(
      await flight.page.evaluate(() => sessionStorage.getItem("workflow-studio.unanswered-requests.v1")),
      null,
    );
    await flight.page.context().close();
  });

  await part("a typed request still in flight on return: accepted", async () => {
    const flight = await inFlightOnReturn("32");
    flight.held.release();
    await flight.page
      .getByRole("region", { name: "Ticket review request status" })
      .waitFor({ timeout: 30000 });
    assert.equal(flight.sends().length, 1);
    await flight.page.context().close();
  });

  await part("a typed request still in flight on return: refused", async () => {
    // Values the form does not allow: the Studio refuses them before storing anything.
    const flight = await inFlightOnReturn("not-a-number");
    flight.held.release();
    await flight.panel().getByRole("alert").getByText("Use values allowed by the request form.").waitFor({ timeout: 30000 });
    assert.equal(flight.sends().length, 1);
    assert.equal(flight.sends()[0].status, 422);
    assert.equal(await button(flight.panel(), "Retry same request").count(), 0);
    await flight.page.context().close();
  });

  await part("an answer whose refusal cannot be read is retried with the same request", async () => {
    const page = await signIn("requester");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = page.locator("section", {
      has: page.getByRole("heading", { name: "Ticket review request", exact: true }),
    });
    await button(panel, "Submit ticket review request").waitFor({ timeout: 30000 });
    await panel.getByRole("textbox", { name: "Age in minutes" }).fill("41");
    const sent = (item) => item.method === "POST" && /\/requests$/.test(item.path) && item.sent.form.age_minutes === "41";
    // Rewritten here: the Studio recorded the request, and a 409 naming no refusal came back.
    const unreadable = holdNext(sent);
    await button(panel, "Submit ticket review request").click();
    await unreadable.seen;
    unreadable.release(() => ({ status: 409, body: "Conflict" }));
    await panel
      .getByText("The request acknowledgement is unavailable. Retry the same request to recover its status.")
      .waitFor({ timeout: 30000 });
    assert.equal(await button(panel, "Start a new request").count(), 0);
    await button(panel, "Retry same request").click();
    await page.getByRole("region", { name: "Ticket review request status" }).waitFor({ timeout: 30000 });
    const sends = answers.filter(sent);
    assert.equal(sends.length, 2);
    assert.deepEqual(sends[1].sent, sends[0].sent);
    await page.context().close();
  });

  await part("a restored request whose retry is refused stays the same request", async () => {
    const page = await signIn("requester");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = () =>
      page.locator("section", { has: page.getByRole("heading", { name: "Ticket review request", exact: true }) });
    await button(panel(), "Submit ticket review request").waitFor({ timeout: 30000 });
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("73");
    const sent = (item) => item.method === "POST" && /\/requests$/.test(item.path) && item.sent.form.age_minutes === "73";
    // Rewritten here: the first answer is lost, and the retry is refused.
    const lostAnswer = holdNext(sent);
    await button(panel(), "Submit ticket review request").click();
    const original = await lostAnswer.seen;
    lostAnswer.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await button(panel(), "Retry same request").waitFor({ timeout: 30000 });
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await button(panel(), "Retry same request").waitFor({ timeout: 30000 });
    const refusedRetry = holdNext(sent);
    await button(panel(), "Retry same request").click();
    const retried = await refusedRetry.seen;
    // The restored request is the same request: same values, same key.
    assert.deepEqual(retried.sent, original.sent);
    assert.equal(retried.sent.idempotency_key, original.sent.idempotency_key);
    refusedRetry.release(() => ({
      status: 409,
      body: { code: "rule_unapproved", message: "A rule this workflow uses is not approved." },
    }));
    await panel().getByRole("alert").getByText("A rule this workflow uses is not approved.").waitFor({ timeout: 30000 });
    // The first send may have been accepted, so the refusal of its retry settles nothing.
    assert.equal(await button(panel(), "Start a new request").count(), 0);
    await button(panel(), "Retry same request").waitFor();
    const age = panel().getByRole("textbox", { name: "Age in minutes" });
    assert.equal(await age.inputValue(), "73");
    assert.equal(await age.isDisabled(), true);
    await page.context().close();
  });

  const reviewer = await signIn("reviewer");
  await part("a reviewer sees the AI draft labelled as a draft and approves", async () => {
    const waiting = await studio("requester", "GET", `/api/runs/${runId}`);
    const reviewId = waiting.body.approval.review_id;
    await reviewer.goto(`${origin}/#/reviews/${reviewId}`);
    const packet = reviewer.getByRole("article", { name: "Selected review packet" });
    await packet.waitFor({ timeout: 30000 });
    const proposal = packet.locator("section.review-proposal");
    const draft = proposal.locator(".result-field", { hasText: "ai_summary" });
    await draft.getByText("AI draft", { exact: true }).waitFor({ timeout: 30000 });
    await draft.getByText("Synthetic draft. Check the ticket before acting on it.").waitFor();
    await packet.getByLabel("Decision reason").fill("Checked against the synthetic ticket.");
    await button(packet, "Approve packet").click();
    await reviewer.getByText("Approval recorded").first().waitFor({ timeout: 30000 });
  });

  await part("run details show the route, the decision and the saved result, and the draft as unsaved", async () => {
    await requester.goto(`${origin}/#/runs/${runId}`);
    const details = requester.getByRole("region", { name: "Ticket review step history" });
    await details.waitFor({ timeout: 30000 });
    await details.locator('[data-pricing-step="review"]').getByText("Approved", { exact: true }).waitFor({ timeout: 30000 });
    await details.getByText("Checked against the synthetic ticket.").waitFor();
    // PC-03: the rule's step shows what it recommended, as its receipt holds it.
    const run = await studio("requester", "GET", `/api/runs/${runId}`);
    const receipt = await studio(
      "requester",
      "GET",
      `/api/runs/${runId}/evidence/${run.body.receipts.calculate}`,
    );
    assert.equal(receipt.status, 200, JSON.stringify(receipt.body));
    const recommended = details.locator('[data-step-recommendation="calculate"]');
    await recommended.waitFor({ timeout: 30000 });
    assert.deepEqual(
      await recommended.locator(":scope > div").evaluateAll((rows) =>
        rows.map((row) => [row.querySelector("dt").innerText.trim(), row.querySelector("dd").innerText.trim()]),
      ),
      Object.entries(receipt.body.payload).map(([name, value]) => [
        name === "queue" ? "Queue" : name,
        typeof value === "string" ? value : JSON.stringify(value),
      ]),
    );
    const saved = details.getByRole("region", { name: "Saved result" });
    await saved.getByText("queue", { exact: true }).waitFor();
    await saved.getByText("urgent", { exact: true }).waitFor();
    const draft = details.locator(".result-field", { hasText: "AI summary (draft)" });
    await draft.getByText("AI draft", { exact: true }).waitFor();
    await draft
      .getByText("Written by AI and shown for the review. It was left out of the saved result.")
      .waitFor();
  });

  // Hand-written: the ticket review type has no read rule of its own, so the refusal a type's
  // read rule gives is written here, for one read each.
  const refuseOnce = (role, test, status = 403, code = "permission_denied") =>
    instead.push({
      used: false,
      test: (item) => item.role === role && item.method === "GET" && test(item.path),
      answer: {
        status,
        body: { code, message: "This fixture identity does not have current permission." },
      },
    });
  const cannotOpen = (thing) => `${thing} could not be opened with the current workspace and identity.`;

  await part("a run's details the type's rule refuses show the plain unavailable state", async () => {
    await requester.context().close();
    const page = await signIn("requester");
    const run = await studio("requester", "GET", `/api/runs/${runId}`);
    refuseOnce("requester", (path) => path === `/api/releases/${run.body.release_id}/contract`);
    await page.goto(`${origin}/#/runs/${runId}`);
    await page.getByText(cannotOpen("This run's details")).waitFor({ timeout: 30000 });
    assert.equal(await page.getByRole("region", { name: "Ticket review step history" }).count(), 0);
    await page.context().close();
  });

  await part("a request status the type's rule refuses shows the plain unavailable state", async () => {
    const page = await signIn("requester");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = page.locator("section", {
      has: page.getByRole("heading", { name: "Ticket review request", exact: true }),
    });
    await button(panel, "Submit ticket review request").waitFor({ timeout: 30000 });
    refuseOnce("requester", (path) => /^\/api\/runs\/run_[a-z0-9]+$/.test(path));
    await button(panel, "Submit ticket review request").click();
    await page.getByText(cannotOpen("This request's status")).waitFor({ timeout: 30000 });
    assert.equal(
      await page.getByText("Status could not be refreshed. Your submitted run remains available in Run history.").count(),
      0,
    );
    // A refresh that is answered clears the refusal and shows the status again.
    await button(page, "Refresh status").click();
    await page.getByText(cannotOpen("This request's status")).waitFor({ state: "detached", timeout: 30000 });
    await page
      .getByRole("region", { name: "Ticket review request status" })
      .getByRole("heading", { name: /Awaiting review|Queued|Running checks/ })
      .waitFor({ timeout: 30000 });
    await page.context().close();
  });

  await part("evidence and cases the type's rule refuses show the plain unavailable state", async () => {
    const owner = await signIn("release-owner");
    refuseOnce("release-owner", (path) => /^\/api\/releases\/rel_[a-z0-9]+\/evidence$/.test(path));
    await owner.goto(`${origin}/#/workflows/ticket-desk`);
    await owner.getByText(cannotOpen("The case evidence for this version")).waitFor({ timeout: 30000 });
    assert.equal(await owner.getByText(/could not be loaded/).count(), 0);
    await owner.context().close();
    const page = await signIn("analyst");
    refuseOnce("analyst", (path) => path === "/api/workflows/ticket-desk/cases", 404, "unavailable");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await page.getByText(cannotOpen("These cases")).waitFor({ timeout: 30000 });
    await page.context().close();
  });

  const typeList = (role) => (item) =>
    item.role === role && item.method === "GET" && item.path === "/api/workflow-types";
  const withoutTicket = (answer) => ({
    body: answer.body.filter((item) => item.id !== "ticket-review"),
  });

  await part("only the latest read of the offered types counts", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await typeHeading(page).waitFor({ timeout: 30000 });
    // An earlier read is held back; a later one answers first.
    const earlier = holdNext(typeList("analyst"));
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await earlier.seen;
    const from = answers.length;
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await answered(typeList("analyst"), from);
    await typeHeading(page).waitFor();
    // The earlier answer arrives last and, rewritten here to leave the ticket review out, would
    // make the draft unavailable if it were used.
    const after = answers.length;
    earlier.release(withoutTicket);
    await answered(typeList("analyst"), after);
    await page.waitForTimeout(1000);
    assert.equal(await typeHeading(page).count(), 1);
    assert.equal(await page.getByRole("heading", { name: "Workflow type unavailable" }).count(), 0);
    await page.context().close();
  });

  await part("a pinned draft whose type is not offered or cannot be read cannot be edited", async () => {
    const page = await signIn("analyst");
    // Rewritten here: this Studio no longer offers the ticket review.
    const missing = holdNext(typeList("analyst"));
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await missing.seen;
    missing.release(withoutTicket);
    await page.getByRole("heading", { name: "Workflow type unavailable" }).waitFor({ timeout: 30000 });
    await page
      .getByText("This workflow's type is not offered here, so it cannot be edited.")
      .waitFor();
    assert.equal(await button(page, "Save draft").count(), 0);
    assert.equal(await button(page, "Publish version").count(), 0);
    assert.equal(await page.getByRole("complementary", { name: "Step library" }).count(), 0);
    assert.equal(await typeHeading(page).count(), 0);
    // Rewritten here: the read fails, which is told apart from a type that is not offered.
    const failing = holdNext(typeList("analyst"));
    await button(page, "Try again").click();
    await failing.seen;
    failing.release(() => ({
      status: 503,
      body: { code: "service_unavailable", message: "Studio is unavailable." },
    }));
    await page
      .getByText("The workflow types could not be read, so this workflow cannot be opened yet.")
      .waitFor({ timeout: 30000 });
    await button(page, "Try again").click();
    await typeHeading(page).waitFor({ timeout: 30000 });
    await page.context().close();
  });

  await part("a record read for an older list does not reopen a withdrawn type", async () => {
    const page = await signIn("analyst");
    const record = holdNext(
      (item) => item.role === "analyst" && item.path === "/api/workflow-types/ticket-review",
    );
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await record.seen;
    // Rewritten here: a newer read of the list no longer offers the ticket review.
    const newer = holdNext(typeList("analyst"));
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await newer.seen;
    newer.release(withoutTicket);
    await page.getByRole("heading", { name: "Workflow type unavailable" }).waitFor({ timeout: 30000 });
    // The older read's record now arrives; the type stays withdrawn.
    const from = answers.length;
    record.release();
    await answered((item) => item.path === "/api/workflow-types/ticket-review", from);
    await page.waitForTimeout(1000);
    assert.equal(await typeHeading(page).count(), 0);
    await page.getByRole("heading", { name: "Workflow type unavailable" }).waitFor();
    await page.context().close();
  });

  await part("after a change of identity the previous person's types are not used", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await typeHeading(page).waitFor({ timeout: 30000 });
    const opening = page.getByText("Opening the workflow type…");
    const analystOnly = async () => {
      // The reviewer may not build or request it: the analyst's builder is not shown.
      assert.equal(await typeHeading(page).count(), 0);
      assert.equal(await page.getByRole("region", { name: "Example cases" }).count(), 0);
      assert.equal(await button(page, "Save draft").count(), 0);
      assert.equal(await page.getByRole("heading", { name: "Workflow type unavailable" }).count(), 0);
    };
    // The reviewer's types are read as the reloaded page starts, and again when the draft is
    // opened. The second read supersedes the first, so the draft waits on the second. Both are
    // held, so the reviewer has no types until the test releases one.
    const superseded = holdNext(typeList("reviewer"));
    const awaited = holdNext(typeList("reviewer"));
    const startedAt = requestLog.length;
    await button(page, "Switch fixture identity").click();
    const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
    await dialog.getByLabel("Fixture access code").fill("synthetic-reviewer-switch");
    await button(dialog, "Use fixture identity").click();
    await dialog.waitFor({ state: "hidden", timeout: 30000 });
    await superseded.seen;
    await page.locator(".identity-label").getByText("reviewer", { exact: true }).waitFor({ timeout: 30000 });
    await page.evaluate(() => {
      window.location.hash = "#/workflows/ticket-desk";
    });
    // The read the draft waits on has been made and is held. Until it answers, the draft waits
    // rather than using the analyst's types.
    await awaited.seen;
    await opening.waitFor({ timeout: 30000 });
    await analystOnly();
    // The reviewer's own types answer, and the draft's type record is read for the reviewer.
    const released = answers.length;
    awaited.release();
    const record = await answered(
      (item) => item.role === "reviewer" && item.path === "/api/workflow-types/ticket-review",
      released,
    );
    assert.equal(record.status, 200);
    await opening.waitFor({ state: "detached", timeout: 30000 });
    await analystOnly();
    // The superseded read answers last. The test rewrites it to leave the ticket review out, so
    // the draft would become unavailable if the page used it. It is checked once the page has
    // received the answer and drawn two frames.
    const late = answers.length;
    const delivered = page.waitForEvent(
      "requestfinished",
      (request) => new URL(request.url()).pathname === "/api/workflow-types",
    );
    superseded.release(withoutTicket);
    await answered(typeList("reviewer"), late);
    await delivered;
    await page.evaluate(
      () => new Promise((resolve) => requestAnimationFrame(() => requestAnimationFrame(resolve))),
    );
    assert.equal(await opening.count(), 0);
    await analystOnly();
    // After the reload, every type read was the reviewer's, and the analyst's session made none.
    const log = requestLog.slice(startedAt).filter((entry) => entry.page === page.id);
    const reloadAt = log.findIndex((entry) => entry.navigation);
    assert.ok(reloadAt >= 0, "the page reloaded after the switch");
    const typeReads = log
      .slice(reloadAt + 1)
      .filter((entry) => entry.path?.startsWith("/api/workflow-types"));
    assert.deepEqual(
      typeReads.map((entry) => `${entry.role} ${entry.method} ${entry.path}`),
      [
        "reviewer GET /api/workflow-types",
        "reviewer GET /api/workflow-types",
        "reviewer GET /api/workflow-types/ticket-review",
      ],
    );
    await page.context().close();
  });

  await part("a person with the rights to build and to request sees both panels", async () => {
    const page = await signIn("developer");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await typeHeading(page).waitFor({ timeout: 30000 });
    await page.getByRole("heading", { name: "Ticket review request", exact: true }).waitFor({ timeout: 30000 });
    await page.context().close();
  });

  const catalogPath = "/api/workflow-types";
  const typeReads = (page) => {
    const reads = new Set();
    page.on("request", (request) => {
      const url = new URL(request.url());
      if (
        request.method() === "GET" && url.origin === origin &&
        (url.pathname === catalogPath || url.pathname.startsWith(`${catalogPath}/`))
      ) {
        reads.add(url.pathname + url.search);
      }
    });
    return reads;
  };
  const openPlainWorkflow = async (page) => {
    const [catalog] = await Promise.all([
      page.waitForResponse((response) =>
        response.request().method() === "GET" && response.url() === `${origin}${catalogPath}`),
      page.goto(`${origin}/#/workflows/plain-flow`),
      page.getByRole("heading", { name: "Plain service flow", level: 1 }).waitFor({ timeout: 30000 }),
    ]);
    assert.equal(catalog.status(), 200);
    assert.equal(await catalog.finished(), null);
    return catalog.json();
  };

  await part("a type's record is read only when a screen needs it", async () => {
    const page = await signIn("analyst");
    const reads = typeReads(page);
    try {
      const offered = await openPlainWorkflow(page);
      assert.deepEqual(reads, new Set([catalogPath]), "a workflow of no type reads only the catalog");
      await page.evaluate(() => {
        window.location.hash = "#/workflows/ticket-desk";
      });
      await typeHeading(page).waitFor({ timeout: 30000 });
      const ticket = `${catalogPath}/ticket-review`;
      assert.deepEqual(reads, new Set([catalogPath, ticket]), "before the dialog, only Ticket Review needs a detail");

      await button(page, "New workflow").click();
      const dialog = page.getByRole("dialog", { name: "New workflow" });
      const choices = offered
        .filter((item) => item.workflow_id !== "finance-acr-demo-v1")
        .map(({ label, id, version }) => {
          const later = offered.some((item) => item.id === id && item.version < version);
          return [label, `${catalogPath}/${id}${later ? `?version=${version}` : ""}`];
        });
      assert.ok(choices.some(([, path]) => path === ticket));
      await Promise.all(choices.map(([name]) =>
        dialog.getByRole("radio", { name, exact: true }).waitFor({ timeout: 30000 })));
      // The reserved pricing canvas uses the catalog. The dialog reads the definitions of
      // its typed choices, including the explicit later Pricing version.
      assert.deepEqual(reads, new Set([catalogPath, ...choices.map(([, path]) => path)]),
        "the dialog reads only the detail for each displayed typed choice");

      const pricingV2 = dialog.getByRole("radio", { name: "Pricing change review (version 2)", exact: true });
      const pricingV3 = dialog.getByRole("radio", { name: "Pricing change review (version 3)", exact: true });
      await pricingV2.check();
      assert.equal(await pricingV3.isChecked(), false);
      await pricingV3.check();
      assert.equal(await pricingV2.isChecked(), false);
      await queue;
      assert.deepEqual(reads, new Set([catalogPath, ...choices.map(([, path]) => path)]),
        "switching versions reads no other type detail");
    } finally {
      await page.context().close();
    }
  });

  await part("a rule owner, who may not read the pricing type's record, reads only the list", async () => {
    const from = answers.length;
    const page = await signIn("rule-owner");
    const reads = typeReads(page);
    try {
      await openPlainWorkflow(page);
      await queue;
      assert.deepEqual(reads, new Set([catalogPath]));
      assert.deepEqual(
        answers.slice(from).filter((item) => item.page === page.id && item.role === "rule-owner" && item.status === 403).map((item) => item.path),
        [],
      );
    } finally {
      await page.context().close();
    }
  });

  await part("a completed run of a suspended version keeps its details", async () => {
    // The release owner suspends the version for real; the run itself is already completed.
    const listed = await studio("release-owner", "GET", "/api/releases");
    const version = listed.body.find((item) => item.workflow_id === "ticket-desk");
    const base = `/api/releases/${version.id}`;
    assert.equal((await studio("release-owner", "POST", `${base}/quarantine`, "{}")).status, 200);
    try {
      const page = await signIn("requester");
      const from = answers.length;
      await page.goto(`${origin}/#/runs/${runId}`);
      const details = page.getByRole("region", { name: "Certified workflow step history" });
      await details.waitFor({ timeout: 30000 });
      const contract = await answered((item) => item.path === `${base}/contract`, from);
      assert.equal(contract.body.code, "release_inactive");
      await details
        .getByText("This version is no longer active, so block names from its definition are not shown.")
        .waitFor();
      const request = details.getByRole("region", { name: "Request" });
      await request.getByText("age_minutes", { exact: true }).waitFor();
      await details.getByText("Checked against the synthetic ticket.").waitFor();
      const saved = details.getByRole("region", { name: "Saved result" });
      await saved.getByText("urgent", { exact: true }).waitFor();
      await details
        .getByText("Written by AI and shown for the review. It was left out of the saved result.")
        .waitFor();
      assert.ok((await details.getByText(/^rcp_/).count()) > 0, "each step's receipt is listed");
      await page.context().close();
    } finally {
      await studio("release-owner", "POST", `${base}/restore`, "{}");
      await studio("release-owner", "POST", `${base}/activate`, "{}");
    }
  });

  /** A fresh requester page on the ticket desk, ready to submit. */
  const requestPage = async () => {
    const page = await signIn("requester");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = () =>
      page.locator("section", { has: page.getByRole("heading", { name: "Ticket review request", exact: true }) });
    await panel()
      .getByRole("button", { name: "Submit ticket review request", disabled: false })
      .waitFor({ timeout: 30000 });
    return { page, panel };
  };
  const lookup = (item) =>
    item.method === "GET" && item.path === "/api/workflows/ticket-desk/current-release";
  const requestSent = (age) => (item) =>
    item.method === "POST" && /\/requests$/.test(item.path) && item.sent?.form?.age_minutes === age;
  /** Switches the page's identity to `role` through the fixture's real sign-in. */
  const switchTo = async (page, role) => {
    await button(page, "Switch fixture identity").click();
    const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
    await dialog.getByLabel("Fixture access code").fill(`synthetic-${role}-switch`);
    await button(dialog, "Use fixture identity").click();
    await dialog.waitFor({ state: "hidden", timeout: 30000 });
  };
  const openDesk = (page) =>
    page.evaluate(() => {
      window.location.hash = "#/workflows/ticket-desk";
    });
  /** The form as a person sees it when nothing of theirs is held. */
  const assertEmptyForm = async (panel) => {
    await panel()
      .getByRole("button", { name: "Submit ticket review request", disabled: false })
      .waitFor({ timeout: 30000 });
    assert.equal(await panel().getByRole("textbox", { name: "Age in minutes" }).inputValue(), "10");
    assert.equal(await button(panel(), "Retry same request").count(), 0);
    assert.equal(await panel().getByText("Submitting the request for review…").count(), 0);
    assert.equal(await panel().getByText(/acknowledgement is unavailable/).count(), 0);
  };

  await part("a request whose version is being looked up is held: a return offers no second submit", async () => {
    const { page, panel } = await requestPage();
    const from = answers.length;
    const held = holdNext((item) => item.role === "requester" && lookup(item));
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("51");
    await button(panel(), "Submit ticket review request").click();
    await held.seen;
    await goTo(page, "Run history");
    await panel().waitFor({ state: "detached" });
    await goTo(page, "Builder");
    await panel().getByText("Submitting the request for review…").waitFor({ timeout: 30000 });
    assert.equal(
      await panel().getByRole("button", { name: "Submit ticket review request", disabled: false }).count(),
      0,
    );
    assert.equal(await panel().getByRole("textbox", { name: "Age in minutes" }).inputValue(), "51");
    held.release();
    await page.getByRole("region", { name: "Ticket review request status" }).waitFor({ timeout: 30000 });
    await page.waitForTimeout(1000);
    assert.equal(answers.slice(from).filter(requestSent("51")).length, 1, "one request in all");
    await page.context().close();
  });

  const requestsPosted = (from) =>
    answers.slice(from).filter((item) => item.method === "POST" && /\/requests$/.test(item.path));
  /**
   * Starts an identity switch without waiting for its outcome. The moment it is confirmed is
   * marked in the request log: from there on only the switch may leave the page.
   */
  const startSwitch = async (page, code) => {
    await button(page, "Switch fixture identity").click();
    const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
    await dialog.getByLabel("Fixture access code").fill(code);
    // The dialog can be animating while Playwright waits for an actionable
    // button. Mark the actual click, before the form handles it.
    const confirm = button(dialog, "Use fixture identity");
    await confirm.evaluate((control) => {
      control.addEventListener("click", () => window.markFixtureClick?.(), { capture: true, once: true });
    });
    await confirm.click();
    return dialog;
  };
  const governanceRead = (item) => item.method === "GET" && /^\/api\/releases\/[^/]+\/governance$/.test(item.path);
  // Rewritten here: the versions are listed without their status, so each one's governance is
  // read next, as a list from an older Studio would make it.
  const withoutStatus = (answer) => ({
    body: answer.body.map(({ status: _status, ...item }) => item),
  });

  await part("2e: from the moment Submit is pressed the form shows and sends what was asked for", async () => {
    const { page, panel } = await requestPage();
    const from = answers.length;
    const held = holdNext((item) => item.role === "requester" && lookup(item));
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("57");
    await button(panel(), "Submit ticket review request").click();
    const lookupRecord = await held.seen;
    const age = panel().getByRole("textbox", { name: "Age in minutes" });
    assert.equal(await age.inputValue(), "57");
    assert.equal(await age.isDisabled(), true);
    assert.equal(await panel().getByRole("combobox", { name: "Severity" }).isDisabled(), true);
    assert.equal(await panel().getByRole("textbox", { name: "Contract tier" }).isDisabled(), true);
    held.release();
    await page.getByRole("region", { name: "Ticket review request status" }).waitFor({ timeout: 30000 });
    const posted = requestsPosted(from);
    assert.equal(posted.length, 1);
    assert.equal(posted[0].sent.form.age_minutes, "57");
    assert.equal(posted[0].csrf, lookupRecord.csrf, "sent with the same session as its lookup");
    await page.context().close();
  });

  await part("2d: an older lookup's failure is not shown beside an accepted request", async () => {
    const { page, panel } = await requestPage();
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("55");
    await button(panel(), "Submit ticket review request").click();
    const status = page.getByRole("region", { name: "Ticket review request status" });
    await status.waitFor({ timeout: 30000 });
    // Starting a new request looks the active version up; that lookup is held.
    const older = holdNext((item) => item.role === "requester" && lookup(item));
    await button(status, "Start a new request").click();
    const olderRecord = await older.seen;
    const from = answers.length;
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("56");
    await button(panel(), "Submit ticket review request").click();
    await status.waitFor({ timeout: 30000 });
    // The older lookup now fails. Rewritten here: the Studio answered it.
    const released = answers.length;
    older.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await answered((item) => item === olderRecord, released);
    await page.waitForTimeout(1000);
    assert.equal(await page.getByText("Unable to check the active ticket review version.").count(), 0);
    await status.waitFor();
    const posted = requestsPosted(from);
    assert.equal(posted.length, 1);
    assert.equal(posted[0].sent.form.age_minutes, "56");
    // The form comes back while the next lookup has not answered: the older failure is not
    // shown there either, because it was never the latest lookup's answer.
    const next = holdNext((item) => item.role === "requester" && lookup(item));
    await button(status, "Start a new request").click();
    await next.seen;
    await panel().getByRole("textbox", { name: "Age in minutes" }).waitFor();
    await page.waitForTimeout(500);
    assert.equal(await page.getByText("Unable to check the active ticket review version.").count(), 0);
    next.release();
    await page.context().close();
  });

  await part("2c: a stale cases read for an earlier revision does not erase a newer revision's edit", async () => {
    const page = await signIn("analyst");
    const casesRead = holdNext(
      (item) => item.role === "analyst" && item.method === "GET" && item.path === "/api/workflows/ticket-desk/cases",
    );
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const oldRead = await casesRead.seen;
    await typeHeading(page).waitFor({ timeout: 30000 });
    // A new revision is saved while the earlier revision's cases are still being read.
    await page.getByRole("textbox", { name: "Description (optional)" }).fill("Saved again.");
    await button(page, "Save draft").click();
    await page.getByText("Draft saved in Studio.").waitFor({ timeout: 30000 });
    const panel = page.locator("section", { has: page.getByRole("heading", { name: "Example cases", exact: true }) });
    const age = () => panel.getByRole("group", { name: "Case 1", exact: true }).getByRole("textbox", { name: "Age in minutes" });
    await age().waitFor({ timeout: 30000 });
    await age().fill("85");
    const from = answers.length;
    casesRead.release();
    await answered((item) => item === oldRead, from);
    await page.waitForTimeout(500);
    assert.equal(await age().inputValue(), "85");
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await age().waitFor({ timeout: 30000 });
    assert.equal(await age().inputValue(), "85");
    await age().fill("0");
    await page.context().close();
  });

  for (const [what, age, rewrite] of [
    ["no run at all", "64", () => ({ status: 202, body: null })],
    // A run's shape, with a status no run has.
    ["a status no run has", "67", (answer) => ({ status: 202, body: { ...answer.body, status: "accepted_soon" } })],
    ["an id that is only spaces", "68", (answer) => ({ status: 202, body: { ...answer.body, id: "   " } })],
  ])
    await part(`2: a success answer that is not a run (${what}) leaves the request unknown, retried with its key`, async () => {
      const { page, panel } = await requestPage();
      const from = answers.length;
      const held = holdNext(requestSent(age));
      await panel().getByRole("textbox", { name: "Age in minutes" }).fill(age);
      await button(panel(), "Submit ticket review request").click();
      await held.seen;
      // Rewritten here: the Studio recorded the request, and the page is given 202 with an
      // answer that is not a run.
      held.release(rewrite);
      await panel()
        .getByText("The request acknowledgement is unavailable. Retry the same request to recover its status.")
        .waitFor({ timeout: 30000 });
      assert.equal(await page.getByRole("region", { name: "Ticket review request status" }).count(), 0);
      assert.equal(await button(panel(), "Submit ticket review request").count(), 0);
      assert.equal(await button(panel(), "Start a new request").count(), 0);
      assert.equal(await panel().getByRole("textbox", { name: "Age in minutes" }).isDisabled(), true);
      await button(panel(), "Retry same request").click();
      await page.getByRole("region", { name: "Ticket review request status" }).waitFor({ timeout: 30000 });
      const posted = requestsPosted(from);
      assert.equal(posted.length, 2);
      assert.deepEqual(posted[1].sent, posted[0].sent);
      assert.equal(posted[1].sent.idempotency_key, posted[0].sent.idempotency_key);
      assert.equal(posted[1].body.id, posted[0].original.id, "the retry answered with the run first started");
      await page.context().close();
    });

  await part("2: a refused retry leaves the request unknown; a later retry finds the one run", async () => {
    const { page, panel } = await requestPage();
    const from = answers.length;
    const age = "69";
    const runsBefore = new Set((await studio("requester", "GET", "/api/runs")).body.map((item) => item.id));
    const lost = holdNext(requestSent(age));
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill(age);
    await button(panel(), "Submit ticket review request").click();
    await lost.seen;
    // Rewritten here: the Studio recorded the request and started its run; the answer is lost.
    lost.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await button(panel(), "Retry same request").waitFor({ timeout: 30000 });
    // Written here: the retry is refused for permission before the Studio looks the key up, as
    // it would be while the person's submit permission is withdrawn.
    instead.push({
      used: false,
      test: (item) => item.method === "POST" && /\/requests$/.test(item.path) && item.sent?.form?.age_minutes === age,
      answer: { status: 403, body: { code: "permission_denied", message: "This identity may not submit requests." } },
    });
    await button(panel(), "Retry same request").click();
    // The refusal's own words, as the page gives them for this code.
    await panel()
      .getByRole("alert")
      .getByText("Your role cannot do this. The server checks current permissions.")
      .waitFor({ timeout: 30000 });
    // Still the same request, kept with its key: only a retry is offered.
    assert.equal(await button(panel(), "Start a new request").count(), 0);
    assert.equal(await button(panel(), "Submit ticket review request").count(), 0);
    assert.equal(await panel().getByRole("textbox", { name: "Age in minutes" }).isDisabled(), true);
    // The permission is back: the same request finds the run its first send started.
    await button(panel(), "Retry same request").click();
    const status = page.getByRole("region", { name: "Ticket review request status" });
    await status.waitFor({ timeout: 30000 });
    const sends = answers.slice(from).filter(requestSent(age));
    assert.equal(sends.length, 3);
    assert.ok(sends.every((item) => item.sent.idempotency_key === sends[0].sent.idempotency_key));
    const runId = sends[0].original.id;
    assert.equal(sends[2].body.id, runId);
    await status.getByText(`Run ${runId}`).waitFor();
    const runs = await studio("requester", "GET", "/api/runs");
    assert.deepEqual(
      runs.body.filter((item) => !runsBefore.has(item.id)).map((item) => item.id),
      [runId],
      "exactly one run",
    );
    await page.context().close();
  });

  await part("3: the locked form shows the values the request sends", async () => {
    const { page, panel } = await requestPage();
    const from = answers.length;
    const held = holdNext((item) => item.role === "requester" && lookup(item));
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill(" 65 ");
    await button(panel(), "Submit ticket review request").click();
    await held.seen;
    assert.equal(await panel().getByRole("textbox", { name: "Age in minutes" }).inputValue(), "65");
    held.release();
    await page.getByRole("region", { name: "Ticket review request status" }).waitFor({ timeout: 30000 });
    assert.equal(requestsPosted(from)[0].sent.form.age_minutes, "65");
    await page.context().close();
  });

  await part("3: a failed lookup from Refresh status is not shown beside an accepted run", async () => {
    const { page, panel } = await requestPage();
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("66");
    await button(panel(), "Submit ticket review request").click();
    const status = page.getByRole("region", { name: "Ticket review request status" });
    await status.waitFor({ timeout: 30000 });
    // Rewritten here: the lookup that Refresh status makes fails.
    const refreshed = holdNext((item) => item.role === "requester" && lookup(item));
    await button(status, "Refresh status").click();
    const record = await refreshed.seen;
    const from = answers.length;
    refreshed.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await answered((item) => item === record, from);
    await page.waitForTimeout(1000);
    await status.waitFor();
    assert.equal(await page.getByText("Unable to check the active ticket review version.").count(), 0);
    await page.context().close();
  });

  // ---- An identity switch stops the page and ends in a reload ----

  const isSwitch = (item) => item.method === "POST" && item.path === "/api/session/identity";
  const isSessionRead = (entry) => entry.method === "GET" && entry.path === "/api/session";
  /**
   * Holds one request of a fresh page, begins an identity switch, and releases the held answer
   * before or after the switch has ended. Then checks, from the requests logged as they were
   * sent, that nothing but the switch left the page once it began, and that after the reload
   * every request carried the cookie and CSRF token of one session: the one the Studio now
   * reports.
   */
  const switchDuring = ({ name, role, held, trigger, outcome, releaseFirst }) =>
    part(
      `1: ${name} held while a switch is ${outcome}, released ${releaseFirst ? "before" : "after"} it ends`,
      async () => {
        const page = await signIn(role);
        // Every hold is for this page alone, so a part that failed earlier cannot catch it.
        const mine = (item) => item.page === page.id;
        const heldRequest = holdNext((item) => mine(item) && held(item));
        await trigger(page);
        await within(heldRequest.seen, 60000, "the request to hold");
        const target = role === "developer" ? "analyst" : "developer";
        const code = outcome === "refused" ? "synthetic-nobody-at-all" : `synthetic-${target}-switch`;
        const expected = outcome === "accepted" || outcome === "unreadable" ? target : role;
        // The switch is held before it reaches the Studio, so when it ends is chosen here.
        const sw = holdBefore((item) => mine(item) && isSwitch(item));
        // Rewritten here for "unreadable": the Studio switched, but its answer cannot be read.
        const swAnswer =
          outcome === "unreadable" ? holdNext((item) => mine(item) && isSwitch(item)) : null;
        await page.exposeFunction("markFixtureClick", () => {
          requestLog.push({ page: page.id, confirmed: true });
        });
        const startedAt = requestLog.length;
        await startSwitch(page, code);
        const switchEntry = await within(sw.seen, 30000, "the switch request");
        if (releaseFirst) {
          heldRequest.release();
          await page.waitForTimeout(800);
        }
        sw.release(outcome === "network" ? "network" : "continue");
        if (swAnswer) {
          await within(swAnswer.seen, 30000, "the switch's answer");
          swAnswer.release(() => ({ status: 200, body: "unreadable" }));
        }
        const reloaded = async () => {
          for (let tries = 0; tries < 300; tries += 1) {
            const log = requestLog.slice(startedAt).filter((entry) => entry.page === page.id);
            const at = log.indexOf(switchEntry);
            if (log.some((entry, index) => index > at && entry.navigation)) return;
            await page.waitForTimeout(100);
          }
          throw new Error("The page did not reload after the switch ended.");
        };
        await reloaded();
        if (!releaseFirst) heldRequest.release();
        await page.locator(".identity-label").getByText(expected, { exact: true }).waitFor({ timeout: 30000 });
        if (outcome === "refused")
          await page
            .getByRole("dialog", { name: "Switch synthetic identity" })
            .getByText("Enter a current fixture access code.")
            .waitFor({ timeout: 30000 });
        await page.waitForTimeout(1500);
        const log = requestLog.slice(startedAt).filter((entry) => entry.page === page.id);
        const confirmedAt = log.findIndex((entry) => entry.confirmed);
        const switchAt = log.indexOf(switchEntry);
        const reloadAt = log.findIndex((entry, index) => index > switchAt && entry.navigation);
        assert.ok(confirmedAt >= 0 && switchAt > confirmedAt, "the switch was confirmed, then sent");
        assert.ok(reloadAt > switchAt, "the page reloaded after the switch");
        // Every request of any kind, the API's or not, from the moment the switch was confirmed
        // until the page reloaded.
        assert.deepEqual(
          log
            .slice(confirmedAt + 1, reloadAt)
            .filter((entry) => entry !== switchEntry)
            .map((entry) => `${entry.method} ${entry.path}`),
          [],
          "nothing but the switch left the page once it began",
        );
        const after = log.slice(reloadAt + 1).filter((entry) => !entry.navigation && !entry.asset);
        assert.ok(after.some(isSessionRead), "the reloaded page read its session");
        const later = after.filter((entry) => !isSessionRead(entry));
        // An empty recording proves nothing, so it fails.
        assert.ok(later.length > 0, "requests were recorded after the reload");
        assert.deepEqual(
          later.filter((entry) => !entry.belongs).map((entry) => `${entry.method} ${entry.path}`),
          [],
          "every request after the reload carried the CSRF token of the session its cookie names",
        );
        assert.deepEqual(
          [...new Set(later.map((entry) => entry.role))],
          [expected],
          "every request after the reload was in the session the Studio now reports",
        );
        await page.context().close();
      },
    );
  const askFor = async (page, age) => {
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = page.locator("section", {
      has: page.getByRole("heading", { name: "Ticket review request", exact: true }),
    });
    await panel.getByRole("button", { name: "Submit ticket review request", disabled: false }).waitFor({ timeout: 30000 });
    await panel.getByRole("textbox", { name: "Age in minutes" }).fill(age);
    await button(panel, "Submit ticket review request").click();
  };
  const openDraft = async (page) => {
    await page.goto(`${origin}/#/workflows/ticket-desk`);
  };

  await switchDuring({
    name: "a status poll",
    role: "requester",
    held: (item) => item.method === "GET" && /^\/api\/runs\/run_[a-z0-9]+$/.test(item.path),
    trigger: (page) => askFor(page, "72"),
    outcome: "refused",
    releaseFirst: false,
  });
  await switchDuring({
    name: "a cases read",
    role: "analyst",
    held: (item) => item.method === "GET" && item.path === "/api/workflows/ticket-desk/cases",
    trigger: openDraft,
    outcome: "unreadable",
    releaseFirst: true,
  });
  await switchDuring({
    name: "a builder validation",
    role: "analyst",
    // The check the builder makes of the draft as it opens; an edit would leave the draft
    // unsaved, and a switch is not offered until it is saved.
    held: (item) => item.method === "POST" && item.path === "/api/logic/validate",
    trigger: openDraft,
    outcome: "accepted",
    releaseFirst: false,
  });
  await switchDuring({
    name: "a run-history contract read",
    role: "requester",
    held: (item) => item.method === "GET" && /^\/api\/releases\/rel_[a-z0-9]+\/contract$/.test(item.path),
    trigger: (page) => page.goto(`${origin}/#/runs/${runId}`),
    outcome: "refused",
    releaseFirst: true,
  });
  await switchDuring({
    name: "a type-list read",
    role: "analyst",
    held: (item) => item.method === "GET" && item.path === "/api/workflow-types",
    trigger: openDraft,
    outcome: "unreadable",
    releaseFirst: false,
  });
  await switchDuring({
    name: "a release governance read",
    role: "requester",
    held: (item) => governanceRead(item),
    trigger: async (page) => {
      // Simulate a server that predates the direct lookup and lists versions
      // without their status. The fallback must still read governance.
      refuseOnce("requester", (path) => path === "/api/workflows/ticket-desk/current-release", 404, "not_found");
      const list = holdNext((item) => item.role === "requester" &&
        item.method === "GET" && item.path === "/api/releases");
      const opened = openDraft(page);
      await list.seen;
      list.release(withoutStatus);
      await opened;
    },
    outcome: "network",
    releaseFirst: true,
  });
  await switchDuring({
    name: "the pricing canvas's blueprint read",
    role: "analyst",
    // The pricing canvas reads the blueprint again once it is open; the first read, made while
    // the draft is being created, keeps the page busy, and no switch is offered while busy.
    held: (() => {
      let reads = 0;
      return (item) =>
        item.method === "GET" && item.path === "/api/pricing-review/blueprint" && ++reads === 2;
    })(),
    trigger: async (page) => {
      await openDraft(page);
      await button(page, "New workflow").click();
      const dialog = page.getByRole("dialog", { name: "New workflow" });
      await dialog.getByRole("radio", { name: "Pricing change review" }).check();
      await button(dialog, "Open pricing canvas").click();
    },
    outcome: "accepted",
    releaseFirst: true,
  });

  // ---- An identity switch does not begin while the person holds work a reload would lose ----

  const WAITING =
    "A request or case run you started has no answer yet. Wait for its answer, or retry the request, before you switch. If no answer ever comes, reload the page and check run history before you send the request again.";
  const EDITS = "Your example case changes have not been run. Run or discard them before you switch.";
  const ANSWERED =
    "A request you sent has an answer you have not seen. Close this dialog and open its request form before you switch. If you cannot open it, reload the page and check run history.";
  /**
   * Confirms a switch with `code` and checks that it did not begin: the dialog stays open and
   * says `told`, nothing at all leaves the page, and the page does not reload. Closes the dialog.
   */
  const switchRefusedWhileHeld = async (page, code, told) => {
    const startedAt = requestLog.length;
    const dialog = await startSwitch(page, code);
    await dialog.getByRole("alert").getByText(told, { exact: true }).waitFor({ timeout: 30000 });
    await page.waitForTimeout(1500);
    assert.equal(await dialog.isVisible(), true, "the dialog stays open");
    // The gate stays open, so reads the page was already making go on; the switch itself is
    // never sent, and the page does not reload.
    assert.deepEqual(
      requestLog
        .slice(startedAt)
        .filter((entry) => entry.page === page.id && (entry.navigation || isSwitch(entry)))
        .map((entry) => (entry.navigation ? "reload" : `${entry.method} ${entry.path}`)),
      [],
      "the switch was not sent and the page did not reload",
    );
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
  };
  /** Confirms a switch to `role` and waits until the reloaded page shows them. */
  const switchAndReload = async (page, role) => {
    const startedAt = requestLog.length;
    await startSwitch(page, `synthetic-${role}-switch`);
    // The label may already name the role, so the reload itself is waited for first.
    const log = () => requestLog.slice(startedAt).filter((entry) => entry.page === page.id);
    for (let tries = 0; ; tries += 1) {
      const switchAt = log().findIndex(isSwitch);
      if (switchAt >= 0 && log().slice(switchAt + 1).some((entry) => entry.navigation)) break;
      if (tries > 300) throw new Error("The switch was not sent, or the page did not reload.");
      await page.waitForTimeout(100);
    }
    await page.locator(".identity-label").getByText(role, { exact: true }).waitFor({ timeout: 30000 });
  };
  const runsNow = async () =>
    new Set((await studio("requester", "GET", "/api/runs")).body.map((item) => item.id));

  for (const [what, code] of [
    ["a wrong code", "synthetic-nobody-at-all"],
    ["a correct code", "synthetic-developer-switch"],
  ])
    await part(`1: a switch with ${what} does not begin while a typed request has no answer`, async () => {
      const before = await runsNow();
      const { page, panel } = await requestPage();
      const from = answers.length;
      const age = what === "a wrong code" ? "74" : "75";
      const held = holdNext((item) => item.page === page.id && requestSent(age)(item));
      await panel().getByRole("textbox", { name: "Age in minutes" }).fill(age);
      await button(panel(), "Submit ticket review request").click();
      await held.seen;
      await switchRefusedWhileHeld(page, code, WAITING);
      // The same form, still waiting for the same request; no second submit is offered.
      await panel().getByText("Submitting the request for review…").waitFor();
      assert.equal(await panel().getByRole("button", { name: "Submit ticket review request", disabled: false }).count(), 0);
      assert.equal(await panel().getByRole("textbox", { name: "Age in minutes" }).inputValue(), age);
      held.release();
      const status = page.getByRole("region", { name: "Ticket review request status" });
      await status.waitFor({ timeout: 30000 });
      assert.equal(requestsPosted(from).length, 1, "one request in all");
      const after = [...(await runsNow())].filter((id) => !before.has(id));
      assert.equal(after.length, 1, "exactly one run");
      // Answered: nothing is held now, so the switch begins and the page reloads.
      if (what === "a correct code") await switchAndReload(page, "developer");
      await page.context().close();
    });

  for (const code of ["synthetic-requester-switch", "synthetic-developer-switch"])
    await part(`A: an acceptance that arrives behind the switch dialog is held until it is seen (${code})`, async () => {
      const before = await runsNow();
      const { page, panel } = await requestPage();
      const from = answers.length;
      const age = code === "synthetic-requester-switch" ? "78" : "79";
      const held = holdNext((item) => item.page === page.id && requestSent(age)(item));
      await panel().getByRole("textbox", { name: "Age in minutes" }).fill(age);
      await button(panel(), "Submit ticket review request").click();
      await held.seen;
      // The dialog is opened while the request is pending, and left open until it is answered.
      await button(page, "Switch fixture identity").click();
      const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
      await dialog.getByLabel("Fixture access code").fill(code);
      const answeredAt = answers.length;
      held.release();
      await answered((item) => item.page === page.id && requestSent(age)(item), answeredAt);
      await page.waitForTimeout(800);
      const startedAt = requestLog.length;
      await button(dialog, "Use fixture identity").click();
      await dialog.getByRole("alert").getByText(ANSWERED, { exact: true }).waitFor({ timeout: 30000 });
      await page.waitForTimeout(1000);
      assert.deepEqual(
        requestLog
          .slice(startedAt)
          .filter((entry) => entry.page === page.id && (entry.navigation || isSwitch(entry)))
          .map((entry) => (entry.navigation ? "reload" : `${entry.method} ${entry.path}`)),
        [],
        "the switch was not sent and the page did not reload",
      );
      // Closed: the form takes its answer and shows the run.
      await page.keyboard.press("Escape");
      await dialog.waitFor({ state: "hidden" });
      const status = page.getByRole("region", { name: "Ticket review request status" });
      await status.waitFor({ timeout: 30000 });
      const runId = (await status.getByText(/^Run run_/).innerText()).replace(/^Run /, "");
      // Seen: the switch now begins and the page reloads.
      await switchAndReload(page, code === "synthetic-requester-switch" ? "requester" : "developer");
      assert.equal(requestsPosted(from).length, 1, "one request in all");
      assert.deepEqual([...(await runsNow())].filter((id) => !before.has(id)), [runId], "exactly one run");
      await page.context().close();
    });

  const statusRegion = (page) => page.getByRole("region", { name: "Ticket review request status" });
  const deskPanel = (page) =>
    page.locator("section", { has: page.getByRole("heading", { name: "Ticket review request", exact: true }) });

  await part("1: an acceptance that arrives while New workflow is open is still shown on return", async () => {
    const before = await runsNow();
    const page = await signIn("developer");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await deskPanel(page).getByRole("button", { name: "Submit ticket review request", disabled: false }).waitFor({ timeout: 30000 });
    const from = answers.length;
    const held = holdNext((item) => item.page === page.id && requestSent("91")(item));
    await deskPanel(page).getByRole("textbox", { name: "Age in minutes" }).fill("91");
    await button(deskPanel(page), "Submit ticket review request").click();
    const first = await held.seen;
    // New workflow is opened before the answer arrives, and a blank draft created after.
    await button(page, "New workflow").click();
    const dialog = page.getByRole("dialog", { name: "New workflow" });
    await dialog.getByRole("radio", { name: "Blank workflow" }).check();
    const id = `side-flow-${Date.now().toString(36)}`;
    await dialog.getByLabel("Workflow name").fill("Side flow");
    await dialog.getByLabel("Workflow ID").fill(id);
    const arrivedAt = answers.length;
    held.release();
    await answered((item) => item === first || (item.page === page.id && requestSent("91")(item)), arrivedAt);
    await page.waitForTimeout(800);
    await button(dialog, "Create draft").click();
    await dialog.waitFor({ state: "hidden", timeout: 30000 });
    // Back to the original workflow: the same request's status, not a fresh form.
    await page.evaluate(() => {
      window.location.hash = "#/workflows/ticket-desk";
    });
    const status = statusRegion(page);
    await status.waitFor({ timeout: 30000 });
    await status.getByText(`Run ${first.body.id}`).waitFor();
    assert.equal(await button(deskPanel(page), "Submit ticket review request").count(), 0);
    assert.equal(requestsPosted(from).length, 1, "one request in all");
    assert.deepEqual([...(await runsNow())].filter((run) => !before.has(run)), [first.body.id], "exactly one run");
    await page.context().close();
  });

  await part("1: an acceptance uncovered by closing New workflow is seen only once it is shown: focus moves to its status", async () => {
    const page = await signIn("developer");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await deskPanel(page).getByRole("button", { name: "Submit ticket review request", disabled: false }).waitFor({ timeout: 30000 });
    const held = holdNext((item) => item.page === page.id && requestSent("93")(item));
    await deskPanel(page).getByRole("textbox", { name: "Age in minutes" }).fill("93");
    await button(deskPanel(page), "Submit ticket review request").click();
    const first = await held.seen;
    await button(page, "New workflow").click();
    const dialog = page.getByRole("dialog", { name: "New workflow" });
    await dialog.waitFor();
    const arrivedAt = answers.length;
    held.release();
    await answered((item) => item === first || (item.page === page.id && requestSent("93")(item)), arrivedAt);
    await page.waitForTimeout(800);
    // Dismissed, not completed. While the dialog closes the page is still hidden from assistive
    // technology; the acceptance is seen only once its status is shown, and focus moves there.
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden", timeout: 30000 });
    await page.waitForFunction(
      () => !!document.activeElement?.closest('[aria-label="Ticket review request status"]'),
      undefined,
      { timeout: 10000 },
    );
    await statusRegion(page).getByText(`Run ${first.body.id}`).waitFor();
    await page.context().close();
  });

  await part("1: an acceptance that arrives while Run history is open is still shown on return; a new request has a new key", async () => {
    const before = await runsNow();
    const { page, panel } = await requestPage();
    const from = answers.length;
    const held = holdNext((item) => item.page === page.id && requestSent("92")(item));
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("92");
    await button(panel(), "Submit ticket review request").click();
    const first = await held.seen;
    await goTo(page, "Run history");
    await panel().waitFor({ state: "detached" });
    const arrivedAt = answers.length;
    held.release();
    await answered((item) => item === first, arrivedAt);
    await goTo(page, "Builder");
    const status = statusRegion(page);
    await status.waitFor({ timeout: 30000 });
    await status.getByText(`Run ${first.body.id}`).waitFor();
    assert.equal(await button(panel(), "Submit ticket review request").count(), 0);
    // And again after another visit: still held, still shown.
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await status.getByText(`Run ${first.body.id}`).waitFor({ timeout: 30000 });
    assert.deepEqual([...(await runsNow())].filter((run) => !before.has(run)), [first.body.id], "exactly one run");
    // A new request starts from a fresh form and is sent with a new key.
    await button(status, "Start a new request").click();
    await panel().getByRole("button", { name: "Submit ticket review request", disabled: false }).waitFor({ timeout: 30000 });
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("93");
    await button(panel(), "Submit ticket review request").click();
    await status.waitFor({ timeout: 30000 });
    const posted = requestsPosted(from);
    assert.equal(posted.length, 2);
    assert.notEqual(posted[1].sent.idempotency_key, posted[0].sent.idempotency_key);
    await page.context().close();
  });

  await part("1: a switch does not begin while a typed request's outcome is unknown, or while its version is looked up", async () => {
    const before = await runsNow();
    const { page, panel } = await requestPage();
    const from = answers.length;
    // From the moment Submit is pressed, before the request itself is sent.
    const lookingUp = holdNext((item) => item.page === page.id && lookup(item));
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("76");
    await button(panel(), "Submit ticket review request").click();
    await lookingUp.seen;
    await switchRefusedWhileHeld(page, "synthetic-developer-switch", WAITING);
    // The request is sent once its version is known; its answer is lost on the way.
    const lost = holdNext((item) => item.page === page.id && requestSent("76")(item));
    lookingUp.release();
    await lost.seen;
    // Rewritten here: the Studio recorded the request, and its answer is lost.
    lost.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await button(panel(), "Retry same request").waitFor({ timeout: 30000 });
    await switchRefusedWhileHeld(page, "synthetic-developer-switch", WAITING);
    await button(panel(), "Retry same request").click();
    await page.getByRole("region", { name: "Ticket review request status" }).waitFor({ timeout: 30000 });
    assert.equal(requestsPosted(from).length, 2);
    assert.equal([...(await runsNow())].filter((id) => !before.has(id)).length, 1, "exactly one run");
    await switchAndReload(page, "developer");
    await page.context().close();
  });

  const casePanel = (page) =>
    page.locator("section", { has: page.getByRole("heading", { name: "Example cases", exact: true }) });
  const firstCaseAge = (page) =>
    casePanel(page).getByRole("group", { name: "Case 1", exact: true }).getByRole("textbox", { name: "Age in minutes" });
  const frozenCaseResults = async (page) => {
    const panel = release(page).getByRole("region", { name: "Case results" });
    await panel.getByRole("row", { name: /aging-ticket/ }).getByText("Passed").waitFor({ timeout: 30000 });
    return panel.innerText();
  };

  await part("1: a switch does not begin while case edits are unrun; discarding them lets it", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await firstCaseAge(page).waitFor({ timeout: 30000 });
    const was = await firstCaseAge(page).inputValue();
    await firstCaseAge(page).fill("86");
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor();
    await switchRefusedWhileHeld(page, "synthetic-developer-switch", EDITS);
    // Still there after the refusal, on this view and after another.
    assert.equal(await firstCaseAge(page).inputValue(), "86");
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await firstCaseAge(page).waitFor({ timeout: 30000 });
    assert.equal(await firstCaseAge(page).inputValue(), "86");
    await switchRefusedWhileHeld(page, "synthetic-developer-switch", EDITS);
    await button(casePanel(page), "Discard case changes").click();
    assert.equal(await firstCaseAge(page).inputValue(), was);
    assert.equal(await casePanel(page).getByText("Cases changed. Run them again to update results.").count(), 0);
    await switchAndReload(page, "developer");
    await page.context().close();
  });

  await part("1: a switch does not begin while a rehearsal has no answer", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await button(casePanel(page), "Run cases").waitFor({ timeout: 30000 });
    // The cases as saved, with no edits: only the rehearsal itself is held.
    const rehearsal = holdNext(
      (item) => item.page === page.id && item.method === "POST" && item.path === "/api/workflows/ticket-desk/cases/test",
    );
    await button(casePanel(page), "Run cases").click();
    await rehearsal.seen;
    await switchRefusedWhileHeld(page, "synthetic-developer-switch", WAITING);
    rehearsal.release();
    await casePanel(page).getByRole("status").getByText(/^Cases ran: /).waitFor({ timeout: 60000 });
    await switchAndReload(page, "developer");
    await page.context().close();
  });

  await part("2a: a confirmation with no answer holds a switch; its late refusal reads nothing for the next person", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const panel = page.locator("section", { has: page.getByRole("heading", { name: "Example cases", exact: true }) });
    await button(panel, "Run cases").waitFor({ timeout: 30000 });
    // Run the cases of this revision, so a summary is there to confirm.
    await button(panel, "Run cases").click();
    await panel.getByRole("status").getByText(/^Cases ran: /).waitFor({ timeout: 60000 });
    const confirm = holdNext(
      (item) => item.method === "POST" && item.path === "/api/workflows/ticket-desk/cases/confirm",
    );
    await button(panel, "I have read the summary and it does what I meant").click();
    const confirmRecord = await confirm.seen;
    // 6D: a confirmation in flight is checked before a switch, as a case run is, so the next
    // person cannot begin before its answer has arrived.
    await switchRefusedWhileHeld(page, "synthetic-developer-switch", WAITING);
    const released = answers.length;
    // Rewritten here: another window of the analyst's had run the cases again meanwhile.
    confirm.release(() => ({
      status: 409,
      body: { code: "type_results_changed", message: "The case results changed. Review them again." },
    }));
    await answered((item) => item === confirmRecord, released);
    await panel.getByText("The case results changed. Read them again before confirming.").waitFor({ timeout: 30000 });
    await page.waitForTimeout(1500);
    // What the refusal reads again is read for the analyst, whose confirmation it was.
    assert.deepEqual(
      answers
        .slice(released)
        .filter((item) => item !== confirmRecord && item.path === "/api/workflows/ticket-desk/cases")
        .filter((item) => item.role !== "analyst")
        .map((item) => `${item.role} ${item.method} ${item.path}`),
      [],
      "nothing is read for another person",
    );
    // With the answer in, the switch begins.
    await switchAndReload(page, "developer");
    await page.context().close();
  });

  const rehearsalSent = (page) => (item) =>
    item.page === page.id && item.method === "POST" && item.path === "/api/workflows/ticket-desk/cases/test";

  await part("B: saving the draft carries unrun case edits to the new revision", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await firstCaseAge(page).waitFor({ timeout: 30000 });
    const was = await firstCaseAge(page).inputValue();
    await firstCaseAge(page).fill("87");
    await page.getByRole("textbox", { name: "Description (optional)" }).fill(`Saved with case edits ${Date.now()}.`);
    const saved = answers.length;
    await button(page, "Save draft").click();
    await page.getByText("Draft saved in Studio.").waitFor({ timeout: 30000 });
    const save = await answered(
      (item) => item.page === page.id && item.method === "PUT" && item.path === "/api/logic/workflows/ticket-desk" && item.status === 200,
      saved,
    );
    const revision = save.body.revision;
    await firstCaseAge(page).waitFor({ timeout: 30000 });
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ timeout: 30000 });
    assert.equal(await firstCaseAge(page).inputValue(), "87");
    // Still held: the switch does not begin.
    await switchRefusedWhileHeld(page, "synthetic-developer-switch", EDITS);
    // Run against the new revision.
    const from = answers.length;
    await button(casePanel(page), "Run cases").click();
    const ran = await answered(rehearsalSent(page), from, 60000);
    assert.equal(ran.sent.revision, revision, "run against the new revision");
    assert.equal(ran.sent.cases[0].form.age_minutes, "87");
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 60000 });
    // Put the case back as it was.
    await firstCaseAge(page).fill(was);
    await button(casePanel(page), "Run cases").click();
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 60000 });
    await page.context().close();
  });

  await part("2: no read answered after the panel changed is written over it, and the last run saves what is shown", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const group = (number) => casePanel(page).getByRole("group", { name: `Case ${number}`, exact: true });
    const name = () => group(1).getByRole("textbox", { name: "Name" });
    const age2 = () => group(2).getByRole("textbox", { name: "Age in minutes" });
    await name().waitFor({ timeout: 30000 });
    const original = { name: await name().inputValue(), age2: await age2().inputValue() };
    await name().fill("first-rename");
    const rehearsal = holdBefore(rehearsalSent(page));
    await button(casePanel(page), "Run cases").click();
    await within(rehearsal.seen, 60000, "the rehearsal");
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await casePanel(page).getByRole("button", { name: "Running cases…", exact: true }).waitFor({ timeout: 30000 });
    // The read the reopened panel makes once the rehearsal answers is held.
    const reread = holdBefore(
      (item) => item.page === page.id && item.method === "GET" && item.path === "/api/workflows/ticket-desk/cases",
    );
    rehearsal.release();
    await within(reread.seen, 60000, "the read after the rehearsal answered");
    await page.waitForTimeout(800);
    // Until it answers, the panel stays as it was while the rehearsal ran.
    assert.equal(await casePanel(page).getByRole("button", { name: "Running cases…", exact: true }).isDisabled(), true);
    assert.equal(await name().isDisabled(), true);
    assert.equal(await button(casePanel(page), "Add case").isDisabled(), true);
    reread.release();
    await button(casePanel(page), "Run cases").waitFor({ timeout: 30000 });
    assert.equal(await name().isDisabled(), false);
    assert.equal(await name().inputValue(), "first-rename");
    // A second rename is run; nothing older is written over it.
    await name().fill("second-rename");
    let from = answers.length;
    await button(casePanel(page), "Run cases").click();
    await answered(rehearsalSent(page), from, 60000);
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 60000 });
    await page.waitForTimeout(1000);
    assert.equal(await name().inputValue(), "second-rename");
    // Only Case 2 is edited, the draft saved, and the cases run: the run saves the second name.
    await age2().fill("71");
    await page.getByRole("textbox", { name: "Description (optional)" }).fill(`Saved after two renames ${Date.now()}.`);
    await button(page, "Save draft").click();
    await page.getByText("Draft saved in Studio.").waitFor({ timeout: 30000 });
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ timeout: 30000 });
    assert.equal(await name().inputValue(), "second-rename");
    from = answers.length;
    await button(casePanel(page), "Run cases").click();
    const last = await answered(rehearsalSent(page), from, 60000);
    assert.equal(last.sent.cases[0].name, "second-rename");
    assert.equal(last.sent.cases[1].form.age_minutes, "71");
    // Put the cases back as they were.
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 60000 });
    await name().fill(original.name);
    await age2().fill(original.age2);
    await button(casePanel(page), "Run cases").click();
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 60000 });
    await page.context().close();
  });

  await part("2: a failed read after another panel's rehearsal offers none of the cases it showed before", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const group = (number) => casePanel(page).getByRole("group", { name: `Case ${number}`, exact: true });
    const name = () => group(1).getByRole("textbox", { name: "Name" });
    await name().waitFor({ timeout: 30000 });
    const original = await name().inputValue();
    await name().fill("ninth-rename");
    const rehearsal = holdBefore(rehearsalSent(page));
    await button(casePanel(page), "Run cases").click();
    await within(rehearsal.seen, 60000, "the rehearsal");
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await casePanel(page).getByRole("button", { name: "Running cases…", exact: true }).waitFor({ timeout: 30000 });
    // The rehearsal saves the rename; the read the reopened panel then makes fails.
    const reread = holdBefore(
      (item) => item.page === page.id && item.method === "GET" && item.path === "/api/workflows/ticket-desk/cases",
    );
    rehearsal.release();
    await within(reread.seen, 60000, "the read after the rehearsal answered");
    reread.release("network");
    await casePanel(page).getByRole("alert").first().waitFor({ timeout: 30000 });
    await page.waitForTimeout(800);
    // What the panel showed is no longer known to be what the Studio holds: none of it is
    // offered, so nothing older can be restored, edited or run over the saved rename.
    assert.equal(await button(casePanel(page), "Discard case changes").count(), 0, "nothing to discard");
    assert.equal(await group(1).count(), 0, "no case is shown");
    assert.equal(await casePanel(page).getByRole("button", { name: /^(Run cases|Running cases…)$/ }).count(), 0, "nothing to run");
    // Retrying the failed read in place shows what the rehearsal saved.
    await button(casePanel(page), "Retry loading cases").click();
    await name().waitFor({ timeout: 30000 });
    assert.equal(await name().inputValue(), "ninth-rename");
    assert.equal(await casePanel(page).getByText("Cases changed. Run them again to update results.").count(), 0);
    // Put the case back as it was.
    await name().fill(original);
    await button(casePanel(page), "Run cases").click();
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 60000 });
    await page.context().close();
  });

  await part("2: a failed read after a failed rehearsal keeps the unrun edits, which come back when the panel is reopened", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const name = () =>
      casePanel(page).getByRole("group", { name: "Case 1", exact: true }).getByRole("textbox", { name: "Name" });
    await name().waitFor({ timeout: 30000 });
    const original = await name().inputValue();
    await name().fill("kept-rename");
    const rehearsal = holdBefore(rehearsalSent(page));
    await button(casePanel(page), "Run cases").click();
    await within(rehearsal.seen, 60000, "the rehearsal");
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await casePanel(page).getByRole("button", { name: "Running cases…", exact: true }).waitFor({ timeout: 30000 });
    const reread = holdBefore(
      (item) => item.page === page.id && item.method === "GET" && item.path === "/api/workflows/ticket-desk/cases",
    );
    // The rehearsal never reaches the Studio, and the read the reopened panel then makes fails.
    rehearsal.release("network");
    await within(reread.seen, 60000, "the read after the rehearsal failed");
    reread.release("network");
    await casePanel(page).getByRole("alert").first().waitFor({ timeout: 30000 });
    await page.waitForTimeout(800);
    assert.equal(await name().count(), 0, "no case is shown");
    // The edits were never run and are still held: reopened, the panel shows them as unrun.
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await name().waitFor({ timeout: 30000 });
    assert.equal(await name().inputValue(), "kept-rename");
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ timeout: 30000 });
    await casePanel(page).getByRole("status").getByText(/has not confirmed the case run/).waitFor({ timeout: 30000 });
    // Discarded, the panel shows what the Studio holds: the name as it was.
    await button(casePanel(page), "Discard case changes").click();
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 30000 });
    assert.equal(await name().inputValue(), original);
    await page.context().close();
  });

  await part("2: after a rehearsal whose answer is lost, discarding shows what the Studio now holds", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const name = () =>
      casePanel(page).getByRole("group", { name: "Case 1", exact: true }).getByRole("textbox", { name: "Name" });
    await name().waitFor({ timeout: 30000 });
    const original = await name().inputValue();
    await name().fill("tenth-rename");
    // The Studio runs and saves the cases; its answer is lost on the way back.
    const rehearsal = holdNext(rehearsalSent(page));
    await button(casePanel(page), "Run cases").click();
    await within(rehearsal.seen, 60000, "the rehearsal");
    rehearsal.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await casePanel(page).getByRole("status").getByText(/has not confirmed the case run/).waitFor({ timeout: 30000 });
    // Reload the saved results when discarding, since the old view predates the attempted run.
    await button(casePanel(page), "Discard case changes").click();
    // Not the name from before the rehearsal: the Studio saved the rename, and that is shown.
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 30000 });
    assert.equal(await name().inputValue(), "tenth-rename");
    // Put the case back as it was.
    await name().fill(original);
    await button(casePanel(page), "Run cases").click();
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 60000 });
    await page.context().close();
  });

  await part("2: an acceptance does not take focus from a field the person is typing in", async () => {
    const page = await signIn("developer");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    const name = () =>
      casePanel(page).getByRole("group", { name: "Case 1", exact: true }).getByRole("textbox", { name: "Name" });
    await name().waitFor({ timeout: 30000 });
    await deskPanel(page).getByRole("button", { name: "Submit ticket review request", disabled: false }).waitFor({ timeout: 30000 });
    const held = holdNext((item) => item.page === page.id && requestSent("94")(item));
    await deskPanel(page).getByRole("textbox", { name: "Age in minutes" }).fill("94");
    await button(deskPanel(page), "Submit ticket review request").click();
    const first = await held.seen;
    // While the request has no answer, the person starts renaming a case.
    await name().fill("typing-");
    held.release();
    await statusRegion(page).getByText(`Run ${first.body.id}`).waitFor({ timeout: 30000 });
    await page.waitForTimeout(500);
    await page.keyboard.type("more");
    assert.equal(await name().inputValue(), "typing-more", "every keystroke reached the field");
    await button(casePanel(page), "Discard case changes").click();
    await page.context().close();
  });

  await part("3: a short code does not clear what the dialog says about the previous switch", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await page.locator(".identity-label").getByText("analyst", { exact: true }).waitFor({ timeout: 30000 });
    const sw = holdBefore((item) => item.page === page.id && isSwitch(item));
    await startSwitch(page, "synthetic-developer-switch");
    await sw.seen;
    sw.release("network");
    const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
    const notice = dialog.getByText("The switch could not be confirmed; the header shows who is signed in now.", { exact: true });
    await notice.waitFor({ timeout: 30000 });
    await dialog.getByLabel("Fixture access code").fill("short");
    await button(dialog, "Use fixture identity").click();
    await dialog.getByText("Enter a current fixture access code.", { exact: true }).waitFor({ timeout: 30000 });
    assert.equal(await notice.count(), 1, "the notice stays");
    await page.context().close();
  });

  await part("C: a rehearsal of saved cases answered after the panel was reopened shows its results", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await button(casePanel(page), "Run cases").waitFor({ timeout: 30000 });
    const ranBy = casePanel(page).getByRole("region", { name: "Case results" }).getByText(/^Run by /);
    const frozen = await frozenCaseResults(page);
    const earlier = (await ranBy.count()) ? await ranBy.innerText() : "";
    const rehearsal = holdNext(rehearsalSent(page));
    await button(casePanel(page), "Run cases").click();
    await rehearsal.seen;
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await casePanel(page).getByRole("button", { name: "Running cases…", exact: true }).waitFor({ timeout: 30000 });
    rehearsal.release();
    await button(casePanel(page), "Run cases").waitFor({ timeout: 30000 });
    await ranBy.filter({ hasNotText: earlier || /^$/ }).waitFor({ timeout: 30000 });
    assert.notEqual(await ranBy.innerText(), earlier);
    assert.equal(await frozenCaseResults(page), frozen, "the submitted run and all its rows are unchanged");
    await page.context().close();
  });

  await part("D: discarding case changes after a lost answer clears the panel's notice", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await firstCaseAge(page).waitFor({ timeout: 30000 });
    const was = await firstCaseAge(page).inputValue();
    await firstCaseAge(page).fill("88");
    // The rehearsal fails before it reaches the Studio, which still holds the cases as they were.
    const rehearsal = holdBefore(rehearsalSent(page));
    await button(casePanel(page), "Run cases").click();
    await within(rehearsal.seen, 60000, "the rehearsal");
    rehearsal.release("network");
    const shown = casePanel(page).getByRole("status").getByText(/has not confirmed the case run/);
    await shown.waitFor({ timeout: 30000 });
    await button(casePanel(page), "Discard case changes").click();
    await shown.waitFor({ state: "detached", timeout: 30000 });
    assert.equal(await firstCaseAge(page).inputValue(), was);
    assert.equal(await shown.count(), 0, "the panel's error is gone");
    await page.context().close();
  });

  await part("E: the notice after a refused switch stays though a read after the reload fails", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await page.locator(".identity-label").getByText("analyst", { exact: true }).waitFor({ timeout: 30000 });
    // Rewritten here: the reloaded page's run list read fails.
    // Armed once the switch is confirmed: from then on only the reloaded page reads.
    let armed = false;
    const runsRead = holdNext(
      (item) => armed && item.page === page.id && item.method === "GET" && item.path === "/api/runs",
    );
    await startSwitch(page, "synthetic-nobody-at-all");
    armed = true;
    await runsRead.seen;
    const from = answers.length;
    runsRead.release(() => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } }));
    await answered((item) => item.page === page.id && item.path === "/api/runs", from);
    await page.waitForTimeout(1500);
    const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
    await dialog.getByText("Enter a current fixture access code.", { exact: true }).waitFor({ timeout: 30000 });
    // Closing the dialog ends the notice.
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "hidden" });
    await button(page, "Switch fixture identity").click();
    await dialog.waitFor();
    assert.equal(await dialog.getByText("Enter a current fixture access code.", { exact: true }).count(), 0);
    await page.context().close();
  });

  await part("1: a switch with nothing held begins at once and reloads the page", async () => {
    const { page, panel } = await requestPage();
    // A form that is only open, with a value typed and not submitted, holds nothing.
    await panel().getByRole("textbox", { name: "Age in minutes" }).fill("77");
    await switchAndReload(page, "developer");
    assert.equal(new URL(page.url()).hash, "#/reviews");
    await page.context().close();
  });

  await part("7: a rehearsal answered after the person left and came back shows its results", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-desk`);
    await firstCaseAge(page).waitFor({ timeout: 30000 });
    const was = await firstCaseAge(page).inputValue();
    const name = casePanel(page).getByRole("group", { name: "Case 1", exact: true })
      .getByRole("textbox", { name: "Name", exact: true });
    const original = await name.inputValue();
    const marker = "delayed-draft-only";
    const frozen = await frozenCaseResults(page);
    assert.ok(!frozen.includes(marker));
    await name.fill(marker);
    await firstCaseAge(page).fill(was === "0" ? "1" : "0");
    const rehearsal = holdNext(
      (item) => item.page === page.id && item.method === "POST" && item.path === "/api/workflows/ticket-desk/cases/test",
    );
    await button(casePanel(page), "Run cases").click();
    await rehearsal.seen;
    await goTo(page, "Run history");
    await goTo(page, "Builder");
    await firstCaseAge(page).waitFor({ timeout: 30000 });
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor();
    rehearsal.release();
    // The rehearsal ran exactly these edits: once it answers, its results are shown here.
    await casePanel(page)
      .getByText("Cases changed. Run them again to update results.")
      .waitFor({ state: "detached", timeout: 30000 });
    const draft = casePanel(page).getByRole("region", { name: "Case results" });
    await draft.getByRole("rowheader", { name: marker, exact: true }).waitFor({ timeout: 30000 });
    assert.equal(await frozenCaseResults(page), frozen, "draft edits must not replace any submitted result");
    // Put the case back as it was.
    await name.fill(original);
    await firstCaseAge(page).fill(was);
    await button(casePanel(page), "Run cases").click();
    await casePanel(page).getByText("Cases changed. Run them again to update results.").waitFor({ state: "detached", timeout: 60000 });
    await page.context().close();
  });

  for (const [why, rewrite] of [
    ["a server failure", () => ({ status: 503, body: { code: "service_unavailable", message: "Unavailable." } })],
    ["no answer", "network"],
  ])
    await part(`5: a switch that ends in ${why} reopens the dialog after the reload and says so`, async () => {
      const page = await signIn("analyst");
      await page.goto(`${origin}/#/workflows/ticket-desk`);
      await page.locator(".identity-label").getByText("analyst", { exact: true }).waitFor({ timeout: 30000 });
      const mine = (item) => item.page === page.id && isSwitch(item);
      const sw = rewrite === "network" ? holdBefore(mine) : holdNext(mine);
      await startSwitch(page, "synthetic-developer-switch");
      await sw.seen;
      sw.release(rewrite);
      const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
      await dialog
        .getByText("The switch could not be confirmed; the header shows who is signed in now.", { exact: true })
        .waitFor({ timeout: 30000 });
      // The header shows who the session says is signed in now.
      const session = answers.filter((item) => item.page === page.id && item.method === "GET" && item.path === "/api/session").at(-1);
      await page.locator(".identity-label").getByText(session.body.subject === "anonymous" ? "anonymous" : session.role, { exact: true }).waitFor();
      assert.equal(new URL(page.url()).search, "", "the mark is gone from the address");
      await page.context().close();
    });

  await part("4: a typed mark in the address opens no fixture dialog under hosted sign-in", async () => {
    // Rewritten here: the session says sign-in is hosted, so fixture sign-in is not offered.
    const page = await signIn("analyst");
    const hosted = holdNext((item) => item.page === page.id && item.method === "GET" && item.path === "/api/session");
    const opening = page.goto(`${origin}/?identity=refused#/reviews`);
    await hosted.seen;
    hosted.release((answer) => ({ body: { ...answer.body, fixture_sign_in: false, sign_in_mode: "entra" } }));
    await opening;
    await page.locator(".identity-label").waitFor({ timeout: 30000 });
    await page.waitForTimeout(1000);
    assert.equal(await page.getByRole("dialog", { name: "Switch synthetic identity" }).count(), 0);
    assert.equal(await page.getByText("Enter a current fixture access code.").count(), 0);
    assert.equal(new URL(page.url()).search, "", "the mark is gone from the address");
    await page.context().close();
  });

  await part("1: the identity label is shown only once the session has been read", async () => {
    for (const [role, label] of [["analyst", "analyst"], ["anonymous", "anonymous"]]) {
      const page = await signIn(role);
      const read = holdBefore((item) => item.method === "GET" && item.path === "/api/session");
      const opening = page.goto(origin);
      await read.seen;
      await page.locator(".identity-label-pending").waitFor({ state: "attached" });
      assert.equal(await page.locator(".identity-label").count(), 0, `${role}: no label before the session`);
      read.release();
      await opening;
      assert.equal(await page.locator(".identity-label").innerText(), label, role);
      await page.context().close();
    }
  });

  await part("1: the header keeps its place when the identity label appears", async () => {
    for (const width of [1440, 1280]) {
      const page = await signIn("anonymous");
      await page.setViewportSize({ width, height: 900 });
      const read = holdBefore((item) => item.method === "GET" && item.path === "/api/session");
      const opening = page.goto(origin);
      await read.seen;
      const place = (selector) => page.locator(selector).first().boundingBox();
      const before = {
        label: await place(".identity-label-pending"),
        mode: await place(".workspace-mode"),
      };
      await page.screenshot({ path: join(shots, `header-${width}-before.png`), clip: { x: 0, y: 0, width, height: 64 } });
      read.release();
      await opening;
      await page.locator(".identity-label").waitFor();
      const after = {
        label: await place(".identity-label"),
        mode: await place(".workspace-mode"),
      };
      await page.screenshot({ path: join(shots, `header-${width}-after.png`), clip: { x: 0, y: 0, width, height: 64 } });
      console.log(`header at ${width}: ${JSON.stringify({ before, after })}`);
      // The kept place and the label have one size and one line, so the label itself moves
      // nothing. The workspace mode's own words change once the session is read ("Synthetic
      // workspace" becomes "Local · synthetic"), as they do today; that is reported, not judged.
      assert.deepEqual(
        [after.label.width, after.label.height, after.label.y],
        [before.label.width, before.label.height, before.label.y],
        `${width}: the label takes exactly the place that was kept`,
      );
      await page.context().close();
    }
  });

  await part("1: what a person sees while the page reloads after a switch", async () => {
    for (const [outcome, code, expected] of [
      ["accepted", "synthetic-developer-switch", "developer"],
      ["refused", "synthetic-nobody-at-all", "analyst"],
    ]) {
      const page = await signIn("analyst");
      // Every screen each document of this page shows, from before its first paint: an observer
      // installed before any of the page's own scripts runs is told of every change to the
      // document and reports the screen it now shows. Reports outlive the reload.
      const screens = [];
      let watching = false;
      let started = 0;
      let arrived;
      const reloadedShows = new Promise((resolve) => (arrived = resolve));
      let firstDocument = null;
      await page.exposeBinding("__screen", (_source, { doc, screen, label }) => {
        if (!watching) {
          firstDocument = doc;
          return;
        }
        const last = screens.at(-1);
        if (!last || last.doc !== doc || last.screen !== screen || last.label !== label)
          screens.push({ doc, screen, label, at: Date.now() - started });
        if (doc !== firstDocument && screen === "workspace" && label === expected) arrived();
      });
      await page.addInitScript(() => {
        const doc = String(performance.timeOrigin);
        const report = () => {
          const heading = document.querySelector("main.loading-page h1")?.textContent ?? "";
          const label = document.querySelector(".identity-label")?.textContent ?? "";
          const screen =
            heading === "Sign in to Workflow Studio"
              ? "sign-in"
              : heading === "Opening your workspace"
                ? "opening"
                : heading
                  ? `other: ${heading}`
                  : label
                    ? "workspace"
                    : "blank";
          window.__screen({ doc, screen, label });
        };
        new MutationObserver(report).observe(document, {
          childList: true,
          subtree: true,
          characterData: true,
          attributes: true,
        });
        report();
      });
      await page.goto(`${origin}/#/workflows/ticket-desk`);
      await page.locator(".identity-label").getByText("analyst", { exact: true }).waitFor({ timeout: 30000 });
      await page.waitForTimeout(300);
      watching = true;
      started = Date.now();
      await startSwitch(page, code);
      await within(reloadedShows, 30000, "the reloaded page to show who is signed in");
      const shown = Date.now() - started;
      await page.waitForTimeout(300);
      const reloaded = screens.filter((item) => item.doc !== firstDocument);
      const seen = reloaded.map((item) => `${item.screen}${item.label ? ` (${item.label})` : ""} +${item.at} ms`);
      const left = reloaded[0]?.at;
      console.log(
        `reload after a switch ${outcome}: ${shown} ms from the click to the label; old screen until +${left} ms; then ${JSON.stringify(seen)}`,
      );
      assert.equal(screens.some((item) => item.screen === "sign-in"), false, `${outcome}: no sign-in page flashes`);
      assert.deepEqual(
        [...new Set(reloaded.map((item) => item.screen))].filter((screen) => !["blank", "opening", "workspace"].includes(screen)),
        [],
        `${outcome}: only the loading page comes between`,
      );
      if (outcome === "refused")
        await page.getByRole("dialog", { name: "Switch synthetic identity" }).getByText("Enter a current fixture access code.").waitFor();
      await page.context().close();
    }
  });

  await part("1: the sign-in steps of pricing-rehearsal and demo-walkthrough, for all six roles", async () => {
    const seen = [];
    for (const role of ["analyst", "release-owner", "requester", "reviewer", "developer", "rule-owner"]) {
      // Its own context, with a session read slowed as a real server's might be.
      const page = await signIn("anonymous", undefined, { sessionDelay: 250 });
      page.on("console", (message) => {
        if (message.type() === "error") seen.push({ role, kind: "console-error" });
      });
      page.on("requestfailed", (request) => {
        if (request.failure()?.errorText !== "net::ERR_ABORTED")
          seen.push({ role, kind: "request-failed", path: new URL(request.url()).pathname });
      });
      page.on("response", (response) => {
        if (response.status() >= 400)
          seen.push({ role, kind: "http-error", status: response.status(), path: new URL(response.url()).pathname });
      });
      await page.goto(origin);
      await page.getByRole("heading", { name: "Sign in to Workflow Studio", exact: true }).waitFor({ timeout: 30000 });
      await button(page, "Switch fixture identity").click();
      const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
      await dialog.getByLabel("Fixture access code").fill(`synthetic-${role}-switch`);
      await button(dialog, "Use fixture identity").click();
      await dialog.waitFor({ state: "hidden", timeout: 30000 });
      // The next step in both scripts.
      assert.equal(await page.locator(".identity-label").innerText(), role, role);
      await page
        .getByRole("navigation", { name: "Workspace views" })
        .getByRole("button", { name: "Builder", exact: true })
        .waitFor({ timeout: 30000 });
      await page.context().close();
    }
    console.log(`sign-in diagnostics: ${JSON.stringify(seen)}`);
    assert.deepEqual(seen.filter((item) => item.kind !== "http-error"), [], "no console errors or failed requests");
  });

  await part("a draft missing a required block shows the server's problems where they belong", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/ticket-broken`);
    await typeHeading(page).waitFor({ timeout: 30000 });
    const summary = block(page, "AI summary (draft)");
    await summary
      .getByText(/'Draft a ticket summary' is not connected the way a ticket review requires\./)
      .waitFor();
    assert.match(await block(page, "Review").innerText(), /This draft has no Review block\./);
    // The missing block's problem is shown on the row of the block that is missing.
    await block(page, "Review")
      .getByText("This ticket review has no Review block. Every ticket review needs one. Add the Review block and connect it.")
      .waitFor();
    // With a required block missing, the optional block cannot be changed here.
    assert.equal(await button(page, "Remove AI summary (draft)").isDisabled(), true);
    await page.context().close();
  });

  /** Runs a helper on the same throwaway store, in turn with every request to the Studio. */
  const inStore = (script, args) => {
    const done = queue.then(
      () =>
        new Promise((resolve, reject) => {
          execFile(
            python,
            [fromHere(script), store, ...args],
            { cwd: worktree, env: environment, encoding: "utf8", timeout: 120000 },
            (error, stdout, stderr) =>
              error ? reject(new Error(stderr || error.message)) : resolve(JSON.parse(stdout)),
          );
        }),
    );
    queue = done.catch(() => undefined);
    return done;
  };
  /** Sets, or with null clears, one synthetic setting the fixture reads from the store. */
  const synthetic = async (name, value) => {
    await queue;
    if (value === null) await rm(join(store, name), { force: true });
    else await writeFile(join(store, name), value);
  };

  await part("PC-03: on a synthetic clock, a waiting review whose source changed, aged or was read again", async () => {
    const reviewer = await signIn("reviewer");
    try {
      // The source is observed 30 minutes before now, so its evidence reaches the hour it may
      // be used for half an hour before the review itself expires.
      const observed = new Date(Date.now() - 30 * 60 * 1000).toISOString();
      const setup = await inStore("./certified-type-aging.py", [observed]);
      const sent = await studio(
        "requester",
        "POST",
        "/api/submissions",
        JSON.stringify({ release_id: setup.release_id, inputs: setup.inputs, idempotency_key: "aging-request-0001" }),
      );
      assert.equal(sent.status, 202, JSON.stringify(sent.body));
      const run = await studio("requester", "GET", `/api/runs/${sent.body.id}`);
      assert.equal(run.body.status, "awaiting_review");
      const reviewId = run.body.approval.review_id;
      const before = (await studio("reviewer", "GET", `/api/review-status/${reviewId}`)).body;
      assert.equal(before.can_decide, true);
      assert.ok(Date.parse(before.evidence_valid_until) < Date.parse(before.expires_at), JSON.stringify(before));
      const packetRecord = (await studio("reviewer", "GET", `/api/reviews/${reviewId}`)).body;
      const decide = (key) =>
        studio(
          "reviewer",
          "POST",
          `/api/reviews/${reviewId}/decisions`,
          JSON.stringify({
            packet_digest: packetRecord.packet_digest,
            decision: "approve",
            reason: "Checked the synthetic supplier record.",
            idempotency_key: key,
          }),
        );

      // A source that changed after the packet was made: the review cannot be decided, and the
      // reviewer is told so before deciding, without being told it is old. The decision sent
      // anyway is refused as superseded, and the review stays waiting.
      await synthetic("synthetic-source", "moved-synthetic-version");
      const moved = (await studio("reviewer", "GET", `/api/review-status/${reviewId}`)).body;
      assert.deepEqual([moved.can_decide, moved.blocker], [false, null]);
      await reviewer.goto(`${origin}/#/reviews/${reviewId}`);
      const packet = reviewer.getByRole("article", { name: "Selected review packet" });
      await packet.getByLabel("Decision reason").fill("Checked the synthetic supplier record.");
      await packet
        .getByText("This request cannot be decided right now. Refresh reviews to check again.")
        .waitFor({ timeout: 30000 });
      assert.equal(await button(packet, "Approve packet").isDisabled(), true);
      assert.equal(await packet.getByText(/too old/).count(), 0);
      const superseded = await decide("aging-decision-0001");
      assert.deepEqual([superseded.status, superseded.body?.code], [409, "review_superseded"]);
      assert.equal((await studio("reviewer", "GET", `/api/reviews/${reviewId}`)).body.status, "pending");
      await synthetic("synthetic-source", null);

      // On a clock between the evidence's limit and the review's expiry, a source that answers
      // again with the time it had: the evidence stays too old, so the reviewer is told before
      // deciding and no decision is taken, though the worker reads the source again.
      const at = new Date(
        (Date.parse(before.evidence_valid_until) + Date.parse(before.expires_at)) / 2,
      ).toISOString();
      await synthetic("synthetic-source", "@same");
      await synthetic("synthetic-clock", at);
      for (const _read of [1, 2]) {
        const aged = (await studio("reviewer", "GET", `/api/review-status/${reviewId}`)).body;
        assert.deepEqual([aged.blocker, aged.can_decide], ["evidence_stale", false]);
      }
      await reviewer.reload();
      await packet
        .getByText("The evidence for this request is now too old to approve. The requester must submit it again.")
        .first()
        .waitFor({ timeout: 30000 });
      assert.equal(await button(packet, "Approve packet").isDisabled(), true);
      const refusedAged = await decide("aging-decision-0002");
      assert.deepEqual([refusedAged.status, refusedAged.body?.code], [409, "review_evidence_stale"]);
      assert.equal((await studio("reviewer", "GET", `/api/reviews/${reviewId}`)).body.status, "pending");

      // The fixture source read again gives a new time: the worker pins the waiting request to
      // it, and the same review can be decided again with nothing changed in its packet.
      await synthetic("synthetic-source", null);
      // The first stale answer scheduled a retry one minute later. Reads
      // before then must leave the packet blocked, even after source recovery.
      await synthetic("synthetic-clock", new Date(Date.parse(at) + 59_999).toISOString());
      const early = (await studio("reviewer", "GET", `/api/review-status/${reviewId}`)).body;
      assert.deepEqual([early.blocker, early.can_decide], ["evidence_stale", false]);
      const retryAt = new Date(Date.parse(at) + 60_000).toISOString();
      assert.ok(Date.parse(retryAt) < Date.parse(before.expires_at));
      await synthetic("synthetic-clock", retryAt);
      await studio("reviewer", "GET", `/api/review-status/${reviewId}`);
      const refreshed = (await studio("reviewer", "GET", `/api/review-status/${reviewId}`)).body;
      assert.deepEqual([refreshed.blocker, refreshed.can_decide], [null, true], JSON.stringify(refreshed));
      assert.ok(Date.parse(refreshed.evidence_valid_until) > Date.parse(retryAt));
      assert.equal((await studio("reviewer", "GET", `/api/reviews/${reviewId}`)).body.packet_digest, packetRecord.packet_digest);
      await reviewer.reload();
      await packet.getByLabel("Decision reason").fill("Checked the synthetic supplier record.");
      await button(packet, "Approve packet").waitFor();
      assert.equal(await button(packet, "Approve packet").isDisabled(), false);
      assert.equal(await packet.getByText(/too old/).count(), 0);
    } finally {
      await synthetic("synthetic-source", null);
      await synthetic("synthetic-clock", null);
      await reviewer.context().close();
    }
  });

  await part("Python-created ticket workflows open for inspection in Builder", async () => {
    const pythonDraft = await studio(
      "analyst", "POST", "/api/workflow-types/ticket-review/workflows",
      JSON.stringify({ id: "ticket-sdk", name: "Python ticket desk", optional: ["summary"] }),
      null, "python",
    );
    assert.equal(pythonDraft.status, 201);
    assert.equal(pythonDraft.body.authoring_surface, "python");
    const page = await signIn("analyst");
    try {
      await page.goto(`${origin}/#/workflows/ticket-sdk`);
      await page.getByText("This workflow was created in Python.", { exact: false }).waitFor();
      const name = page.getByRole("textbox", { name: "Workflow name", exact: true });
      assert.ok(await name.isDisabled());
      assert.equal(await button(page, "Save draft").count(), 0);
    } finally {
      await page.context().close();
    }
  });

  await part("an analyst still cannot edit a workflow that is not a certified type", async () => {
    const page = await signIn("analyst");
    await page.goto(`${origin}/#/workflows/plain-flow`);
    await page.getByRole("heading", { name: "Plain service flow", level: 1 }).waitFor({ timeout: 30000 });
    await page
      .getByText("Your role can build certified workflow types only. This workflow is read-only.")
      .waitFor();
    assert.equal(await button(page, "Save draft").isDisabled(), true);
    assert.equal(await typeHeading(page).count(), 0);
    await page.context().close();
  });

  const journeys = { signIn, studio, button, origin, answers, answered, shots };
  await part("P04: Builder submits an invoice review and independent people decide", () =>
    checkInvoiceReview(journeys),
  );
  await part("P03: compare a saved pricing draft and trace the first change by keyboard", () =>
    checkPricingComparison(journeys),
  );
} finally {
  closing = true;
  await browser?.close();
  await queue;
  try {
    if (fixture) {
      fixture.child.stdin.end();
      await within(fixture.closed, 5000, "the Studio fixture to close");
    }
  } finally {
    fixture?.child.kill();
    if (store) await rm(store, { recursive: true, force: true });
  }
}

assert.deepEqual(errors, [], "no page errors");
if (failures.length) {
  console.error(failures.join("\n"));
  process.exit(1);
}
console.log("PASS certified type journey on the ticket review");
