// Rehearsal of one certified type on a real Studio. Run by scripts/type_demo_rehearsal.py
// against a fresh, already-running loopback --demo.
// Usage: node studio-ui/tests/type-rehearsal.browser.mjs http://127.0.0.1:PORT \
//          --plan PLAN.json --evidence DIRECTORY
// Send the role-to-code JSON object on stdin through the in-memory controller.
//
// The plan is written by the controller from the type's own pack: the type's ID, the example
// cases to request, which optional parts the type has, and every step to run, by number and
// name. The controller refuses a type this script cannot rehearse before anything starts.
// What the screens are expected to say is read from the Studio through the API and compared
// with what each screen shows. Each step saves a screenshot or a JSON file. Where a screen
// gives no way to try something, the step says so in its JSON file and tries it through the
// API, in the session of the same signed-in role. A step the type has no part for is
// reported as not applicable, never as passed.
import assert from "node:assert/strict";
import {
  constants,
  copyFileSync,
  lstatSync,
  readFileSync,
  writeFileSync,
} from "node:fs";
import { join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const roles = [
  "analyst",
  "release-owner",
  "requester",
  "reviewer",
  "developer",
];
const confirmWords = "I have read the summary and it does what I meant";
const submitted = "Submitted, waiting for activation";
const outcomeWords = { approved: "Approved", returned: "Returned" };
const draftNote =
  "Written by AI and shown for the review. It was left out of the saved result.";
// The summary's sections, as the screens title them.
const summarySections = [
  ["reads", "What it reads"],
  ["ai_drafts", "What AI drafts"],
  ["rules", "Which rules apply"],
  ["decides", "Who decides"],
  ["saves", "What is saved"],
  ["access", "Access it needs"],
  ["connections", "How the blocks connect"],
];
// How one decision is worded where a run is listed, summarised and stepped through.
const decided = {
  approved: {
    press: "Approve packet",
    recorded: "Approval recorded",
    run: "completed",
    listed: "Completed",
    summarised: "Run completed",
  },
  returned: {
    press: "Reject packet",
    recorded: "Rejection recorded",
    run: "rejected",
    listed: "Rejected",
    summarised: "Review rejected",
  },
};
const suspended = (held) =>
  `This version was suspended. ${held} until a release owner restores and activates the version.`;

const steps = [];
// Everything a page did that a person would not expect: errors, failed and refused requests.
const diagnostics = [];
// Every API request a page sent, in order. The sign-in request is logged without its body.
const sent = [];
const pending = [];
const pages = new Map();
let stage = "validate rehearsal inputs";
let browser;
let codes = {};
let workflowId = "";
let archive = "";
let failure = null;

const redact = (value) =>
  Object.values(codes).reduce(
    (text, code) => text.split(code).join("[redacted]"),
    String(value),
  );
const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const heading = (scope, name) =>
  scope.getByRole("heading", { name, exact: true });
const region = (scope, name) =>
  scope.getByRole("region", { name, exact: true });
const text = (scope, value) => scope.getByText(value, { exact: true });
const view = (page, name) =>
  button(page.getByRole("navigation", { name: "Workspace views" }), name);
const squeezed = (value) => value.replace(/\s+/g, " ").trim();
const lines = async (scope) =>
  (await scope.locator("li").allInnerTexts()).map(squeezed);

function option(name, fallback) {
  const at = process.argv.indexOf(name);
  return at > 2 && process.argv[at + 1] ? process.argv[at + 1] : fallback;
}

try {
  const supplied = process.argv[2] ?? "";
  assert.match(supplied, /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/?$/);
  const origin = new URL(supplied).origin;
  assert.ok(Number(new URL(origin).port) >= 1024);
  const scratch = fileURLToPath(new URL("../../.demo-tmp", import.meta.url));
  const evidence = resolve(option("--evidence", ""));
  assert.ok(evidence.startsWith(scratch + sep));
  assert.ok(lstatSync(evidence).isDirectory());
  const plan = JSON.parse(readFileSync(resolve(option("--plan", "")), "utf8"));
  const typeId = plan.type;
  assert.match(typeId, /^[a-z][a-z0-9._-]{0,63}$/);
  assert.ok(Array.isArray(plan.steps) && plan.steps.length);
  assert.ok(!process.stdin.isTTY);
  codes = JSON.parse(readFileSync(0, "utf8"));
  assert.ok(
    roles.every(
      (role) =>
        typeof codes[role] === "string" && /^[\w-]{16,130}$/.test(codes[role]),
    ),
  );
  assert.equal(new Set(roles.map((role) => codes[role])).size, roles.length);

  // Steps and evidence ----------------------------------------------------------------------

  let current;
  const prefix = () => `step${String(current.number).padStart(2, "0")}`;
  /** Saves a JSON file for the current step, with no access code in it. */
  const save = (slug, value) => {
    const file = `${prefix()}-${slug}.json`;
    writeFileSync(
      join(evidence, file),
      redact(JSON.stringify(value, null, 2)) + "\n",
      { flag: "wx" },
    );
    current.files.push(file);
  };
  /** Saves a screenshot for the current step: the whole page unless told otherwise. */
  const shot = async (page, slug, fullPage = true) => {
    const file = `${prefix()}-${slug}.png`;
    await page
      .waitForLoadState("networkidle", { timeout: 4000 })
      .catch(() => {});
    // A whole-page picture is taken from the top, so the fixed header is drawn once.
    if (fullPage) await page.evaluate(() => window.scrollTo(0, 0));
    await page.screenshot({ path: join(evidence, file), fullPage });
    current.files.push(file);
  };
  /** The next step the plan lists, which must be the one asked for. */
  const begin = (key) => {
    const next = plan.steps[steps.length];
    assert.equal(next?.key, key, "the steps run in the order the plan lists");
    stage = next.name;
    current = {
      number: next.number,
      key,
      name: next.name,
      status: "failed",
      files: [],
      api: [],
      expected: [],
    };
    steps.push(current);
  };
  /**
   * One numbered step. What it did through the API is saved with it. It fails if a page met
   * an error or a refusal the step did not say, exactly, that it expects.
   */
  async function step(key, run) {
    begin(key);
    const from = diagnostics.length;
    const notes = [];
    try {
      await run((note) => notes.push(note));
      await Promise.allSettled(pending.splice(0));
      const met = diagnostics.slice(from);
      for (const wanted of current.expected) {
        const matching = met.filter((item) => item.expected === wanted);
        assert.equal(
          matching.length,
          wanted.times,
          `expected ${wanted.times} of ${wanted.method} ${wanted.path} ${wanted.status} ${wanted.code}`,
        );
      }
      assert.deepEqual(
        met.filter((item) => !item.expected),
        [],
        "a page met an error or a refusal this step does not expect",
      );
      current.status = "passed";
    } finally {
      // Kept for a step that failed, too: it shows how far the step got.
      if (current.api.length || notes.length || current.expected.length)
        save("api", {
          notes,
          calls: current.api,
          refusals_a_screen_was_expected_to_meet: current.expected,
        });
    }
  }
  /** A step this type has no part for. It is reported as such, with the reason, never as passed. */
  function notApplicable(key, reason) {
    begin(key);
    save("not-applicable", { step: current.name, reason });
    current.status = "not_applicable";
  }
  /**
   * A refusal one page is expected to receive in this step: the exact route, method, status
   * and code, and how many times. Anything else a page is refused fails the step.
   */
  const expectRefusal = (wanted) => current.expected.push(wanted);

  /**
   * One request to the Studio in the session of the role signed in on `page`, for what the
   * screens give no way to try, and to read what the Studio holds. It is recorded with the step.
   */
  async function call(page, method, path, body) {
    const request = page.context().request;
    const session = await (await request.get(`${origin}/api/session`)).json();
    const response = await request.fetch(`${origin}${path}`, {
      method,
      headers: {
        "x-studio-csrf": session.csrf,
        "content-type": "application/json",
      },
      data: body === undefined ? undefined : JSON.stringify(body),
    });
    let answer = null;
    try {
      answer = await response.json();
    } catch {
      // An answer with no JSON body is recorded by its status alone.
    }
    const record = {
      role: session.subject,
      method,
      path,
      status: response.status(),
    };
    if (response.status() >= 400)
      Object.assign(record, { code: answer?.code, message: answer?.message });
    current.api.push(record);
    return { status: response.status(), body: answer };
  }
  const refused = (answer, status, code) =>
    assert.deepEqual([answer.status, answer.body?.code], [status, code]);
  const accepted = (answer, status = 200) => {
    assert.equal(answer.status, status, JSON.stringify(answer.body));
    return answer.body;
  };

  // The browser -----------------------------------------------------------------------------

  stage = "launch isolated browser";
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

  /** A new isolated context signed in as one role. `label` tells two pages of a role apart. */
  async function signIn(role, label = role) {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 1100 },
      serviceWorkers: "block",
      acceptDownloads: true,
    });
    context.setDefaultTimeout(15_000);
    context.setDefaultNavigationTimeout(15_000);
    const page = await context.newPage();
    // Browser exception text and console text are not kept: they can include credentials.
    const note = (entry) =>
      diagnostics.push({ page: label, step: current?.number, ...entry });
    page.on("pageerror", () => note({ kind: "page-error" }));
    page.on("request", (request) => {
      const url = new URL(request.url());
      if (url.origin !== origin)
        note({ kind: "off-origin-request", method: request.method() });
      else if (url.pathname.startsWith("/api/")) {
        const entry = {
          page: label,
          method: request.method(),
          path: url.pathname,
        };
        // The sign-in request carries the access code, so its body is never read.
        if (url.pathname !== "/api/session/identity") {
          try {
            entry.body = request.postDataJSON() ?? undefined;
          } catch {
            entry.body = undefined;
          }
        }
        sent.push(entry);
      }
    });
    page.on("requestfailed", (request) => {
      if (request.failure()?.errorText !== "net::ERR_ABORTED")
        note({ kind: "request-failed", method: request.method() });
    });
    page.on("response", (response) => {
      if (response.status() < 400) return;
      const path = new URL(response.url()).pathname;
      const stepNow = current;
      const entry = {
        kind: "http-error",
        step: stepNow?.number,
        method: response.request().method(),
        path,
        status: response.status(),
      };
      pending.push(
        response
          .json()
          .catch(() => null)
          .then((body) => {
            entry.code = body?.code;
            entry.expected = stepNow?.expected?.find(
              (wanted) =>
                wanted.page === label &&
                wanted.method === entry.method &&
                wanted.path === entry.path &&
                wanted.status === entry.status &&
                wanted.code === entry.code,
            );
            note(entry);
          }),
      );
    });
    await page.goto(origin);
    await heading(page, "Sign in to Workflow Studio").waitFor();
    await button(page, "Switch fixture identity").click();
    const dialog = page.getByRole("dialog", {
      name: "Switch synthetic identity",
    });
    await dialog.getByLabel("Fixture access code").fill(codes[role]);
    await button(dialog, "Use fixture identity").click();
    await dialog.waitFor({ state: "hidden" });
    assert.equal(await page.locator(".identity-label").innerText(), role);
    await view(page, "Builder").waitFor();
    pages.set(label, page);
    return page;
  }
  /** Opens one address afresh, as a person who follows a link does. */
  const open = async (page, hash) => {
    await page
      .waitForLoadState("networkidle", { timeout: 4000 })
      .catch(() => {});
    await page.goto("about:blank");
    await page.goto(`${origin}/${hash}`);
    await page.locator(".identity-label").waitFor();
  };
  const choose = async (page, scope, name, value) => {
    await scope.getByRole("combobox", { name, exact: true }).click();
    await page.getByRole("option", { name: value, exact: true }).click();
  };
  /** What one page sent to the API since `from` entries had been logged. */
  const sentBy = (label, from) =>
    sent.slice(from).filter((entry) => entry.page === label);

  stage = "sign in as each role";
  const analyst = await signIn("analyst");
  const developer = await signIn("developer");
  const owner = await signIn("release-owner");
  const requester = await signIn("requester");
  const reviewer = await signIn("reviewer");
  await Promise.allSettled(pending.splice(0));
  assert.deepEqual(diagnostics, [], "signing in met no error and no refusal");

  // The type, as the Studio describes it ------------------------------------------------------

  stage = "read the type";
  current = { number: 0, name: stage, files: [], api: [], expected: [] };
  const type = accepted(
    await call(analyst, "GET", `/api/workflow-types/${typeId}`),
  );
  const { label, noun, roles: blocks } = type.definition;
  assert.equal(type.definition.id, typeId);
  assert.deepEqual(
    type.pin,
    plan.pin,
    "the Studio offers the type that was planned",
  );
  const roleLabel = (role) =>
    role.ai_draft ? `${role.label} (draft)` : role.label;
  const optional = blocks.filter((role) => !role.required);
  const draftRole = blocks.find((role) => role.ai_draft);
  const reviewRole = blocks.find((role) => role.kind === "review");
  const saveRole = blocks.find((role) => role.kind === "publish");
  const ruleRole = blocks.find((role) => role.kind === "logic");
  assert.equal(!!draftRole, plan.applicable.draft);
  assert.equal(!!ruleRole, plan.applicable.rule);
  workflowId = `rehearsal-${typeId}`;
  const workflowName = `${label} rehearsal`.slice(0, 80);
  const workflowHash = `#/workflows/${workflowId}`;
  const draftRoute = (spec) =>
    `/api/${spec.schema_version === 4 ? "logic/workflows" : "workflows"}/${spec.id}`;
  const validateRoute = (spec) =>
    spec.schema_version === 4 ? "/api/logic/validate" : "/api/validate";
  const cases = (page) => region(page, "Example cases");
  const releasePanel = (page) => region(page, "Release for activation");
  const results = (scope) => region(scope, "Case results").locator("tbody tr");
  /** One case's row. Case names can begin alike, so the row is found by its whole name. */
  const resultRow = (scope, name) =>
    results(scope).filter({
      has: scope.page().getByRole("rowheader", { name, exact: true }),
    });
  const requestPanel = (page) => region(page, `${label} request`);
  const requestStatus = (page) => region(page, `${label} request status`);
  const packet = (page) =>
    page.getByRole("article", { name: "Selected review packet" });
  /** Another draft of the type, made through the API to be changed in a way no screen offers. */
  const scratchDraft = async (suffix) =>
    accepted(
      await call(analyst, "POST", `/api/workflow-types/${typeId}/workflows`, {
        id: `${workflowId}-${suffix}`,
        name: `${workflowName} ${suffix}`.slice(0, 80),
        optional: optional.map((role) => role.role),
      }),
      201,
    );
  const node = (spec, role) => spec.nodes.find((item) => item.id === role.node);
  const versionsOf = async (id) =>
    accepted(await call(analyst, "GET", "/api/releases")).filter(
      (item) => item.workflow_id === id,
    );
  // A workflow of no type, saved by the developer, who alone may build one.
  const plainId = `${workflowId}-plain`;
  /** Opens one published version of a rule in the rule editor's dialog. */
  const openRule = async (page, opener, ruleId, version) => {
    await opener.click();
    const dialog = page.getByRole("dialog", { name: "Custom logic" });
    await dialog.getByLabel("Rule", { exact: true }).selectOption(ruleId);
    await dialog
      .getByLabel("Published version", { exact: true })
      .selectOption(String(version));
    return dialog.getByRole("region", {
      name: "Version approval",
      exact: true,
    });
  };

  /** The summary a screen shows is, line for line, the one the Studio holds. */
  const assertSummary = async (scope, stored) => {
    const shown = region(scope, "Plain-language summary");
    await shown.waitFor();
    assert.equal(
      squeezed(await shown.locator("h4").first().innerText()),
      stored.name,
    );
    if (stored.description)
      assert.equal(
        squeezed(await shown.locator("> p").first().innerText()),
        squeezed(stored.description),
      );
    for (const [key, title] of summarySections) {
      const section = shown.locator("section", {
        has: scope
          .page()
          .getByRole("heading", { name: title, exact: true, level: 5 }),
      });
      assert.deepEqual(await lines(section), stored[key].map(squeezed), title);
    }
    const settings = shown.locator("details");
    assert.equal(await settings.count(), stored.blocks.length);
    for (const [index, block] of stored.blocks.entries()) {
      const item = settings.nth(index);
      assert.equal(
        squeezed(await item.locator("summary").innerText()),
        block.label,
      );
      assert.deepEqual(
        await lines(item),
        block.settings.map(squeezed),
        block.label,
      );
    }
  };
  /** The case results a screen shows are, row for row, the run the Studio holds. */
  const assertResults = async (scope, run) => {
    assert.equal(await results(scope).count(), run.results.length);
    for (const result of run.results) {
      const row = resultRow(scope, result.name);
      const shown = squeezed(await row.innerText());
      assert.ok(shown.includes(result.passed ? "Passed" : "Failed"), shown);
      assert.equal(shown.includes("Passed"), result.passed, shown);
      const cells = (await row.locator("td").allInnerTexts()).map(squeezed);
      assert.ok(
        cells.includes(
          `${outcomeWords[result.actual_outcome]} (expected ${outcomeWords[result.expected_outcome]})`,
        ),
        shown,
      );
      for (const field of type.observed)
        assert.ok(
          cells.includes(
            `${result.observed[field.name] ?? "None"} (expected ${result.expected[field.name] ?? "Not stated"})`,
          ),
          shown,
        );
    }
  };

  // T2 -----------------------------------------------------------------------------------------

  await step("build", async () => {
    await view(analyst, "Builder").click();
    await button(analyst, "New workflow").click();
    const dialog = analyst.getByRole("dialog", { name: "New workflow" });
    await dialog.getByRole("radio", { name: label, exact: true }).check();
    for (const role of optional)
      await dialog
        .getByRole("checkbox", { name: roleLabel(role), exact: true })
        .check();
    await dialog
      .getByRole("textbox", { name: "Workflow name" })
      .fill(workflowName);
    await dialog.getByRole("textbox", { name: "Workflow ID" }).fill(workflowId);
    await button(dialog, "Create draft").click();
    await dialog.waitFor({ state: "hidden" });
    await analyst.waitForURL((url) => url.hash === workflowHash);
    await heading(analyst, `${label} blocks`).waitFor();
    const list = analyst.getByRole("list", {
      name: `${label} blocks`,
      exact: true,
    });
    assert.deepEqual(
      await list.getByRole("heading", { level: 4 }).allInnerTexts(),
      blocks.map(roleLabel),
    );
    await text(
      analyst,
      "The server found no problems with this draft.",
    ).waitFor();
    assert.equal(
      await analyst
        .getByRole("textbox", { name: "Workflow name", exact: true })
        .inputValue(),
      workflowName,
    );
    await shot(analyst, "builder");
    const draft = accepted(
      await call(analyst, "GET", `/api/workflows/${workflowId}`),
    );
    assert.deepEqual(draft.spec.certified_type, plan.pin);
    assert.equal(draft.spec.name, workflowName);
    assert.deepEqual(
      draft.spec.nodes.map((item) => item.id).sort(),
      blocks.map((role) => role.node).sort(),
    );
    save("draft", {
      workflow_id: draft.spec.id,
      name: draft.spec.name,
      certified_type: draft.spec.certified_type,
      revision: draft.revision,
      blocks: draft.spec.nodes.map((item) => ({
        id: item.id,
        kind: item.kind,
        label: item.label,
      })),
    });
  });

  // T3 -----------------------------------------------------------------------------------------

  const builderLimit =
    "The builder for a certified type offers no control that connects blocks or removes a required block, so the change is made through the API and the refusal is then read on the screen.";
  /** Changes a draft in a way no screen offers and shows that the Studio refuses it. */
  const refuse = async (suffix, change, code) => {
    const draft = await scratchDraft(suffix);
    const spec = structuredClone(draft.spec);
    change(spec);
    const checked = accepted(
      await call(analyst, "POST", validateRoute(spec), spec),
    );
    assert.equal(checked.valid, false);
    const issue = checked.issues.find((item) => item.code === code);
    assert.ok(
      issue,
      `expected ${code} among ${checked.issues.map((item) => item.code)}`,
    );
    const saved = accepted(
      await call(analyst, "PUT", draftRoute(spec), {
        spec,
        revision: draft.revision,
      }),
    );
    refused(
      await call(analyst, "POST", `/api/workflows/${spec.id}/publish`, {
        revision: saved.revision,
      }),
      422,
      "invalid_workflow",
    );
    assert.deepEqual(await versionsOf(spec.id), []);
    await open(analyst, `#/workflows/${spec.id}`);
    const builder = region(analyst, `${label} blocks`);
    await builder
      .getByText(/^The server found [0-9]+ problems? with this draft\.$/)
      .waitFor();
    await text(builder, issue.message).first().waitFor();
    // With the draft refused, nothing on the screen submits it.
    const submit = button(analyst, "Submit for activation");
    if (await submit.count()) assert.equal(await submit.isDisabled(), true);
    await shot(analyst, suffix);
    save("refused-draft", {
      workflow_id: spec.id,
      refused_with: code,
      message: issue.message,
      at_submission: "invalid_workflow",
    });
  };
  if (draftRole)
    await step("draft_refused", async (note) => {
      note(builderLimit);
      const catalog = accepted(await call(analyst, "GET", "/api/catalog"));
      const operation = catalog.find(
        (item) => item.operation.id === draftRole.operation,
      )?.operation;
      assert.ok(operation?.outputs?.length);
      await refuse(
        "draft-saved",
        (spec) => {
          node(spec, saveRole).bindings.rehearsal_draft = {
            source: draftRole.node,
            field: operation.outputs[0].name,
          };
        },
        "draft_authority",
      );
    });
  else
    notApplicable(
      "draft_refused",
      "This type has no AI draft block, so there is no AI text to wire to the saved result.",
    );
  await step("review_required", async (note) => {
    note(builderLimit);
    await refuse(
      "no-review",
      (spec) => {
        spec.nodes = spec.nodes.filter((item) => item.id !== reviewRole.node);
        spec.edges = spec.edges.filter(
          (edge) => ![edge.source, edge.target].includes(reviewRole.node),
        );
      },
      `${type.definition.code_prefix}_block_missing`,
    );
  });

  await step("uncertified", async (note) => {
    // In the browser the analyst is offered certified types only.
    await open(analyst, workflowHash);
    await button(analyst, "New workflow").click();
    const dialog = analyst.getByRole("dialog", { name: "New workflow" });
    await dialog.getByRole("radio", { name: label, exact: true }).waitFor();
    assert.equal(
      await dialog.getByRole("radio", { name: "Blank workflow" }).count(),
      0,
    );
    await text(
      dialog,
      "Your role can build certified workflow types only.",
    ).waitFor();
    await shot(analyst, "new-workflow-dialog", false);
    await button(dialog, "Cancel").click();
    await dialog.waitFor({ state: "hidden" });
    // A developer, who may, saves one. The analyst can open it and cannot change it.
    const plain = {
      id: plainId,
      name: "Rehearsal workflow of no type",
      description: "",
      schema_version: 1,
      inputs: [],
      example_input: {},
      nodes: [
        {
          id: "result",
          kind: "publish",
          label: "Save result",
          bindings: {},
          operation: null,
          equals: null,
          position: { x: 50, y: 0 },
        },
      ],
      edges: [],
    };
    const made = accepted(
      await call(developer, "PUT", `/api/workflows/${plain.id}`, {
        spec: plain,
        revision: 0,
      }),
    );
    await open(analyst, `#/workflows/${plain.id}`);
    await heading(analyst, plain.name).first().waitFor();
    await text(
      analyst,
      "Your role can build certified workflow types only. This workflow is read-only.",
    ).waitFor();
    assert.equal(await button(analyst, "Save draft").isDisabled(), true);
    await shot(analyst, "read-only");
    note(
      "The screen gives the analyst no way to save this workflow, so both saves are tried through the API.",
    );
    const over = await call(analyst, "PUT", `/api/workflows/${plain.id}`, {
      spec: { ...plain, name: "Changed by the analyst" },
      revision: made.revision,
    });
    const fresh = await call(
      analyst,
      "PUT",
      `/api/workflows/${plain.id}-analyst`,
      {
        spec: { ...plain, id: `${plain.id}-analyst` },
        revision: 0,
      },
    );
    refused(over, 403, "uncertified_workflow");
    refused(fresh, 403, "uncertified_workflow");
    const kept = accepted(
      await call(developer, "GET", `/api/workflows/${plain.id}`),
    );
    assert.equal(kept.spec.name, plain.name);
    assert.equal(kept.revision, made.revision);
    refused(
      await call(developer, "GET", `/api/workflows/${plain.id}-analyst`),
      404,
      "unavailable",
    );
  });

  // T2, continued -------------------------------------------------------------------------------

  let release;
  // What the analyst confirmed: the results and the summary, by the Studio's own digests.
  let confirmed;
  // The workflow as the activated version froze it.
  let frozen;
  await step("rehearse", async (note) => {
    await open(analyst, workflowHash);
    const panel = cases(analyst);
    const group = (index) =>
      panel.getByRole("group", { name: `Case ${index + 1}`, exact: true });
    await group(type.cases.length - 1).waitFor();
    assert.equal(
      await panel.getByRole("group", { name: /^Case [0-9]+$/ }).count(),
      type.cases.length,
    );
    const confirm = button(panel, confirmWords);
    const submit = button(panel, "Submit for activation");
    const ran = (count) =>
      panel
        .getByRole("status")
        .getByText(`Cases ran: ${count} of ${type.cases.length} passed.`)
        .waitFor({ timeout: 90_000 });
    const draft = accepted(
      await call(analyst, "GET", `/api/workflows/${workflowId}`),
    );
    const at = { revision: draft.revision };
    const held = async () =>
      accepted(
        await call(
          analyst,
          "GET",
          `/api/workflows/${workflowId}/cases?revision=${draft.revision}`,
        ),
      );
    const tryConfirm = (state, resultsDigest) =>
      call(analyst, "POST", `/api/workflows/${workflowId}/cases/confirm`, {
        ...at,
        results_digest: resultsDigest,
        summary_digest: state.summary.digest,
      });
    const trySubmit = () =>
      call(analyst, "POST", `/api/workflows/${workflowId}/publish`, at);
    note(
      "While the gate is not met the Confirm and Submit controls are disabled, so each is also tried through the API to show the Studio's own refusal.",
    );

    // Before any case has run: nothing can be confirmed or submitted.
    const before = await held();
    assert.deepEqual(
      [before.run ?? null, before.can_confirm, before.ready],
      [null, false, false],
    );
    assert.equal(await confirm.isDisabled(), true);
    assert.equal(await submit.isDisabled(), true);
    await assertSummary(panel, before.summary);
    refused(
      await tryConfirm(before, "0".repeat(64)),
      409,
      "type_results_changed",
    );
    refused(await trySubmit(), 409, "type_cases_required");

    // The gate needs three passing cases with an approval and a return among them. With
    // every case of one outcome expecting the other, none of that outcome passes.
    const approvals = type.cases.filter(
      (item) => item.expected_outcome === "approved",
    );
    const fewer =
      type.cases.length - approvals.length <= approvals.length
        ? "returned"
        : "approved";
    const other = fewer === "returned" ? "approved" : "returned";
    const flipped = type.cases
      .map((item, index) => ({ item, index }))
      .filter(({ item }) => item.expected_outcome === fewer);
    const expect = async (indexes, outcome) => {
      for (const index of indexes)
        await choose(
          analyst,
          group(index),
          "Expected outcome",
          outcomeWords[outcome],
        );
      await text(
        panel,
        "Cases changed. Run them again to update results.",
      ).waitFor();
      await button(panel, "Run cases").click();
    };
    await expect(
      flipped.map(({ index }) => index),
      other,
    );
    await ran(type.cases.length - flipped.length);
    const blocked = await held();
    assert.deepEqual([blocked.can_confirm, blocked.ready], [false, false]);
    await assertResults(panel, blocked.run);
    for (const { item } of flipped)
      assert.equal(
        blocked.run.results.find((result) => result.name === item.name).passed,
        false,
      );
    assert.equal(await confirm.isDisabled(), true);
    assert.equal(await submit.isDisabled(), true);
    for (const blocker of blocked.blockers)
      await text(panel, blocker).first().waitFor();
    refused(
      await tryConfirm(blocked, blocked.run.results_digest),
      409,
      "type_cases_failing",
    );
    refused(await trySubmit(), 409, "type_cases_required");
    await shot(analyst, "cases-failing");
    const observed = {
      before_any_run: { blockers: before.blockers },
      blocked: { failing: flipped.length, blockers: blocked.blockers },
    };
    if (flipped.length > 1) {
      // Recorded, not judged: what the gate answers while exactly one case still fails.
      await expect(
        flipped.slice(1).map(({ index }) => index),
        fewer,
      );
      await ran(type.cases.length - 1);
      const one = await held();
      observed.with_one_case_failing = {
        passed: one.run.results.filter((result) => result.passed).length,
        of: one.run.results.length,
        can_confirm: one.can_confirm,
        blockers: one.blockers,
      };
      note(
        `With one of ${type.cases.length} cases failing, the Studio answered can_confirm ${one.can_confirm}. This is recorded as observed and is not judged here.`,
      );
    }
    await expect([flipped[0].index], fewer);
    await ran(type.cases.length);

    // Every case passes, an approval and a return among them, and nothing is confirmed yet.
    const passing = await held();
    assert.equal(passing.run.results.length, type.cases.length);
    assert.ok(passing.run.results.every((result) => result.passed));
    assert.deepEqual(
      [
        ...new Set(passing.run.results.map((result) => result.actual_outcome)),
      ].sort(),
      ["approved", "returned"],
    );
    assert.deepEqual([passing.can_confirm, passing.ready], [true, false]);
    await assertResults(panel, passing.run);
    await assertSummary(panel, passing.summary);
    assert.equal(passing.summary.digest, before.summary.digest);
    await text(
      panel,
      "Read and confirm the summary for these results.",
    ).waitFor();
    assert.equal(await submit.isDisabled(), true);
    refused(await trySubmit(), 409, "type_cases_required");
    assert.deepEqual(await versionsOf(workflowId), []);
    await shot(analyst, "cases-passed");

    await confirm.click();
    await panel.getByText(/^Summary confirmed by analyst at /).waitFor();
    await text(panel, "Ready to submit for activation.").waitFor();
    const ready = await held();
    assert.equal(ready.ready, true);
    assert.deepEqual(
      [
        ready.confirmation.confirmed_by,
        ready.confirmation.results_digest,
        ready.confirmation.summary_digest,
      ],
      ["analyst", passing.run.results_digest, passing.summary.digest],
    );
    assert.equal(
      squeezed(
        await panel.getByText(/^Summary confirmed by analyst at /).innerText(),
      ),
      `Summary confirmed by analyst at ${ready.confirmation.confirmed_at}.`,
    );
    confirmed = {
      results_digest: passing.run.results_digest,
      summary_digest: passing.summary.digest,
      confirmed_at: ready.confirmation.confirmed_at,
    };
    await submit.click();
    await panel
      .getByText(/^Version [0-9]+ submitted for activation\.$/)
      .waitFor();
    const version = releasePanel(analyst);
    await text(version, submitted).waitFor();
    await text(
      version,
      "Your role cannot activate versions. A release owner activates this version after reading its evidence.",
    ).waitFor();
    assert.equal(await button(version, "Activate").count(), 0);
    await shot(analyst, "submitted");
    const listed = await versionsOf(workflowId);
    assert.equal(listed.length, 1);
    release = listed[0];
    note(
      "The analyst's screen shows no Activate control, so activation is tried through the API.",
    );
    refused(
      await call(analyst, "POST", `/api/releases/${release.id}/activate`),
      403,
      "permission_denied",
    );
    const standing = accepted(
      await call(analyst, "GET", `/api/releases/${release.id}/governance`),
    );
    assert.deepEqual(
      [standing.status, standing.publisher, standing.release_digest],
      ["published", "analyst", release.digest],
    );
    save("gate", observed);
    save("submitted-version", {
      release_id: release.id,
      version: release.version,
      release_digest: standing.release_digest,
      submitted_by: standing.publisher,
      status: standing.status,
      confirmed,
      results: passing.run.results.map((result) => ({
        name: result.name,
        passed: result.passed,
        outcome: result.actual_outcome,
        observed: result.observed,
      })),
    });
  });

  // T4 -----------------------------------------------------------------------------------------

  if (ruleRole)
    await step("rule", async (note) => {
      const main = accepted(
        await call(analyst, "GET", `/api/workflows/${workflowId}`),
      ).spec;
      const pin = node(main, ruleRole).logic;
      const rulePath = `/api/logic/definitions/${pin.id}`;
      const approvals = (page) =>
        call(page, "GET", "/api/logic/approvals?include_context=true");
      const entry = (rows, version) =>
        rows.find((row) => row.logic_id === pin.id && row.version === version);
      const before = entry(accepted(await approvals(developer)), pin.version);
      assert.equal(before.status, "approved");
      assert.equal(
        before.is_author,
        true,
        "The developer shipped this rule with the type.",
      );
      assert.notEqual(before.approved_by, "developer");
      note(
        `The type's rule version ${pin.version} arrived approved by ${before.approved_by} when the workspace was seeded, so the refusals are shown with a new version written by the same author.`,
      );
      const shipped = accepted(
        await call(developer, "GET", `${rulePath}/versions/${pin.version}`),
      );
      const definition = {
        ...shipped.definition,
        description: `${shipped.definition.description} Rehearsal revision.`,
      };
      const saved = accepted(
        await call(developer, "PUT", rulePath, {
          revision: 0,
          visibility: "shared",
          workflow_id: null,
          definition,
          case_reasons: {},
        }),
      );
      const at = { revision: saved.revision, digest: saved.digest };
      assert.equal(
        accepted(await call(developer, "POST", `${rulePath}/test`, at)).passed,
        true,
      );
      const next = accepted(
        await call(developer, "POST", `${rulePath}/publish`, at),
      );
      assert.ok(next.version > pin.version);
      assert.notEqual(next.digest, pin.digest);
      const waiting = entry(accepted(await approvals(developer)), next.version);
      assert.deepEqual(
        [waiting.status, waiting.is_author],
        ["unapproved", true],
      );
      // The author asks to approve their own version.
      const own = await call(
        developer,
        "POST",
        `${rulePath}/versions/${next.version}/approval`,
        { digest: next.digest },
      );
      refused(own, 403, "permission_denied");
      note(
        "permission_denied shows that the author's role lacks the right to approve rules. No demo role holds both rights, so this step does not reach the rule that a person may not approve their own version. That rule is proved by test_approval_checks_the_reader_author_and_digest_before_any_write, not by this step.",
      );
      assert.equal(
        entry(accepted(await approvals(developer)), next.version).status,
        "unapproved",
      );
      // A draft of the type whose rule block pins the new, unapproved version.
      note(
        "The builder for a certified type offers no control that changes the rule version a block pins, so the draft is changed through the API.",
      );
      const draft = await scratchDraft("new-rule");
      const spec = structuredClone(draft.spec);
      const block = node(spec, ruleRole);
      const definitions = { ...spec.logic_definitions };
      delete definitions[block.logic.digest];
      block.logic = { id: next.id, version: next.version, digest: next.digest };
      spec.logic_definitions = { ...definitions, [next.digest]: next };
      const kept = accepted(
        await call(analyst, "PUT", draftRoute(spec), {
          spec,
          revision: draft.revision,
        }),
      );
      const unapproved = await call(
        analyst,
        "POST",
        `/api/workflows/${spec.id}/publish`,
        {
          revision: kept.revision,
        },
      );
      refused(unapproved, 409, "rule_unapproved");
      assert.deepEqual(await versionsOf(spec.id), []);
      // On the author's screen the version waits, with no control that approves it.
      await open(developer, `#/workflows/${plainId}`);
      const ownView = await openRule(
        developer,
        developer.getByRole("button", { name: "Custom logic" }).first(),
        pin.id,
        next.version,
      );
      await text(ownView, "Waiting for approval").waitFor();
      await text(
        ownView,
        "A different person must approve this version.",
      ).waitFor();
      assert.equal(await button(ownView, "Approve this version").count(), 0);
      await shot(developer, "author-cannot-approve", false);
      await developer.keyboard.press("Escape");

      // A second person, the release owner, reads the version and approves it in the Studio.
      await open(owner, workflowHash);
      const approval = await openRule(
        owner,
        button(owner, "Browse rules"),
        pin.id,
        next.version,
      );
      await text(approval, "Waiting for approval").waitFor();
      await button(approval, "Approve this version").click();
      await button(approval, "Confirm approval").click();
      await approval.getByText(/^Approved by a second person · /).waitFor();
      await shot(owner, "second-person-approves", false);
      await owner.keyboard.press("Escape");
      const after = entry(accepted(await approvals(owner)), next.version);
      assert.deepEqual(
        [after.status, after.approved_by, after.digest],
        ["approved", "release-owner", next.digest],
      );
      // The same submission is no longer refused for its rule; it still needs its cases.
      const then = await call(
        analyst,
        "POST",
        `/api/workflows/${spec.id}/publish`,
        {
          revision: kept.revision,
        },
      );
      refused(then, 409, "type_cases_required");
      save("rule-approval", {
        rule: pin.id,
        shipped_version: {
          version: pin.version,
          status: before.status,
          approved_by: before.approved_by,
        },
        new_version: {
          version: next.version,
          digest: next.digest,
          written_by: "developer",
        },
        author_approval: {
          status: own.status,
          code: own.body?.code,
          message: own.body?.message,
          shows: "the author's role lacks the right to approve rules",
        },
        submission_with_new_version: {
          workflow_id: spec.id,
          status: unapproved.status,
          code: unapproved.body?.code,
          message: unapproved.body?.message,
        },
        approved_by_a_second_person: {
          approved_by: after.approved_by,
          at: after.approved_at,
        },
        same_submission_after_approval: {
          status: then.status,
          code: then.body?.code,
        },
      });
    });
  else
    notApplicable(
      "rule",
      "This type has no rule block, so there is no rule version to approve.",
    );

  // T2, concluded -------------------------------------------------------------------------------

  await step("activate", async () => {
    await open(owner, workflowHash);
    const version = releasePanel(owner);
    await text(version, submitted).waitFor();
    // What the release owner is shown is the evidence the Studio stored for this release.
    const stored = accepted(
      await call(owner, "GET", `/api/releases/${release.id}/evidence`),
    );
    const standing = accepted(
      await call(owner, "GET", `/api/releases/${release.id}/governance`),
    );
    assert.deepEqual(
      [
        stored.release_id,
        stored.release_digest,
        stored.workflow_id,
        stored.version,
      ],
      [release.id, release.digest, workflowId, release.version],
    );
    assert.deepEqual(
      [
        stored.confirmation.confirmed_by,
        stored.confirmation.results_digest,
        stored.confirmation.summary_digest,
        stored.confirmation.confirmed_at,
        stored.run.results_digest,
        stored.summary.digest,
      ],
      [
        "analyst",
        confirmed.results_digest,
        confirmed.summary_digest,
        confirmed.confirmed_at,
        confirmed.results_digest,
        confirmed.summary_digest,
      ],
    );
    assert.equal(
      squeezed(await version.getByText(/^Evidence recorded at /).innerText()),
      `Evidence recorded at ${stored.recorded_at} for draft revision ${stored.revision}. Summary confirmed by ${stored.confirmation.confirmed_by} at ${stored.confirmation.confirmed_at}.`,
    );
    const access = version.locator(".pricing-release-evidence > section", {
      has: owner.getByRole("heading", {
        name: "Access it needs",
        exact: true,
        level: 4,
      }),
    });
    assert.deepEqual(await lines(access), stored.access.map(squeezed));
    assert.equal(stored.run.results.length, type.cases.length);
    assert.ok(stored.run.results.every((result) => result.passed));
    await assertResults(version, stored.run);
    await assertSummary(version, stored.summary);
    const facts = version.locator(".pricing-governance dd");
    assert.deepEqual((await facts.allInnerTexts()).map(squeezed).slice(0, 4), [
      String(release.version),
      submitted,
      standing.authors.join(", "),
      `${standing.publisher} at ${standing.published_at}`,
    ]);
    assert.equal(standing.publisher, "analyst");
    await shot(owner, "evidence");
    await button(version, "Activate").click();
    await text(version, "Active").waitFor();
    await version.getByText(/release-owner at /).waitFor();
    assert.equal(
      await version.locator(".pricing-governance dd").first().innerText(),
      String(release.version),
    );
    await shot(owner, "active");
    const now = accepted(
      await call(owner, "GET", `/api/releases/${release.id}/governance`),
    );
    assert.deepEqual(
      [now.status, now.release_digest, now.publisher, now.changed_by],
      ["active", release.digest, "analyst", "release-owner"],
    );
    frozen = accepted(
      await call(owner, "GET", `/api/releases/${release.id}/contract`),
    ).release.material.spec;
    save("activated-version", {
      release_id: release.id,
      version: release.version,
      release_digest: now.release_digest,
      submitted_by: now.publisher,
      activated_by: now.changed_by,
      evidence_shown: {
        recorded_at: stored.recorded_at,
        revision: stored.revision,
        confirmed_by: stored.confirmation.confirmed_by,
        results_digest: stored.run.results_digest,
        summary_digest: stored.summary.digest,
        cases: stored.run.results.length,
      },
    });
  });

  // Requests ----------------------------------------------------------------------------------

  /** Fills the type's request form with one example case's values. */
  const fillRequest = async (page, item) => {
    const panel = requestPanel(page);
    await panel
      .getByRole("button", { name: `Submit ${noun} request`, disabled: false })
      .waitFor();
    for (const field of type.form) {
      const value = item.form[field.name];
      if (field.kind === "choice") {
        const wanted = field.choices.find((choice) => choice.value === value);
        await choose(page, panel, field.label, wanted.label);
      } else await panel.getByLabel(field.label, { exact: true }).fill(value);
    }
  };
  /**
   * Submits one example case through the request form. The page must have sent that case's
   * form, once, to the activated version, and the Studio must hold that case's request.
   */
  const submitRequest = async (page, name, item) => {
    await fillRequest(page, item);
    const from = sent.length;
    await button(requestPanel(page), `Submit ${noun} request`).click();
    const status = requestStatus(page);
    await heading(status, "Awaiting review").waitFor({ timeout: 30_000 });
    const posted = sentBy(name, from).filter(
      (entry) => entry.method === "POST",
    );
    assert.deepEqual(
      posted.map((entry) => [entry.path, entry.body.form]),
      [[`/api/releases/${release.id}/requests`, item.form]],
    );
    const runId = /Run (run_[a-f0-9]+)/.exec(await status.innerText())?.[1];
    assert.ok(runId);
    const run = accepted(await call(page, "GET", `/api/runs/${runId}`));
    assert.deepEqual(run.inputs, item.inputs);
    assert.deepEqual(
      [run.release_id, run.release_digest, run.version, run.status],
      [release.id, release.digest, release.version, "awaiting_review"],
    );
    return { runId, reviewId: run.approval.review_id };
  };
  /**
   * A deadline as the screens word it: the time in UTC, alone when it falls on the server's
   * own day, with the date on any other day and the year in any other year.
   */
  const deadlineWords = (decideBy, checkedAt) => {
    const at = new Date(decideBy);
    const now = new Date(checkedAt);
    const format = (date, options) =>
      new Intl.DateTimeFormat("en-US", { timeZone: "UTC", ...options }).format(
        date,
      );
    const day = { year: "numeric", month: "numeric", day: "numeric" };
    const time = `${format(at, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })} UTC`;
    if (format(at, day) === format(now, day)) return time;
    const sameYear =
      format(at, { year: "numeric" }) === format(now, { year: "numeric" });
    return `${time} on ${format(at, { month: "short", day: "numeric", ...(sameYear ? {} : { year: "numeric" }) })}`;
  };
  /** The whole deadline of one waiting review, as the status route reports it now. */
  const deadline = async (reviewId) => {
    const status = accepted(
      await call(reviewer, "GET", `/api/review-status/${reviewId}`),
    );
    assert.deepEqual([status.status, status.can_decide], ["pending", true]);
    assert.ok(!Number.isNaN(Date.parse(status.decide_by)));
    return {
      status,
      words: deadlineWords(status.decide_by, status.checked_at),
    };
  };
  /** What the three places show for one waiting review: all must be the whole deadline. */
  const assertDeadline = async (reviewId) => {
    const by = await deadline(reviewId);
    const told = squeezed(
      await requestStatus(requester)
        .getByText(/^A reviewer must decide by /)
        .innerText(),
    );
    assert.equal(told, `A reviewer must decide by ${by.words}.`);
    const listed = reviewer
      .getByRole("navigation", { name: "Review packets" })
      .getByRole("button")
      .filter({ hasText: reviewId });
    const row = squeezed(await listed.getByText(/^Decide by /).innerText());
    assert.equal(row, `Decide by ${by.words}`);
    const stamp = packet(reviewer).locator(".review-packet-header time", {
      hasText: /^Decide by /,
    });
    const shown = squeezed(await stamp.innerText());
    assert.equal(shown, `Decide by ${by.words}`);
    assert.equal(await stamp.getAttribute("datetime"), by.status.decide_by);
    return { by, told, row, shown };
  };
  const openPacket = async (reviewId) => {
    await open(reviewer, `#/reviews/${reviewId}`);
    await packet(reviewer).waitFor();
    return packet(reviewer);
  };
  /** One packet field as the reviewer sees it: its name, where it came from, its value. */
  const packetField = (article, name) =>
    article.locator("section.review-proposal .result-field").filter({
      has: reviewer.locator("strong", { hasText: new RegExp(`^${name}$`) }),
    });
  /**
   * The draft the reviewer sees is the text the scripted model returned for this request,
   * labelled as an AI draft. Returns that text.
   */
  const assertDraft = async (article, sentRun) => {
    const review = accepted(
      await call(reviewer, "GET", `/api/reviews/${sentRun.reviewId}`),
    );
    const run = accepted(
      await call(reviewer, "GET", `/api/runs/${sentRun.runId}`),
    );
    const receipt = accepted(
      await call(
        reviewer,
        "GET",
        `/api/runs/${sentRun.runId}/evidence/${run.receipts[draftRole.node]}`,
      ),
    );
    const returned = Object.values(receipt.payload ?? {}).filter(
      (value) => typeof value === "string" && value,
    );
    assert.equal(receipt.model?.status, "candidate");
    assert.equal(returned.length, 1, "the scripted model returned one text");
    assert.equal(review.packet.origins.ai_summary, "ai_draft");
    assert.equal(review.packet.fields.ai_summary, returned[0]);
    const field = packetField(article, "ai_summary");
    assert.equal(await field.count(), 1);
    assert.equal(
      squeezed(await field.locator("div").first().innerText()),
      "ai_summary AI draft",
    );
    assert.equal(
      squeezed(await field.locator("> p").innerText()),
      squeezed(returned[0]),
    );
    assert.equal(
      await article
        .locator("section.review-proposal")
        .getByText("AI draft", { exact: true })
        .count(),
      1,
    );
    return returned[0];
  };
  /** The run's own page: the row in the run list, the summary line and the typed steps. */
  const assertHistory = async (page, kind, sentRun, reason) => {
    const words = decided[kind];
    const row = page.locator(".history-row").filter({ hasText: sentRun.runId });
    await row.first().waitFor();
    assert.equal(await row.count(), 1);
    assert.equal(
      squeezed(await row.locator(".status-word").innerText()),
      words.listed,
    );
    const summary = page.locator(".run-header");
    assert.equal(
      squeezed(await summary.locator(".run-id").innerText()),
      sentRun.runId,
    );
    assert.equal(
      squeezed(await summary.locator(".run-status").innerText()),
      words.summarised,
    );
    const details = region(page, `${label} step history`);
    await details.waitFor();
    const reviewed = details.locator(
      `[data-pricing-step="${reviewRole.node}"]`,
    );
    assert.equal(
      squeezed(await reviewed.locator("h4 + *").first().innerText()),
      outcomeWords[kind],
    );
    await reviewed.getByText(/Reviewed by reviewer/).waitFor();
    await reviewed.getByText(reason, { exact: false }).waitFor();
    return details;
  };

  const runs = {};
  /** One request from the form to its outcome, decided as `kind` says. */
  const request = (kind, item, reason) => async (note) => {
    await open(requester, workflowHash);
    const sentRun = await submitRequest(requester, "requester", item);
    runs[kind] = sentRun;
    await shot(requester, "request-awaiting-review");

    const article = await openPacket(sentRun.reviewId);
    const review = accepted(
      await call(reviewer, "GET", `/api/reviews/${sentRun.reviewId}`),
    );
    assert.deepEqual(
      [review.packet.run_id, review.packet.release_id, review.packet.submitter],
      [sentRun.runId, release.id, "requester"],
    );
    for (const [name, value] of Object.entries(item.expected)) {
      assert.equal(review.packet.fields[name], value);
      const field = packetField(article, name);
      assert.equal(
        squeezed(await field.locator("> p").innerText()),
        String(value),
      );
    }
    let draft = null;
    if (draftRole) draft = await assertDraft(article, sentRun);
    await assertDeadline(sentRun.reviewId);
    await shot(reviewer, "review-packet");
    await article.getByLabel("Decision reason").fill(reason);
    await button(article, decided[kind].press).click();
    await heading(article, decided[kind].recorded).waitFor();
    await shot(reviewer, "decision-recorded");

    const status = requestStatus(requester);
    await button(status, "Refresh status").click();
    await heading(status, outcomeWords[kind]).waitFor({ timeout: 30_000 });
    assert.ok((await status.innerText()).includes(`Run ${sentRun.runId}`));
    if (kind === "returned")
      await status.getByText(reason, { exact: false }).waitFor();
    await shot(requester, "request-outcome");

    await button(status, "Open run history").click();
    const details = await assertHistory(requester, kind, sentRun, reason);
    const saved = region(details, "Saved result");
    const run = accepted(
      await call(requester, "GET", `/api/runs/${sentRun.runId}`),
    );
    assert.deepEqual(
      [run.status, run.release_id, run.inputs],
      [decided[kind].run, release.id, item.inputs],
    );
    if (kind === "approved") {
      await saved.waitFor();
      assert.equal(run.result.review, "approved");
      const names = (await saved.locator("dt").allInnerTexts()).map(squeezed);
      const values = (await saved.locator("dd").allInnerTexts()).map(squeezed);
      assert.deepEqual(names, Object.keys(run.result.fields));
      assert.deepEqual(
        values,
        Object.values(run.result.fields).map((value) =>
          typeof value === "string" ? squeezed(value) : JSON.stringify(value),
        ),
      );
      for (const [name, value] of Object.entries(item.expected))
        assert.equal(run.result.fields[name], value);
      assert.ok(!("ai_summary" in run.result.fields));
      if (draft)
        assert.ok(
          !JSON.stringify(run.result.fields).includes(
            JSON.stringify(draft).slice(1, -1),
          ),
        );
    } else {
      assert.equal(await saved.count(), 0);
      assert.equal(run.result ?? null, null);
    }
    await shot(requester, "run-details");
    if (plan.rule_fields.length) {
      note(
        "The step history names the rule's step and not what it recommended, so the recommendation is read from that step's receipt in the inspector under it.",
      );
      await requester
        .getByRole("button", { name: node(frozen, ruleRole).label })
        .first()
        .click();
      const inspector = requester.locator("section.receipt-detail");
      await inspector.getByText("Rule explanation").click();
      for (const name of plan.rule_fields.filter(
        (field) => field in item.expected,
      ))
        await inspector
          .getByText(String(item.expected[name]), { exact: true })
          .first()
          .waitFor();
      await inspector.scrollIntoViewIfNeeded();
      await shot(requester, "run-rule-receipt", false);
    }
    save("run", {
      run_id: run.id,
      release_id: run.release_id,
      version: run.version,
      form_the_page_sent: item.form,
      request_the_studio_holds: run.inputs,
      expected: item.expected,
      status: run.status,
      saved_result: run.result?.fields ?? null,
      ai_draft_shown_to_the_reviewer: draft,
    });
  };
  await step(
    "approved",
    request(
      "approved",
      plan.approval,
      "Checked the synthetic record against the recommended route.",
    ),
  );
  await step(
    "returned",
    request(
      "returned",
      plan.returned,
      "The synthetic record is incomplete, so the request is returned.",
    ),
  );

  // T6 and T5 ---------------------------------------------------------------------------------

  let waiting;
  const second = await signIn("requester", "requester-second");
  await step("deadline", async () => {
    await open(requester, workflowHash);
    waiting = await submitRequest(requester, "requester", plan.waiting);
    await open(reviewer, "#/reviews");
    await reviewer
      .getByRole("navigation", { name: "Review packets" })
      .getByRole("button")
      .filter({ hasText: waiting.reviewId })
      .click();
    await packet(reviewer).waitFor();
    const seen = await assertDeadline(waiting.reviewId);
    await shot(requester, "requester-deadline");
    await shot(reviewer, "reviewer-deadline");
    save("deadline", {
      review_id: waiting.reviewId,
      run_id: waiting.runId,
      decide_by: seen.by.status.decide_by,
      checked_at: seen.by.status.checked_at,
      expected_words: seen.by.words,
      requester_sees: seen.told,
      reviewer_sees_in_the_list: seen.row,
      reviewer_sees_in_the_packet: seen.shown,
    });
  });

  if (draftRole)
    await step("draft_labelled", async () => {
      // A waiting packet: the draft is there to be read before any decision is made.
      const article = await openPacket(waiting.reviewId);
      const draft = await assertDraft(article, waiting);
      await shot(reviewer, "draft-in-packet");
      // The approved run: its details show the draft as a draft, and its result leaves it out.
      const approved = runs.approved;
      const run = accepted(
        await call(requester, "GET", `/api/runs/${approved.runId}`),
      );
      const review = accepted(
        await call(reviewer, "GET", `/api/reviews/${approved.reviewId}`),
      );
      const shownToReviewer = review.packet.fields.ai_summary;
      assert.ok(typeof shownToReviewer === "string" && shownToReviewer);
      assert.ok(!("ai_summary" in run.result.fields));
      assert.ok(!Object.values(run.result.origins ?? {}).includes("ai_draft"));
      assert.ok(
        !JSON.stringify(run.result.fields).includes(
          JSON.stringify(shownToReviewer).slice(1, -1),
        ),
      );
      // Read on the second requester's page: the first still holds its waiting request.
      await open(second, `#/runs/${approved.runId}`);
      const details = region(second, `${label} step history`);
      await details.waitFor();
      const field = details.locator(".result-field");
      assert.equal(await field.count(), 1);
      assert.equal(
        squeezed(await field.locator("div").first().innerText()),
        `${roleLabel(draftRole)} AI draft`,
      );
      assert.equal(
        squeezed(await field.locator("> p").first().innerText()),
        squeezed(shownToReviewer),
      );
      await text(field, draftNote).waitFor();
      const saved = region(details, "Saved result");
      const names = (await saved.locator("dt").allInnerTexts()).map(squeezed);
      const values = (await saved.locator("dd").allInnerTexts()).map(squeezed);
      assert.ok(!names.includes("ai_summary"));
      assert.ok(!values.includes(squeezed(shownToReviewer)));
      await shot(second, "draft-left-out");
      save("draft", {
        waiting_review: waiting.reviewId,
        draft_in_the_waiting_packet: draft,
        approved_run: approved.runId,
        draft_shown_for_the_approved_run: shownToReviewer,
        saved_result_fields: Object.keys(run.result.fields),
      });
    });
  else
    notApplicable(
      "draft_labelled",
      "This type has no AI draft block, so no packet shows a draft.",
    );

  await step("suspend", async (note) => {
    // A second requester has the form open and filled before the version is suspended.
    await open(second, workflowHash);
    await fillRequest(second, plan.approval);
    await openPacket(waiting.reviewId);
    await packet(reviewer)
      .getByLabel("Decision reason")
      .fill("Checked the synthetic record.");

    await open(owner, workflowHash);
    const version = releasePanel(owner);
    await text(version, "Active").waitFor();
    await button(version, "Suspend version").click();
    await text(
      version,
      "New requests will be refused and waiting requests cannot be decided until the version is restored and activated again.",
    ).waitFor();
    await button(version, "Suspend now").click();
    await text(version, "Suspended").waitFor();
    await text(version, "Version suspended.").waitFor();
    await shot(owner, "suspended");

    // The new request: the form looks up the active version when Submit is pressed, finds
    // none, says so and sends nothing.
    const runsBefore = accepted(await call(second, "GET", "/api/runs")).length;
    const fromRequest = sent.length;
    await button(requestPanel(second), `Submit ${noun} request`).click();
    await requestPanel(second)
      .getByRole("alert")
      .getByText("No version is active, so nothing was submitted.")
      .waitFor();
    await second
      .waitForLoadState("networkidle", { timeout: 4000 })
      .catch(() => {});
    const afterSubmit = sentBy("requester-second", fromRequest);
    assert.ok(afterSubmit.length, "the page looked the active version up");
    assert.deepEqual(
      afterSubmit.filter((entry) => entry.method !== "GET"),
      [],
      "the page sent no request once it knew no version was active",
    );
    assert.equal(await requestStatus(second).count(), 0);
    await shot(second, "new-request-refused");
    note(
      "The form sent nothing, so the same request is sent through the API to show the Studio's own refusal.",
    );
    refused(
      await call(second, "POST", `/api/releases/${release.id}/requests`, {
        form: plan.approval.form,
        idempotency_key: `rehearsal-suspended-${Date.now()}`,
      }),
      409,
      "release_inactive",
    );
    assert.equal(
      accepted(await call(second, "GET", "/api/runs")).length,
      runsBefore,
    );

    // The reviewer, with a reason typed, presses Approve: the status is read first.
    const article = packet(reviewer);
    const fromDecision = sent.length;
    await button(article, "Approve packet").click();
    await article
      .getByText(suspended("This request cannot be decided"), { exact: true })
      .first()
      .waitFor();
    assert.equal(await button(article, "Approve packet").isDisabled(), true);
    assert.equal(await button(article, "Reject packet").isDisabled(), true);
    assert.equal(await heading(article, "Approval recorded").count(), 0);
    assert.deepEqual(
      sentBy("reviewer", fromDecision).filter(
        (entry) => entry.method !== "GET",
      ),
      [],
      "the page sent no decision once it knew the version was suspended",
    );
    await shot(reviewer, "reviewer-refused");
    note(
      "The reviewer's screen sent no decision and now disables both, so the same decision is sent through the API to show the Studio's own refusal.",
    );
    const held = accepted(
      await call(reviewer, "GET", `/api/reviews/${waiting.reviewId}`),
    );
    refused(
      await call(
        reviewer,
        "POST",
        `/api/reviews/${waiting.reviewId}/decisions`,
        {
          packet_digest: held.packet_digest,
          decision: "approve",
          reason: "Checked the synthetic record.",
          idempotency_key: `rehearsal-suspended-decision-${Date.now()}`,
        },
      ),
      409,
      "release_inactive",
    );
    const status = accepted(
      await call(reviewer, "GET", `/api/review-status/${waiting.reviewId}`),
    );
    assert.deepEqual(
      [status.status, status.can_decide, status.blocker, status.release_status],
      ["pending", false, "release_inactive", "quarantined"],
    );
    assert.equal(
      accepted(await call(reviewer, "GET", `/api/reviews/${waiting.reviewId}`))
        .status,
      "pending",
    );

    // The requester whose request waits is told it is on hold.
    await button(requestStatus(requester), "Refresh status").click();
    await requestStatus(requester)
      .getByText(suspended("Your request is on hold"), { exact: true })
      .waitFor();
    await shot(requester, "request-on-hold");

    // Past runs stay readable, with what each run itself kept.
    note(
      "Reading a past run of a suspended version, the screen asks once for the version's frozen definition and is refused with release_inactive. It then shows what the run itself kept. That one refusal for each of the two runs is the only one a screen is expected to meet in this step.",
    );
    expectRefusal({
      page: "requester-second",
      method: "GET",
      path: `/api/releases/${release.id}/contract`,
      status: 409,
      code: "release_inactive",
      times: 2,
    });
    for (const kind of ["approved", "returned"]) {
      await open(second, `#/runs/${runs[kind].runId}`);
      const details = region(second, "Certified workflow step history");
      await details.waitFor();
      await text(
        details,
        "This version is no longer active, so block names from its definition are not shown.",
      ).waitFor();
      const kept = accepted(
        await call(second, "GET", `/api/runs/${runs[kind].runId}`),
      );
      const request = region(details, "Request");
      assert.deepEqual(
        (await request.locator("dt").allInnerTexts()).map(squeezed),
        Object.keys(kept.inputs),
      );
      assert.deepEqual(
        (await request.locator("dd").allInnerTexts()).map(squeezed),
        Object.values(kept.inputs).map((value) =>
          typeof value === "string" ? squeezed(value) : JSON.stringify(value),
        ),
      );
      await details.getByText(/Reviewed by reviewer/).waitFor();
      const row = second
        .locator(".history-row")
        .filter({ hasText: runs[kind].runId });
      await row.first().waitFor();
      assert.equal(
        squeezed(await row.locator(".status-word").innerText()),
        decided[kind].listed,
      );
      const saved = region(details, "Saved result");
      if (kind === "approved")
        assert.deepEqual(
          (await saved.locator("dt").allInnerTexts()).map(squeezed),
          Object.keys(kept.result.fields),
        );
      else assert.equal(await saved.count(), 0);
      await shot(second, `past-run-${kind}`);
    }
    save("suspension", {
      release_id: release.id,
      request_tried: plan.approval.form,
      requests_the_page_sent_after_submit: afterSubmit.map(
        (entry) => `${entry.method} ${entry.path}`,
      ),
      review_status_while_suspended: status,
      past_runs_read: runs,
    });
  });

  await step("restore", async () => {
    const version = releasePanel(owner);
    await button(version, "Restore version").click();
    await text(version, "Version restored.").waitFor();
    await text(version, submitted).waitFor();
    await text(
      version,
      "This version was restored. It must be activated again before requests can run.",
    ).waitFor();
    await shot(owner, "restored");
    await button(version, "Activate").click();
    await text(version, "Active").waitFor();
    await shot(owner, "active-again");

    const article = await openPacket(waiting.reviewId);
    await article.getByText(/^Decide by /).waitFor();
    await article
      .getByLabel("Decision reason")
      .fill("Checked after the version was restored.");
    await button(article, "Approve packet").click();
    await heading(article, "Approval recorded").waitFor();
    await shot(reviewer, "decided-after-restore");
    await button(requestStatus(requester), "Refresh status").click();
    await heading(requestStatus(requester), "Approved").waitFor({
      timeout: 30_000,
    });
    await shot(requester, "approved-after-restore");
    const standing = accepted(
      await call(owner, "GET", `/api/releases/${release.id}/governance`),
    );
    assert.deepEqual(
      [standing.status, standing.release_digest],
      ["active", release.digest],
    );
    const run = accepted(
      await call(requester, "GET", `/api/runs/${waiting.runId}`),
    );
    assert.deepEqual(
      [run.status, run.result.review],
      ["completed", "approved"],
    );
  });

  // T7 -----------------------------------------------------------------------------------------

  await step("download", async () => {
    await open(developer, workflowHash);
    await heading(developer, workflowName).first().waitFor();
    await view(developer, "API & SDK").click();
    const integration = region(developer, "Integrate this workflow");
    await choose(
      developer,
      integration,
      "Integration release",
      `Version ${release.version}`,
    );
    await choose(developer, integration, "Project language", "Python");
    await shot(developer, "integration");
    const [download] = await Promise.all([
      developer.waitForEvent("download"),
      button(integration, "Download project").click(),
    ]);
    try {
      assert.equal(
        download.suggestedFilename(),
        `${workflowId}-v${release.version}-python.zip`,
      );
      assert.equal(await download.failure(), null);
      const file = `${prefix()}-project.zip`;
      copyFileSync(
        await download.path(),
        join(evidence, file),
        constants.COPYFILE_EXCL,
      );
      archive = file;
      current.files.push(file);
    } finally {
      await download.delete();
    }
  });
  stage = "";
} catch (error) {
  // The message is kept without any access code; a timeout can mention the typed code.
  failure = redact(error?.message ?? error)
    .split("\n")
    .slice(0, 6)
    .join(" ")
    .slice(0, 900);
  const frame = String(error?.stack).match(
    /type-rehearsal\.browser\.mjs:(\d+):(\d+)/,
  );
  if (frame)
    diagnostics.push({ kind: "driver-location", line: Number(frame[1]) });
  process.exitCode = 1;
  // What each role's screen showed when the step failed.
  const evidence = resolve(option("--evidence", ""));
  for (const [role, page] of pages)
    await page
      .screenshot({
        path: join(evidence, `failed-${role}.png`),
        fullPage: true,
      })
      .catch(() => {});
} finally {
  if (browser)
    await browser.close().catch(() => {
      process.exitCode = 1;
    });
  console.log(
    JSON.stringify({
      steps: steps.map(({ number, key, name, status, files }) => ({
        number,
        key,
        name,
        status,
        files,
      })),
      failedAt: process.exitCode ? stage : null,
      failure,
      diagnostics: diagnostics.map(({ expected, ...rest }) => ({
        ...rest,
        expected: !!expected,
      })),
      workflowId,
      archive,
    }),
  );
}
