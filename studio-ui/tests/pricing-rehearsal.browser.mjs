// Real Studio rehearsal. Run against a fresh, already-running loopback --demo.
// Usage: node studio-ui/tests/pricing-rehearsal.browser.mjs http://127.0.0.1:PORT [--archive PATH]
// Send the role-to-code JSON object on stdin through the in-memory controller.
import assert from "node:assert/strict";
import {
  constants,
  copyFileSync,
  lstatSync,
  readFileSync,
  realpathSync,
} from "node:fs";
import { dirname, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const workflow = "finance-acr-demo-v1";
const roles = [
  "analyst",
  "release-owner",
  "requester",
  "reviewer",
  "developer",
];
const blocks = {
  condition: ["Condition", "Is an OPA in flight?"],
  inFlight: ["In-flight check", "Check in-flight OPA"],
  rules: ["Finance rules", "Evaluate cited changes"],
  model: ["AI summary (draft)", "Draft a request summary"],
  review: ["Review", "Review the exact proposal"],
  save: ["Save result", "Publish the approved proposal"],
};
const exampleCases = [
  {
    name: "rehearsal-above-reference",
    price: "120.01",
    opa: "No",
    action: "Approve",
    route: "Send to review",
    outcome: "Approved",
  },
  {
    name: "rehearsal-below-reference",
    price: "105.01",
    opa: "No",
    action: "Return",
    route: "Return",
    outcome: "Returned",
  },
  {
    name: "rehearsal-opa-in-flight",
    price: "120.01",
    opa: "Yes",
    action: "Return",
    route: "Return",
    outcome: "Returned",
  },
];
const returnReason = "The in-flight agreement needs correction before review.";

let stage = "validate rehearsal inputs";
const passed = [];
const diagnostics = [];
let browser;
let archiveRetained = false;

function archiveDestination(value) {
  const scratch = fileURLToPath(new URL("../../.demo-tmp", import.meta.url));
  const target = resolve(value);
  assert.ok(target.startsWith(scratch + sep));
  const parent = dirname(target);
  assert.equal(realpathSync(parent), parent);
  assert.ok(lstatSync(parent).isDirectory());
  assert.equal(lstatSync(target, { throwIfNoEntry: false }), undefined);
  return target;
}

async function milestone(name, run) {
  stage = name;
  const result = await run();
  passed.push(name);
  return result;
}

const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const heading = (scope, name) =>
  scope.getByRole("heading", { name, exact: true });
const region = (page, name) => page.getByRole("region", { name, exact: true });
const text = (scope, value) => scope.getByText(value, { exact: true });
const view = (page, name) =>
  button(page.getByRole("navigation", { name: "Workspace views" }), name);
const resultRows = (scope) => region(scope, "Case results").locator("tbody tr");
const step = (history, name) =>
  history
    .locator("[data-pricing-step]")
    .filter({ has: heading(history.page(), blocks[name][1]) });

try {
  const supplied = process.argv[2] ?? "";
  assert.match(supplied, /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/?$/);
  const origin = new URL(supplied).origin;
  assert.ok(Number(new URL(origin).port) >= 1024);
  let archivePath;
  if (process.argv.length !== 3) {
    stage = "validate archive destination";
    assert.equal(process.argv.length, 5);
    assert.equal(process.argv[3], "--archive");
    archivePath = archiveDestination(process.argv[4]);
    stage = "validate rehearsal inputs";
  }
  assert.ok(!process.stdin.isTTY);
  const codes = JSON.parse(readFileSync(0, "utf8"));
  assert.ok(
    roles.every(
      (role) =>
        typeof codes[role] === "string" && /^[\w-]{16,130}$/.test(codes[role]),
    ),
  );
  assert.equal(new Set(roles.map((role) => codes[role])).size, roles.length);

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

  async function signIn(role) {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 1100 },
      serviceWorkers: "block",
    });
    context.setDefaultTimeout(12_000);
    context.setDefaultNavigationTimeout(15_000);
    const page = await context.newPage();
    // Collect classifications only. Browser exception text, URLs, payloads and
    // Playwright action logs can include credentials or source details.
    page.on("pageerror", () => diagnostics.push({ role, kind: "page-error" }));
    page.on("console", (message) => {
      if (message.type() === "error" || message.type() === "warning") {
        diagnostics.push({ role, kind: `console-${message.type()}` });
      }
    });
    page.on("request", (request) => {
      if (new URL(request.url()).origin !== origin) {
        diagnostics.push({
          role,
          kind: "off-origin-request",
          method: request.method(),
        });
      }
    });
    page.on("requestfailed", (request) => {
      if (request.failure()?.errorText !== "net::ERR_ABORTED") {
        diagnostics.push({
          role,
          kind: "request-failed",
          method: request.method(),
        });
      }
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
    return page;
  }

  const analyst = await milestone("sign in as analyst", () =>
    signIn("analyst"),
  );
  const canvas = region(analyst, "Pricing review canvas");
  // The step bar says where the draft stands. It is read between milestones, under its
  // own stage name, so that a wrong line is reported as the bar's and not a milestone's.
  const stepBar = analyst.getByRole("navigation", {
    name: "Steps to a submitted version",
    exact: true,
  });
  const stepsAre = async (when, expected) => {
    stage = `read the steps ${when}`;
    const read = () =>
      stepBar
        .getByRole("listitem")
        .evaluateAll((items) =>
          items.map((item) => [
            item.dataset.step,
            item.dataset.state,
            item.querySelector(".step-status").innerText.trim(),
            item.getAttribute("aria-current"),
          ]),
        );
    const want = (now) =>
      now.length === expected.length &&
      now.every(
        ([key, state, status, current], index) =>
          key === expected[index][0] &&
          state === expected[index][1] &&
          expected[index][2].test(status) &&
          current === (state === "now" ? "step" : null),
      );
    const end = Date.now() + 10_000;
    let now = await read();
    while (!want(now) && Date.now() < end) {
      await new Promise((resolve) => setTimeout(resolve, 50));
      now = await read();
    }
    assert.ok(want(now), JSON.stringify(now));
  };
  const palette = canvas.getByRole("complementary", {
    name: "Blocks you can add",
  });
  const inspector = canvas.getByRole("complementary", {
    name: "Block settings",
  });
  const selectBlock = (key) =>
    inspector
      .getByRole("button", {
        name: new RegExp("^" + blocks[key][1].split("?")[0]),
      })
      .click();
  const connect = async (from, to, port) => {
    await selectBlock(from);
    if (port)
      await inspector
        .getByLabel("From", { exact: true })
        .selectOption({ label: port });
    await inspector
      .getByLabel("To", { exact: true })
      .selectOption({ label: blocks[to][1] });
    await button(inspector, "Connect").click();
  };

  await milestone(
    "place six blocks and validate the empty-start graph",
    async () => {
      await view(analyst, "Builder").click();
      await button(analyst, "New workflow").click();
      const dialog = analyst.getByRole("dialog", { name: "New workflow" });
      await dialog
        .getByRole("radio", { name: "Pricing change review" })
        .check();
      await button(dialog, "Open pricing canvas").click();
      await canvas.getByText(/^The canvas is empty\./).waitFor();
      for (const [name] of Object.values(blocks))
        await button(palette, `Add ${name}`).click();
      await connect("condition", "inFlight", "Yes");
      await connect("condition", "rules", "No");
      await connect("inFlight", "rules");
      await connect("rules", "model");
      await connect("model", "review");
      await connect("review", "save");
      assert.equal(await canvas.locator(".react-flow__edge").count(), 6);
      await button(canvas, "Check with server").click();
      await text(canvas, "The server accepted this pricing review.").waitFor();
    },
  );
  await stepsAre("before the first save", [
    ["build", "now", /^Not saved yet$/],
    ["test", "later", /^Save the draft to test it$/],
    ["submit", "later", /^Pass the example cases first$/],
  ]);
  assert.equal(await stepBar.getByRole("button").count(), 1);

  await milestone(
    "see server refuse AI-to-save and remove the edge",
    async () => {
      await connect("model", "save");
      await button(canvas, "Check with server").click();
      await canvas
        .getByText(/The server found [0-9]+ problems?\. Fix the marked blocks/)
        .waitFor();
      await selectBlock("model");
      const refusal = inspector
        .getByRole("alert")
        .getByText(/Connect it to the Review only/);
      await refusal.waitFor();
      await button(inspector, `Remove connection to ${blocks.save[1]}`).click();
      await button(canvas, "Check with server").click();
      await text(canvas, "The server accepted this pricing review.").waitFor();
      assert.equal(await refusal.count(), 0);
      await button(canvas, "Save draft").click();
      await text(canvas, "Draft saved.").waitFor();
    },
  );

  await stepsAre("after the draft is saved", [
    ["build", "done", /^Draft saved$/],
    ["test", "now", /^Example cases not run yet$/],
    ["submit", "later", /^Pass the example cases first$/],
  ]);
  const cases = region(analyst, "Example cases");
  const confirm = button(
    cases,
    "I have read the summary and it does what I meant",
  );
  const submit = button(cases, "Submit for activation");
  const choose = async (scope, name, option) => {
    await scope.getByRole("combobox", { name, exact: true }).click();
    await analyst.getByRole("option", { name: option, exact: true }).click();
  };
  const fieldset = (index) =>
    cases.getByRole("group", { name: `Case ${index + 1}`, exact: true });
  const runCases = () => button(cases, "Run cases").click();

  await milestone("author and pass three real pricing cases", async () => {
    for (const [index, item] of exampleCases.entries()) {
      const form = fieldset(index);
      await form.getByLabel("Name", { exact: true }).fill(item.name);
      await form
        .getByLabel("Requested price", { exact: true })
        .fill(item.price);
      await choose(form, "Price agreement change in flight", item.opa);
      await choose(form, "Reviewer's action", item.action);
      await choose(form, "Expected route", item.route);
      await choose(form, "Expected outcome", item.outcome);
    }
    await runCases();
    for (const item of exampleCases) {
      const row = resultRows(cases).filter({ hasText: item.name });
      await text(row, "Passed").waitFor();
      assert.match(
        await row.innerText(),
        new RegExp(`${item.outcome} \\(expected ${item.outcome}\\)`),
      );
    }
    assert.equal(await resultRows(cases).count(), 3);
    assert.equal(await submit.isDisabled(), true);
  });

  await milestone(
    "rerun the same cases and see the drawn case path cleared",
    async () => {
      // A drawn path belongs to one run of the cases. Running the same cases again gives
      // the same results and the same digest, and must still take the old drawing away.
      const name = exampleCases[2].name;
      const showPath = (scope) => button(scope, `Show the path of ${name}`);
      const note = canvas.locator(".case-path-note");
      const drawn = canvas.locator(
        ".react-flow__edge.is-taken, .react-flow__edge.is-not-taken, [data-path]",
      );
      const saved = async () => {
        const reply = await analyst.waitForResponse(
          (response) =>
            response.request().method() === "POST" &&
            new URL(response.url()).pathname.endsWith("/pricing-cases/test"),
        );
        assert.equal(reply.status(), 200);
        return (await reply.json()).run.results_digest;
      };
      const first = saved();
      await runCases();
      const before = await first;
      await showPath(cases).waitFor();

      await showPath(cases).click();
      await note.getByText(`Case ${name}`, { exact: true }).waitFor();
      assert.equal(await showPath(cases).getAttribute("aria-pressed"), "true");
      assert.ok((await drawn.count()) > 0);

      const run = button(cases, "Run cases");
      await run.focus();
      const second = saved();
      await analyst.keyboard.press("Enter");
      const after = await second;
      assert.match(before, /\S/);
      assert.equal(after, before);
      await note.waitFor({ state: "detached" });
      assert.equal(await drawn.count(), 0);
      // The person is left on the control they used, with every case's path on offer.
      await run.waitFor();
      assert.equal(await run.isEnabled(), true);
      assert.equal(
        await run.evaluate((node) => node === document.activeElement),
        true,
      );
      assert.equal(await showPath(cases).getAttribute("aria-pressed"), "false");
      assert.equal(await showPath(cases).isEnabled(), true);
      for (const item of exampleCases)
        await text(
          resultRows(cases).filter({ hasText: item.name }),
          "Passed",
        ).waitFor();

      // While the cases run, the person goes back to the drawing. The reply is held
      // until the keyboard is in the note, which the new results then take away.
      await showPath(cases).click();
      await note.getByText(`Case ${name}`, { exact: true }).waitFor();
      let release;
      const held = new Promise((resolve) => (release = resolve));
      const path = "**/pricing-cases/test";
      await analyst.route(path, async (route) => {
        await held;
        await route.continue();
      });
      const third = saved();
      await run.click();
      await button(note, "Clear path").focus();
      release();
      assert.equal(await third, before);
      await analyst.unroute(path);
      await note.waitFor({ state: "detached" });
      assert.equal(await drawn.count(), 0);
      await analyst.waitForFunction(
        (node) => node === document.activeElement && !node.disabled,
        await run.elementHandle(),
      );
      assert.equal(await showPath(cases).getAttribute("aria-pressed"), "false");
    },
  );

  await stepsAre("after the cases pass", [
    ["build", "done", /^Draft saved$/],
    ["test", "done", /^All 3 cases passed$/],
    ["submit", "now", /^Read and confirm the summary$/],
  ]);
  stage = "go to a step from the step bar";
  await stepBar.getByRole("button", { name: /Test/ }).focus();
  await analyst.keyboard.press("Enter");
  assert.equal(
    await heading(cases, "Example cases").evaluate(
      (node) => node === document.activeElement,
    ),
    true,
  );
  await stepBar.getByRole("button", { name: /Submit/ }).click();
  assert.equal(
    await region(cases, "Plain-language summary").evaluate(
      (node) => node === document.activeElement,
    ),
    true,
  );
  await stepBar.getByRole("button", { name: /Build/ }).click();
  assert.equal(
    await heading(canvas, "Build").evaluate(
      (node) => node === document.activeElement,
    ),
    true,
  );

  await milestone(
    "observe mismatched expectation fail and restore it",
    async () => {
      const first = resultRows(cases).filter({ hasText: exampleCases[0].name });
      await choose(fieldset(0), "Expected outcome", "Returned");
      await text(
        cases,
        "Cases changed. Run them again to update results.",
      ).waitFor();
      await runCases();
      await first.getByRole("cell", { name: /^Failed/ }).waitFor();
      await text(first, "Approved (expected Returned)").waitFor();
      assert.equal(await confirm.isDisabled(), true);
      assert.equal(await submit.isDisabled(), true);
      await choose(fieldset(0), "Expected outcome", "Approved");
      await runCases();
      await text(first, "Passed").waitFor();
    },
  );

  await milestone(
    "confirm summary and submit as analyst without activation",
    async () => {
      const summary = region(cases, "Plain-language summary");
      for (const name of [
        "What it reads",
        "What AI drafts",
        "Which rules apply",
        "Who decides",
        "What is saved",
        "Access it needs",
      ]) {
        await heading(summary, name).waitFor();
      }
      assert.equal(await summary.locator("details").count(), 6);
      await confirm.click();
      await cases.getByText(/Summary confirmed by analyst/).waitFor();
      await submit.click();
      const release = region(analyst, "Release for activation");
      await text(release, "Submitted, waiting for activation").waitFor();
      assert.equal(await button(release, "Activate").count(), 0);
    },
  );
  await stepsAre("after the submission", [
    ["build", "done", /^Draft saved$/],
    ["test", "done", /^All 3 cases passed$/],
    ["submit", "done", /^Version [0-9]+ submitted for activation$/],
  ]);
  // A hard reload is a new visit. The bar still names the version, from the server's
  // record of this exact draft, and neither it nor the panel offers it as ready again.
  await analyst.reload();
  await stepsAre("after a reload", [
    ["build", "done", /^Draft saved$/],
    ["test", "done", /^All 3 cases passed$/],
    ["submit", "done", /^Version [0-9]+ submitted for activation$/],
  ]);
  await cases
    .getByText(
      /^Version [0-9]+ was submitted for activation from this draft and these results\.$/,
    )
    .waitFor();
  assert.equal(
    await text(cases, "Ready to submit for activation.").count(),
    0,
  );
  // Nothing about it is announced on arrival.
  assert.equal(
    await cases.getByRole("status").filter({ hasText: "submitted" }).count(),
    0,
  );
  assert.equal(await submit.isEnabled(), true);

  const activatedVersion = await milestone(
    "inspect and activate the exact submitted release as release owner",
    async () => {
      const owner = await signIn("release-owner");
      await owner.goto(`${origin}/#/workflows/${workflow}`);
      const release = region(owner, "Release for activation");
      await text(release, "Submitted, waiting for activation").waitFor();
      await release.getByText(/Summary confirmed by analyst/).waitFor();
      await region(release, "Plain-language summary").waitFor();
      assert.equal(
        await resultRows(release).filter({ hasText: "Passed" }).count(),
        3,
      );
      await button(release, "Activate").click();
      await text(release, "Active").waitFor();
      await release.getByText(/release-owner at /).waitFor();
      const version = await release
        .locator(".pricing-governance dd")
        .first()
        .innerText();
      assert.match(version, /^[1-9][0-9]*$/);
      return version;
    },
  );

  const requester = await milestone("sign in separately as requester", () =>
    signIn("requester"),
  );
  const reviewer = await milestone("sign in separately as reviewer", () =>
    signIn("reviewer"),
  );
  await requester.goto(`${origin}/#/workflows/${workflow}`);
  const request = region(requester, "Pricing request");
  const requestStatus = region(request, "Pricing request status");
  const reviewInbox = region(reviewer, "Review inbox");
  const packetList = reviewer.getByRole("navigation", {
    name: "Review packets",
  });
  const packet = reviewer.getByRole("article", {
    name: "Selected review packet",
  });
  const liveCases = [
    {
      price: "120.00",
      opa: "none",
      finding: "Meets both references",
      decision: "Approve packet",
      recorded: "Approval recorded",
      status: "Approved",
      reason: "The request meets both fictional references.",
    },
    {
      price: "105.00",
      opa: "in_flight",
      finding: "Return · OPA in flight",
      decision: "Return",
      recorded: "Return recorded",
      status: "Returned",
      reason: returnReason,
    },
  ];
  const runs = [];

  for (const item of liveCases) {
    await milestone(
      `submit, independently review and see request ${item.status.toLowerCase()}`,
      async () => {
        await request.getByLabel("Requested price (USD)").fill(item.price);
        await request.getByLabel("OPA status").selectOption(item.opa);
        await button(request, "Submit pricing request").click();
        await heading(requestStatus, "Awaiting review").waitFor();
        const current = /Case (ACR-[0-9]+) · Run (run_[a-f0-9]{24})/.exec(
          await requestStatus.innerText(),
        );
        assert.ok(current);
        runs.push({ caseId: current[1], runId: current[2] });

        await button(reviewInbox, "Refresh reviews").click();
        const pending = packetList
          .getByRole("button")
          .filter({ hasText: workflow })
          .filter({ hasText: "Pending" });
        await pending.click();
        await packet
          .getByText(item.finding, { exact: false })
          .first()
          .waitFor();
        await text(packet, "AI draft").waitFor();
        const exactFields = packet.getByLabel(
          "Exact packet fields and origins",
        );
        if (!(await exactFields.isVisible())) {
          await text(packet, "Exact field values and origins").click();
        }
        await exactFields.filter({ hasText: current[1] }).waitFor();
        await packet.getByLabel("Decision reason").fill(item.reason);
        await button(packet, item.decision).click();
        await heading(packet, item.recorded).waitFor();

        await button(requestStatus, "Refresh status").click();
        await heading(requestStatus, item.status).waitFor({ timeout: 20_000 });
        if (item.status === "Returned") {
          await requestStatus
            .getByText(item.reason, { exact: false })
            .waitFor();
        } else {
          await button(requestStatus, "Start a new request").click();
        }
      },
    );
  }
  assert.notEqual(runs[0].caseId, runs[1].caseId);
  assert.notEqual(runs[0].runId, runs[1].runId);

  // 6D: a request whose evidence is older than the review allows is refused at submission and
  // starts no run. The form always prepares fresh evidence, so the stale request is sent
  // through the API in the requester's own session, as the type rehearsal does for what no
  // screen offers. The evidence is synthetic and is dated 45 minutes ago, past the 30 minutes
  // the pricing review accepts.
  await milestone("refuse a request whose evidence is stale and start no run", async () => {
    const api = requester.context().request;
    const session = await (await api.get(`${origin}/api/session`)).json();
    assert.equal(session.subject, "requester");
    const send = async (method, path, body) => {
      const response = await api.fetch(`${origin}${path}`, {
        method,
        headers: { "x-studio-csrf": session.csrf, "content-type": "application/json" },
        data: body === undefined ? undefined : JSON.stringify(body),
      });
      return { status: response.status(), body: await response.json().catch(() => null) };
    };
    const example = await send("POST", "/api/pricing-review/example-input", {
      requested: "118.00",
      opa_status: "none",
    });
    assert.equal(example.status, 200);
    const dossier = example.body.dossier;
    const fresh = dossier.source_as_of;
    const stale = new Date(Date.parse(fresh) - 45 * 60 * 1000).toISOString();
    dossier.source_as_of = stale;
    for (const document of dossier.documents)
      document.text = document.text.split(fresh).join(stale);
    const registered = await send("PUT", `/api/finance/cases/${dossier.acr_id}`, {
      dossier,
      expected_generation: 0,
      request_key: `stale-${dossier.acr_id}`,
    });
    assert.equal(registered.status, 200, JSON.stringify(registered.body?.code));
    const releases = await send("GET", "/api/releases");
    const active = releases.body.find(
      (item) => item.workflow_id === workflow && item.status === "active",
    );
    assert.ok(active, "the pricing review has an active version");
    assert.equal(String(active.version), activatedVersion);
    const submitted = await send("POST", "/api/submissions", {
      release_id: active.id,
      inputs: { dossier, generation: registered.body.generation },
      idempotency_key: `stale-run-${dossier.acr_id}`,
    });
    assert.ok(submitted.status >= 400 && submitted.status < 500, String(submitted.status));
    assert.equal(submitted.body?.code, "stale_source");
    const listed = await send("GET", "/api/runs");
    assert.equal(
      listed.body.filter((item) => item.inputs?.dossier?.acr_id === dossier.acr_id).length,
      0,
      "a refused stale request starts no run",
    );
  });

  // Request content goes to the submitter, reviewers and auditors (06-SPECS.md section 14).
  // 6D: a model refusal. The scripted model refuses exactly one reserved synthetic request ID,
  // SCRIPTED_REFUSAL_ACR_ID in packages/workflow-studio-server/src/workflow_studio_server/model_adapter.py (the broker lane's marker). The form
  // always makes a new ID, so the requester prepares and sends this request through the API in
  // their own session; the reviewer then reads it on screen and a person decides it.
  await milestone("a model refusal reaches human review with no AI draft, and a person decides", async () => {
    const marked = "ACR-999999999999999999999999";
    const api = requester.context().request;
    const session = await (await api.get(`${origin}/api/session`)).json();
    assert.equal(session.subject, "requester");
    const send = async (method, path, body) => {
      const response = await api.fetch(`${origin}${path}`, {
        method,
        headers: { "x-studio-csrf": session.csrf, "content-type": "application/json" },
        data: body === undefined ? undefined : JSON.stringify(body),
      });
      return { status: response.status(), body: await response.json().catch(() => null) };
    };
    const example = await send("POST", "/api/pricing-review/example-input", {
      requested: "121.00",
      opa_status: "none",
    });
    assert.equal(example.status, 200);
    const generated = example.body.dossier.acr_id;
    const dossier = JSON.parse(JSON.stringify(example.body.dossier).split(generated).join(marked));
    assert.equal(dossier.acr_id, marked);
    const registered = await send("PUT", `/api/finance/cases/${marked}`, {
      dossier,
      expected_generation: 0,
      request_key: `refusal-${marked}`,
    });
    assert.equal(registered.status, 200, JSON.stringify(registered.body?.code));
    const releases = await send("GET", "/api/releases");
    const active = releases.body.find(
      (item) => item.workflow_id === workflow && item.status === "active",
    );
    assert.ok(active, "the pricing review has an active version");
    const submitted = await send("POST", "/api/submissions", {
      release_id: active.id,
      inputs: { dossier, generation: registered.body.generation },
      idempotency_key: `refusal-run-${marked}`,
    });
    assert.equal(submitted.status, 202, JSON.stringify(submitted.body?.code));
    const runId = submitted.body.id;
    let run = submitted.body;
    for (let tries = 0; run.status !== "awaiting_review" && tries < 60; tries += 1) {
      await requester.waitForTimeout(500);
      run = (await send("GET", `/api/runs/${runId}`)).body;
    }
    assert.equal(run.status, "awaiting_review", "the refused draft still reaches a person");
    const reviewId = run.approval.review_id;
    const stored = (await send("GET", `/api/reviews/${reviewId}`)).body;
    assert.equal(Object.hasOwn(stored.packet.fields, "ai_summary"), false);

    // The reviewer's packet: no AI draft, and the reviewer is told so.
    await reviewer.goto(`${origin}/#/reviews/${reviewId}`);
    await packet
      .getByText("No AI draft: the model gave none for this request. Decide from the evidence.")
      .waitFor();
    assert.equal(await text(packet, "AI draft").count(), 0);
    await packet.getByLabel("Decision reason").fill("Decided from the synthetic evidence; no draft was given.");
    await button(packet, "Approve packet").click();
    await heading(packet, "Approval recorded").waitFor();

    // The submitter's step history: the model step records the refusal and shows no draft.
    await view(requester, "Run history").click();
    await requester.locator(".history-row").filter({ hasText: runId }).click();
    const history = region(requester, "Pricing step history");
    await heading(history, blocks.save[1]).waitFor();
    const model = step(history, "model");
    await model
      .getByText(/Model status refused.*Requested model scripted.*Served model scripted/)
      .waitFor();
    assert.equal(await text(model, "AI draft").count(), 0);
    await step(history, "review").getByText(/Reviewed by reviewer/).waitFor();
    await view(requester, "Builder").click();
  });

  await milestone("inspect both frozen histories as the requester who submitted them", async () => {
    await view(requester, "Run history").click();
    for (const [index, run] of runs.entries()) {
      const approved = index === 0;
      const entry = requester
        .locator(".history-row")
        .filter({ hasText: run.runId });
      await entry.click();
      const history = region(requester, "Pricing step history");
      await heading(history, blocks.save[1]).waitFor();
      const recordedSteps = history.locator("[data-pricing-step]");
      await recordedSteps.nth(5).waitFor();
      assert.equal(await recordedSteps.count(), 6);
      await history.getByText(/Workflow version [0-9]+/).waitFor();
      await step(history, "condition")
        .getByText(approved ? /Branch no/ : /Branch yes/)
        .waitFor();
      await text(
        step(history, "inFlight"),
        approved ? "Skipped by branch" : "Completed",
      ).waitFor();
      const rules = step(history, "rules");
      await rules
        .getByText(/Source revision.*Case generation.*Source as of/)
        .waitFor();
      await rules
        .getByText(approved ? /Route for approval/ : /Return for changes/)
        .waitFor();
      const model = step(history, "model");
      await model
        .getByText(
          /Model status candidate.*Requested model scripted.*Served model scripted/,
        )
        .waitFor();
      await text(model, "AI draft").waitFor();
      await step(history, "review")
        .getByText(/Reviewed by reviewer/)
        .waitFor();
      await text(
        step(history, "save"),
        approved ? "Completed" : "Not reached",
      ).waitFor();
      if (!approved)
        await history.getByText(returnReason, { exact: false }).waitFor();
      const result = region(requester, "Saved result");
      if (approved) {
        await text(result, "Review approved").waitFor();
        assert.equal(await text(result, "AI draft").count(), 0);
        assert.equal(await text(result, "ai_summary").count(), 0);
      } else {
        await text(
          result,
          "The reviewer returned this proposal. No result was saved.",
        ).waitFor();
      }
    }
  });

  await milestone("see both histories as analyst without their content", async () => {
    await view(analyst, "Run history").click();
    for (const [index, run] of runs.entries()) {
      const approved = index === 0;
      await analyst.locator(".history-row").filter({ hasText: run.runId }).click();
      const outline = analyst.locator(`[data-run-outline="${run.runId}"]`);
      await outline.waitFor();
      await outline
        .getByText(
          "Only the person or application that submitted this request, a reviewer, or an auditor, each within their scope for this type, can see its content.",
          { exact: true },
        )
        .waitFor();
      await outline
        .getByText(approved ? /^Approved by reviewer at / : /^Returned by reviewer at /)
        .waitFor();
      await outline.getByText(/route /).first().waitFor();
      // The run's steps and route, and nothing of the request, the draft or the result.
      assert.equal(await region(analyst, "Pricing step history").count(), 0);
      assert.equal(await region(analyst, "Saved result").count(), 0);
      assert.equal(await text(analyst, "AI draft").count(), 0);
      assert.equal(await analyst.getByText(returnReason, { exact: false }).count(), 0);
    }
  });

  await milestone(
    "download the activated Python project as developer",
    async () => {
      const developer = await signIn("developer");
      await view(developer, "API & SDK").click();
      const integration = region(developer, "Integrate this workflow");
      await integration
        .getByRole("combobox", { name: "Integration release" })
        .click();
      await developer
        .getByRole("option", {
          name: `Version ${activatedVersion}`,
          exact: true,
        })
        .click();
      await integration
        .getByRole("combobox", { name: "Project language" })
        .click();
      await developer
        .getByRole("option", { name: "Python", exact: true })
        .click();
      const [archive] = await Promise.all([
        developer.waitForEvent("download"),
        button(integration, "Download project").click(),
      ]);
      try {
        assert.equal(
          archive.suggestedFilename(),
          `${workflow}-v${activatedVersion}-python.zip`,
        );
        assert.equal(await archive.failure(), null);
        if (archivePath) {
          const downloaded = await archive.path();
          stage = "retain the exact downloaded ZIP";
          copyFileSync(
            downloaded,
            archiveDestination(archivePath),
            constants.COPYFILE_EXCL,
          );
          archiveRetained = true;
        }
      } finally {
        await archive.delete();
      }
    },
  );

  await milestone(
    "verify no unexpected browser or transport failures",
    async () => {
      assert.deepEqual(
        diagnostics.filter(({ kind }) => kind !== "console-warning"),
        [],
      );
    },
  );
} catch (error) {
  const frame = String(error.stack).match(/pricing-rehearsal\.browser\.mjs:(\d+):(\d+)/);
  if (frame) diagnostics.push({ kind: "driver-location", line: Number(frame[1]) });
  // Keep action error text private because a timeout can mention the typed code.
  process.exitCode = 1;
} finally {
  if (browser)
    await browser.close().catch(() => {
      process.exitCode = 1;
    });
  console.log(
    JSON.stringify({
      passed,
      failedAt: process.exitCode ? stage : null,
      diagnostics,
      archiveRetained,
    }),
  );
}
