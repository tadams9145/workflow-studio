// Rehearsal of one certified type on a real Studio. Run by scripts/type_demo_rehearsal.py
// against a fresh, already-running loopback --demo.
// Usage: node studio-ui/tests/type-rehearsal.browser.mjs http://127.0.0.1:PORT \
//          --type TYPE_ID --evidence DIRECTORY [--first-step N]
// Send the role-to-code JSON object on stdin through the in-memory controller.
//
// Everything this script knows about the type it reads from the Studio: the type's label,
// noun, blocks, form, observed values and example cases. It names no type. Each numbered step
// saves a screenshot or a JSON file in the evidence directory. Where a screen gives no way to
// try something, the step says so in its JSON file and tries it through the API, in the
// session of the same signed-in role.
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
const suspended = (held) =>
  `This version was suspended. ${held} until a release owner restores and activates the version.`;

const steps = [];
const diagnostics = [];
const allowed = [];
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

function option(name, fallback) {
  const at = process.argv.indexOf(name);
  return at > 2 && process.argv[at + 1] ? process.argv[at + 1] : fallback;
}

try {
  const supplied = process.argv[2] ?? "";
  assert.match(supplied, /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/?$/);
  const origin = new URL(supplied).origin;
  assert.ok(Number(new URL(origin).port) >= 1024);
  const typeId = option("--type", "");
  assert.match(typeId, /^[a-z][a-z0-9._-]{0,63}$/);
  const firstStep = Number(option("--first-step", "1"));
  assert.ok(Number.isInteger(firstStep) && firstStep >= 1);
  const scratch = fileURLToPath(new URL("../../.demo-tmp", import.meta.url));
  const evidence = resolve(option("--evidence", ""));
  assert.ok(evidence.startsWith(scratch + sep));
  assert.ok(lstatSync(evidence).isDirectory());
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
      {
        flag: "wx",
      },
    );
    current.files.push(file);
  };
  /** Saves a full-page screenshot for the current step. */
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
  /** One numbered step. What it did through the API is saved with it. */
  async function step(name, run) {
    stage = name;
    current = {
      number: firstStep + steps.length,
      name,
      passed: false,
      files: [],
      api: [],
    };
    steps.push(current);
    const notes = [];
    try {
      await run((note) => notes.push(note));
      current.passed = true;
    } finally {
      // Kept for a step that failed, too: it shows how far the step got.
      if (current.api.length || notes.length)
        save("api", { notes, calls: current.api });
    }
  }

  /**
   * One request to the Studio in the session of the role signed in on `page`, for what the
   * screens give no way to try. It is recorded with the step.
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
  /** A refusal a screen is expected to receive in this step; any other fails the rehearsal. */
  const expectRefusal = (role, endpoint, status) =>
    allowed.push({ role, kind: "http-error", endpoint, status });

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
    // Collect classifications only. Browser exception text, URLs and payloads can include
    // credentials or source details.
    page.on("pageerror", () => diagnostics.push({ role, kind: "page-error" }));
    page.on("request", (request) => {
      if (new URL(request.url()).origin !== origin)
        diagnostics.push({
          role,
          kind: "off-origin-request",
          method: request.method(),
        });
    });
    page.on("requestfailed", (request) => {
      if (request.failure()?.errorText !== "net::ERR_ABORTED")
        diagnostics.push({
          role,
          kind: "request-failed",
          method: request.method(),
        });
    });
    page.on("response", (response) => {
      if (response.status() >= 400) {
        const path = new URL(response.url()).pathname;
        const endpoint = /^\/api\/([a-z-]+)(?:\/|$)/.exec(path)?.[1] ?? "asset";
        diagnostics.push({
          role,
          kind: "http-error",
          endpoint,
          status: response.status(),
          step: current?.number,
        });
      }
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

  stage = "sign in as each role";
  const analyst = await signIn("analyst");
  const developer = await signIn("developer");
  const owner = await signIn("release-owner");
  const requester = await signIn("requester");
  const reviewer = await signIn("reviewer");

  // The type, as the Studio describes it ------------------------------------------------------

  stage = "read the type";
  current = { number: 0, name: stage, passed: false, files: [], api: [] };
  const type = accepted(
    await call(analyst, "GET", `/api/workflow-types/${typeId}`),
  );
  const { label, noun, roles: blocks } = type.definition;
  assert.equal(type.definition.id, typeId);
  assert.equal(
    type.definition.workflow_id,
    null,
    "A type that reserves one workflow ID cannot be built under a separate name.",
  );
  const roleLabel = (role) =>
    role.ai_draft ? `${role.label} (draft)` : role.label;
  const optional = blocks.filter((role) => !role.required);
  const draftRole = blocks.find((role) => role.ai_draft);
  const reviewRole = blocks.find((role) => role.kind === "review");
  const saveRole = blocks.find((role) => role.kind === "publish");
  const ruleRole = blocks.find((role) => role.kind === "logic");
  assert.ok(
    reviewRole && saveRole,
    "A certified type has a review block and a save block.",
  );
  const approvalCases = type.cases.filter(
    (item) => item.action === "approve" && item.form,
  );
  const returnCases = type.cases.filter(
    (item) => item.action === "reject" && item.form,
  );
  assert.ok(approvalCases.length && returnCases.length);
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

  // T2 -----------------------------------------------------------------------------------------

  await step(
    `An analyst builds a separately named ${noun} in the browser`,
    async () => {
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
      await dialog
        .getByRole("textbox", { name: "Workflow ID" })
        .fill(workflowId);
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
      if (draftRole) assert.match(roleLabel(draftRole), / \(draft\)$/);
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
      assert.equal(draft.spec.certified_type.id, typeId);
      assert.equal(draft.spec.name, workflowName);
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
    },
  );

  // T3 -----------------------------------------------------------------------------------------

  await step(
    "AI text wired to the saved result is refused, and a missing review is refused",
    async (note) => {
      note(
        "The builder for a certified type offers no control that connects blocks or removes a required block, so each change is made through the API and the refusal is then read on the screen.",
      );
      const catalog = accepted(await call(analyst, "GET", "/api/catalog"));
      const tried = [];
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
        tried.push({
          workflow_id: spec.id,
          refused_with: code,
          message: issue.message,
        });
      };
      if (draftRole) {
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
      } else
        note(
          "This type has no AI draft block, so there is no AI text to wire.",
        );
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
      save("refused-drafts", tried);
    },
  );

  await step(
    "An analyst cannot save a workflow that is not a certified type",
    async (note) => {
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
    },
  );

  // T2, continued -------------------------------------------------------------------------------

  let release;
  // The workflow as the activated version froze it.
  let frozen;
  await step(
    "The analyst rehearses an approval and a return, confirms the summary and submits, and has no way to activate",
    async (note) => {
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
      // The gate needs three passing cases with an approval and a return among them. With
      // every case of one outcome expecting the other, none of that outcome passes.
      const draft = accepted(
        await call(analyst, "GET", `/api/workflows/${workflowId}`),
      );
      const held = async () =>
        accepted(
          await call(
            analyst,
            "GET",
            `/api/workflows/${workflowId}/cases?revision=${draft.revision}`,
          ),
        );
      const fewer =
        returnCases.length <= approvalCases.length ? "returned" : "approved";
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
      for (const { item } of flipped) {
        const row = resultRow(panel, item.name);
        await row.getByText("Failed").first().waitFor();
        await row
          .getByText(`${outcomeWords[fewer]} (expected ${outcomeWords[other]})`)
          .waitFor();
      }
      assert.equal(await confirm.isDisabled(), true);
      assert.equal(await submit.isDisabled(), true);
      const blocked = await held();
      assert.deepEqual([blocked.can_confirm, blocked.ready], [false, false]);
      await shot(analyst, "cases-failing");
      const observed = {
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
      // Every case of the type passes, with an approval and a return among them.
      for (const item of type.cases) {
        const line = resultRow(panel, item.name);
        await line.getByText("Passed").waitFor();
        const outcome = outcomeWords[item.expected_outcome];
        assert.ok(
          (await line.innerText()).includes(`${outcome} (expected ${outcome})`),
        );
      }
      assert.equal(await results(panel).count(), type.cases.length);
      assert.equal(
        await results(panel).filter({ hasText: "Failed" }).count(),
        0,
      );
      await region(panel, "Plain-language summary").waitFor();
      await text(
        panel,
        "Read and confirm the summary for these results.",
      ).waitFor();
      assert.equal(await submit.isDisabled(), true);
      await shot(analyst, "cases-passed");
      await confirm.click();
      await panel.getByText(/^Summary confirmed by analyst at /).waitFor();
      await text(panel, "Ready to submit for activation.").waitFor();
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
      const listed = accepted(
        await call(analyst, "GET", "/api/releases"),
      ).filter((item) => item.workflow_id === workflowId);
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
      assert.equal(standing.status, "published");
      assert.equal(standing.publisher, "analyst");
      save("gate", observed);
      save("submitted-version", {
        release_id: release.id,
        version: release.version,
        release_digest: standing.release_digest,
        submitted_by: standing.publisher,
        status: standing.status,
        cases: type.cases.map((item) => ({
          name: item.name,
          action: item.action,
          expected_outcome: item.expected_outcome,
          expected: item.expected,
        })),
      });
    },
  );

  // T4 -----------------------------------------------------------------------------------------

  await step(
    "A rule's author cannot approve it, a workflow that uses the unapproved version is refused at submission, and a second person then approves it",
    async (note) => {
      if (!ruleRole) {
        note(
          "This type has no rule block, so there is no rule version to approve.",
        );
        return;
      }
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
      assert.equal(next.version, pin.version + 1);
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
        {
          digest: next.digest,
        },
      );
      assert.equal(own.status, 403, JSON.stringify(own.body));
      assert.equal(
        entry(accepted(await approvals(developer)), next.version).status,
        "unapproved",
      );
      // A draft of the type that pins the new, unapproved version.
      note(
        "The builder for a certified type offers no control that changes the rule version a block pins, so the draft is changed through the API.",
      );
      const draft = await scratchDraft("new-rule");
      const spec = structuredClone(draft.spec);
      node(spec, ruleRole).logic = {
        id: next.id,
        version: next.version,
        digest: next.digest,
      };
      spec.logic_definitions = { [next.digest]: next };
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
      assert.equal(
        accepted(await call(analyst, "GET", "/api/releases")).filter(
          (item) => item.workflow_id === spec.id,
        ).length,
        0,
      );
      // On the author's screen the version waits, with no control that approves it.
      await open(developer, `#/workflows/${plainId}`);
      const own_view = await openRule(
        developer,
        developer.getByRole("button", { name: "Custom logic" }).first(),
        pin.id,
        next.version,
      );
      await text(own_view, "Waiting for approval").waitFor();
      await text(
        own_view,
        "A different person must approve this version.",
      ).waitFor();
      assert.equal(await button(own_view, "Approve this version").count(), 0);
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
        [after.status, after.approved_by],
        ["approved", "release-owner"],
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
      assert.equal(then.status, 409, JSON.stringify(then.body));
      assert.match(then.body.code, /_cases_required$/);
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
    },
  );

  // T2, concluded -------------------------------------------------------------------------------

  await step(
    "A different person, the release owner, activates that exact version in the Studio",
    async () => {
      await open(owner, workflowHash);
      const version = releasePanel(owner);
      await text(version, submitted).waitFor();
      await version.getByText(/Summary confirmed by analyst at /).waitFor();
      await region(version, "Plain-language summary").waitFor();
      await results(version).first().waitFor();
      assert.equal(
        await results(version).filter({ hasText: "Passed" }).count(),
        type.cases.length,
      );
      await shot(owner, "evidence");
      await button(version, "Activate").click();
      await text(version, "Active").waitFor();
      await version.getByText(/release-owner at /).waitFor();
      assert.equal(
        await version.locator(".pricing-governance dd").first().innerText(),
        String(release.version),
      );
      await shot(owner, "active");
      const standing = accepted(
        await call(owner, "GET", `/api/releases/${release.id}/governance`),
      );
      assert.equal(standing.status, "active");
      assert.equal(standing.release_digest, release.digest);
      assert.equal(standing.publisher, "analyst");
      assert.equal(standing.changed_by, "release-owner");
      frozen = accepted(
        await call(owner, "GET", `/api/releases/${release.id}/contract`),
      ).release.material.spec;
      save("activated-version", {
        release_id: release.id,
        version: release.version,
        release_digest: standing.release_digest,
        submitted_by: standing.publisher,
        activated_by: standing.changed_by,
      });
    },
  );

  // Requests ----------------------------------------------------------------------------------

  /** Fills the type's request form with one example case's values and submits it. */
  const submitRequest = async (page, item) => {
    const panel = requestPanel(page);
    const send = button(panel, `Submit ${noun} request`);
    await panel
      .getByRole("button", { name: `Submit ${noun} request`, disabled: false })
      .waitFor();
    for (const field of type.form) {
      const value = item.form[field.name] ?? field.default;
      if (field.kind === "choice") {
        const wanted = field.choices.find((choice) => choice.value === value);
        await choose(page, panel, field.label, wanted.label);
      } else await panel.getByLabel(field.label, { exact: true }).fill(value);
    }
    await send.click();
    const status = requestStatus(page);
    await heading(status, "Awaiting review").waitFor({ timeout: 30_000 });
    const runId = /Run (run_[a-f0-9]+)/.exec(await status.innerText())?.[1];
    assert.ok(runId);
    const run = accepted(await call(page, "GET", `/api/runs/${runId}`));
    return { runId, reviewId: run.approval.review_id };
  };
  /** The deadline as the screens word it: the time in UTC, with the date on any other day. */
  const deadline = async (reviewId) => {
    const status = accepted(
      await call(reviewer, "GET", `/api/review-status/${reviewId}`),
    );
    assert.equal(status.can_decide, true);
    const at = new Date(status.decide_by);
    const time = new Intl.DateTimeFormat("en-US", {
      timeZone: "UTC",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    }).format(at);
    return { status, words: `${time} UTC` };
  };
  const openPacket = async (reviewId) => {
    await open(reviewer, `#/reviews/${reviewId}`);
    await packet(reviewer).waitFor();
    return packet(reviewer);
  };

  const runs = {};
  for (const [kind, item, decision] of [
    [
      "approved",
      approvalCases[0],
      { press: "Approve packet", recorded: "Approval recorded" },
    ],
    [
      "returned",
      returnCases[0],
      { press: "Reject packet", recorded: "Rejection recorded" },
    ],
  ]) {
    const reason =
      kind === "approved"
        ? "Checked the synthetic record against the recommended route."
        : "The synthetic record is incomplete, so the request is returned.";
    await step(
      `A request is ${kind}: the requester submits and sees its status, a reviewer reads the packet with the AI draft labelled and decides, and run details show the outcome`,
      async (note) => {
        await open(requester, workflowHash);
        const sent = await submitRequest(requester, item);
        runs[kind] = sent;
        await requestStatus(requester)
          .getByText(/^A reviewer must decide by .+ UTC/)
          .waitFor();
        await shot(requester, "request-awaiting-review");

        const article = await openPacket(sent.reviewId);
        const proposal = article.locator("section.review-proposal");
        const fields = proposal.locator(".result-field");
        for (const [name, value] of Object.entries(item.expected)) {
          const observed = type.observed.find((field) => field.name === name);
          const shown = fields.filter({
            has: text(reviewer, observed.path[0]),
          });
          await text(shown, value).waitFor();
        }
        if (draftRole) {
          const draft = fields.filter({ has: text(reviewer, "ai_summary") });
          await text(draft, "AI draft").waitFor();
          assert.equal(
            await proposal.getByText("AI draft", { exact: true }).count(),
            1,
          );
        } else
          note(
            "This type has no AI draft block, so the packet shows no draft.",
          );
        await article.getByText(/^Decide by .+ UTC/).waitFor();
        await shot(reviewer, "review-packet");
        await article.getByLabel("Decision reason").fill(reason);
        await button(article, decision.press).click();
        await heading(article, decision.recorded).waitFor();
        await shot(reviewer, "decision-recorded");

        const status = requestStatus(requester);
        await button(status, "Refresh status").click();
        await heading(status, outcomeWords[kind]).waitFor({ timeout: 30_000 });
        if (kind === "returned")
          await status.getByText(reason, { exact: false }).waitFor();
        await shot(requester, "request-outcome");

        await button(status, "Open run history").click();
        const details = region(requester, `${label} step history`);
        await details.waitFor();
        const reviewed = details.locator(
          `[data-pricing-step="${reviewRole.node}"]`,
        );
        await reviewed.getByText(/Reviewed by reviewer/).waitFor();
        await reviewed.getByText(reason, { exact: false }).waitFor();
        const saved = region(details, "Saved result");
        const run = accepted(
          await call(requester, "GET", `/api/runs/${sent.runId}`),
        );
        if (kind === "approved") {
          await saved.waitFor();
          for (const [name, value] of Object.entries(item.expected)) {
            const observed = type.observed.find((field) => field.name === name);
            await text(saved, observed.path[0]).waitFor();
            await text(saved, value).first().waitFor();
          }
          assert.equal(run.status, "completed");
          assert.ok(!("ai_summary" in run.result.fields));
          if (draftRole) {
            assert.equal(await text(saved, "ai_summary").count(), 0);
            const draft = details.locator(".result-field", {
              hasText: roleLabel(draftRole),
            });
            await text(draft, "AI draft").waitFor();
            await text(
              draft,
              "Written by AI and shown for the review. It was left out of the saved result.",
            ).waitFor();
          }
        } else {
          assert.equal(await saved.count(), 0);
          assert.equal(run.status, "rejected");
          assert.equal(run.result ?? null, null);
        }
        await shot(requester, "run-details");
        if (ruleRole) {
          // The step history names the rule's step and not what it recommended. The step's
          // receipt, in the inspector under it, does.
          await requester
            .getByRole("button", { name: node(frozen, ruleRole).label })
            .first()
            .click();
          const inspector = requester.locator("section.receipt-detail");
          await inspector.getByText("Rule explanation").click();
          for (const value of Object.values(item.expected))
            await inspector
              .getByText(value, { exact: false })
              .first()
              .waitFor();
          await inspector.scrollIntoViewIfNeeded();
          await shot(requester, "run-route-receipt", false);
        }
        save("run", {
          run_id: run.id,
          release_id: run.release_id,
          version: run.version,
          request: run.inputs,
          expected: item.expected,
          status: run.status,
          saved_result: run.result?.fields ?? null,
        });
      },
    );
  }

  // T6 and T5 ---------------------------------------------------------------------------------

  let waiting;
  const second = await signIn("requester", "requester-second");
  await step(
    "A requester and a reviewer see the time by which a request must be decided",
    async () => {
      await open(requester, workflowHash);
      waiting = await submitRequest(requester, approvalCases.at(-1));
      const by = await deadline(waiting.reviewId);
      const told = await requestStatus(requester)
        .getByText(/^A reviewer must decide by .+ UTC/)
        .innerText();
      assert.ok(told.startsWith(`A reviewer must decide by ${by.words}`), told);
      await shot(requester, "requester-deadline");
      await open(reviewer, "#/reviews");
      const listed = reviewer
        .getByRole("navigation", { name: "Review packets" })
        .getByRole("button")
        .filter({ hasText: waiting.reviewId });
      await listed
        .getByText(`Decide by ${by.words}`, { exact: false })
        .waitFor();
      await listed.click();
      const shown = await packet(reviewer)
        .getByText(/^Decide by .+ UTC/)
        .innerText();
      assert.ok(shown.startsWith(`Decide by ${by.words}`), shown);
      await shot(reviewer, "reviewer-deadline");
      save("deadline", {
        review_id: waiting.reviewId,
        run_id: waiting.runId,
        decide_by: by.status.decide_by,
        requester_sees: told,
        reviewer_sees: shown,
      });
    },
  );

  await step(
    "A release owner suspends the active version: a new request is refused, a reviewer is refused before deciding and told why, and past runs stay readable",
    async (note) => {
      // A second requester has the form open and filled before the version is suspended.
      await open(second, workflowHash);
      await requestPanel(second)
        .getByRole("button", {
          name: `Submit ${noun} request`,
          disabled: false,
        })
        .waitFor();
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

      // The new request: the form looks up the active version when Submit is pressed.
      const runsBefore = accepted(
        await call(second, "GET", "/api/runs"),
      ).length;
      await button(requestPanel(second), `Submit ${noun} request`).click();
      await requestPanel(second)
        .getByRole("alert")
        .getByText("No version is active, so nothing was submitted.")
        .waitFor();
      await shot(second, "new-request-refused");
      note(
        "Once the form knows no version is active it sends nothing, so the request is also sent through the API to show the server's own refusal.",
      );
      refused(
        await call(second, "POST", `/api/releases/${release.id}/requests`, {
          form: approvalCases[0].form,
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
      await button(article, "Approve packet").click();
      await article
        .getByText(suspended("This request cannot be decided"), { exact: true })
        .first()
        .waitFor();
      assert.equal(await button(article, "Approve packet").isDisabled(), true);
      assert.equal(await button(article, "Reject packet").isDisabled(), true);
      assert.equal(await heading(article, "Approval recorded").count(), 0);
      await shot(reviewer, "reviewer-refused");
      note(
        "The reviewer's screen now disables both decisions, so a decision is also sent through the API to show the server's own refusal.",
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
        [
          status.status,
          status.can_decide,
          status.blocker,
          status.release_status,
        ],
        ["pending", false, "release_inactive", "quarantined"],
      );

      // The requester whose request waits is told it is on hold.
      await button(requestStatus(requester), "Refresh status").click();
      await requestStatus(requester)
        .getByText(suspended("Your request is on hold"), { exact: true })
        .waitFor();
      await shot(requester, "request-on-hold");

      // Past runs stay readable, with what each run itself kept.
      note(
        "Reading a past run of a suspended version, the screen asks for the version's frozen definition and is refused (409 release_inactive). It then shows what the run itself kept. That refusal is expected here.",
      );
      expectRefusal("requester", "releases", 409);
      for (const kind of ["approved", "returned"]) {
        await open(second, `#/runs/${runs[kind].runId}`);
        const details = region(second, "Certified workflow step history");
        await details.waitFor();
        await text(
          details,
          "This version is no longer active, so block names from its definition are not shown.",
        ).waitFor();
        await region(details, "Request").waitFor();
        await details.getByText(/Reviewed by reviewer/).waitFor();
        if (kind === "approved")
          await region(details, "Saved result").waitFor();
        else assert.equal(await region(details, "Saved result").count(), 0);
        await shot(second, `past-run-${kind}`);
      }
      save("suspension", {
        release_id: release.id,
        review_status_while_suspended: status,
        past_runs_read: runs,
      });
    },
  );

  await step(
    "The release owner restores and activates the version again, and the waiting request is decided",
    async () => {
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
      await article.getByText(/^Decide by .+ UTC/).waitFor();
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
      assert.equal(standing.status, "active");
      assert.equal(standing.release_digest, release.digest);
    },
  );

  // T7 -----------------------------------------------------------------------------------------

  await step(
    "A developer downloads the active version's Python project",
    async () => {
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
    },
  );

  stage = "verify no unexpected browser or transport failures";
  const unexpected = diagnostics.filter(
    (item) =>
      !allowed.some(
        (rule) =>
          rule.role === item.role &&
          rule.kind === item.kind &&
          rule.endpoint === item.endpoint &&
          rule.status === item.status,
      ),
  );
  assert.deepEqual(unexpected, []);
  stage = "";
} catch (error) {
  // The message is kept without any access code; a timeout can mention the typed code.
  failure = redact(error?.message ?? error)
    .split("\n")
    .slice(0, 4)
    .join(" ")
    .slice(0, 600);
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
      steps: steps.map(({ number, name, passed, files }) => ({
        number,
        name,
        passed,
        files,
      })),
      failedAt: process.exitCode ? stage : null,
      failure,
      diagnostics,
      workflowId,
      archive,
    }),
  );
}
