import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/type-request.ts";
      export { builtinTypes } from "../packages/workflow-studio-client/src/certified-types.ts";
      export * from "./src/frozen-submission.ts";
      export * from "./src/PricingRelease.tsx";
      export { ComparedSummaries } from "./src/VersionChanges.tsx";
      export { sha256 } from "../packages/workflow-studio-client/src/canonical.ts";
      export * from "./src/pricing-admission.ts";
      export * from "./src/PricingV2Requests.tsx";
      export { createElement as h } from "react";
      export { renderToStaticMarkup as render } from "react-dom/server.node";
    `,
    resolveDir: root,
    loader: "tsx",
  },
  absWorkingDir: root,
  tsconfig: root + "tsconfig.json",
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  loader: { ".css": "empty" },
  define: { "process.env.NODE_ENV": '"production"' },
  external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);
const digest = "d".repeat(64);
const historicalV2 = {
  id: "pricing-review",
  version: 2,
  digest: "86eb81e87cca07268f3ffc9449f382fd4174df398b56645f9a72ab43bb743936",
};
const historicalV3 = {
  id: "pricing-review",
  version: 3,
  digest: "a3f69b0c56c9eacfe1b56138f8a14adda3c9eb00c08877e1bdcfc8af688f072f",
};
const v2 = {
  ...historicalV2,
  digest: "d0da76ee6b9b9cf08e1457ceaeb9f22d62a14731ad6df15c2c49983a930649d5",
};
const v3 = {
  ...historicalV3,
  digest: "abd22310dc28595adc2438511a4a5f20bbc2d50dd875c0bad83ce7b235df0433",
};
const capabilities = {
  schema_version: 1,
  admission_mode: "pricing",
  scope: "division",
  scope_resolver: "agreement.division",
  reviewer: "independent-of-requester-and-raiser",
  result_projection: "pricing-approved-v1",
  result_digest:
    "22a732a90e32f2d507e53aae7e3fc9b898c69670c72c5bb1b60958dfc1f30f92",
  caller_targets: [
    "python-local",
    "python-application",
    "typescript-local",
    "typescript-application",
  ],
};

const offer = {
  workflow_id: "prices",
  release_id: "rel_" + "a".repeat(24),
  name: "Prices",
};
const requestId = "SYN-ACR-2b72b98a9654df048283";
const receipt = { reference: "adm-" + "b".repeat(32), state: "being_admitted" };
const path = "/pricing-review/v2/requests";
const status = {
  ...receipt,
  workflow_id: offer.workflow_id,
  request_id: requestId,
  release_id: offer.release_id,
  release_digest: digest,
};
const sent = { ...receipt, request_id: requestId };
const examples = [
  requestId,
  "SYN-ACR-ae3e49a9049c3d595c6f",
  "SYN-ACR-2a883ed5ac2ce0a58927",
  "SYN-ACR-dd397a1a6e2c69d50277",
  "SYN-ACR-6cdac15e29ad935d48a7",
  "SYN-ACR-650098a112f06797d0b7",
];
const pack = (pin) => ({
  pin,
  definition: {
    id: pin.id,
    version: pin.version,
    ...(pin.id === "pricing-review" ? { capabilities } : {}),
  },
  cases: examples.map((id, i) => ({
    name: "case-" + i,
    form: { request_id: id },
  })),
});
const storage = () => {
  const values = new Map();
  return {
    getItem: (key) => values.get(key) ?? null,
    setItem: (key, value) => values.set(key, value),
    removeItem: (key) => values.delete(key),
    values,
  };
};
function session(store, team = "test", subject = "requester") {
  const book = new ui.PricingSubmission(store);
  book.confirm(team, subject, true);
  return book;
}

test("both modern pricing pins choose source admission and all six pack examples, independent of workflow version", async () => {
  for (const pin of [v2, v3]) {
    assert.equal(ui.admissionMode(pack(pin)), "pricing");
    const calls = [];
    const api = async (path) => {
      calls.push(path);
      return path.endsWith("/contract")
        ? {
            release: {
              id: offer.release_id,
              workflow_id: "prices",
              version: 11,
              digest,
              material: {
                spec: { certified_type: pin },
                certified_type: pack(pin).definition,
              },
            },
          }
        : pack(pin);
    };
    for (const detail of [undefined, pack(pin)]) {
      const selection = await ui.pricingOffer(api, offer, detail);
      assert.deepEqual(
        selection.examples.map((item) => item.value),
        examples,
      );
      assert.equal(selection.release_id, offer.release_id);
      assert.equal(selection.release_digest, digest);
      assert.equal(selection.typeVersion, pin.version);
    }
    assert.equal(
      calls.filter(
        (path) =>
          path === "/workflow-types/pricing-review?version=" + pin.version,
      ).length,
      1,
    );
    await assert.rejects(
      ui.pricingOffer(api, { ...offer, release_id: "rel_" + "e".repeat(24) }),
    );
    await assert.rejects(
      ui.pricingOffer(api, offer, { ...pack(pin), admission_mode: "generic" }),
    );
  }
  assert.equal(
    ui.admissionMode(pack({ id: "supplier-onboarding", version: 1, digest })),
    "generic",
  );
  assert.equal(
    ui.admissionMode({ ...pack(v2), admission_mode: "unrecognized" }),
    null,
  );
  assert.equal(
    ui.admissionMode({
      ...pack(v2),
      definition: { id: "pricing-review", version: 3 },
    }),
    null,
  );
  assert.equal(ui.admissionMode(pack({ ...v3, version: 4 })), null);
  assert.equal(ui.admissionMode(pack({ ...v2, digest })), null);
});

test("the reserved and pinned dossier releases offer only the local Python worker", () => {
  const { pin, definition } = ui
    .builtinTypes()
    .find(({ pin }) => pin.id === "pricing-review" && pin.version === 1);
  for (const variant of definition.variants) {
    for (const material of [
      { spec: variant },
      { spec: { ...variant, certified_type: pin }, certified_type: definition },
    ]) {
      assert.equal(ui.projectAccess(material, "python", "local"), "generic");
      assert.equal(ui.projectAccess(material, "python", "application"), null);
      assert.equal(ui.projectAccess(material, "typescript", "local"), null);
      assert.equal(
        ui.projectAccess(material, "typescript", "application"),
        null,
      );
    }
    const unknown = { ...variant, certified_type: { ...pin, digest } };
    assert.equal(
      ui.projectAccess(
        { spec: unknown, certified_type: definition },
        "python",
        "local",
      ),
      null,
    );
  }
});

test("current pricing releases expose only their verified targets and never the generic submitter", () => {
  for (const language of ["python", "typescript"]) {
    for (const profile of ["local", "application"]) {
      const access = (pin) =>
        ui.projectAccess({ spec: { certified_type: pin } }, language, profile);
      assert.equal(access(undefined), "generic");
      assert.equal(
        access({ id: "supplier-onboarding", version: 1, digest }),
        "generic",
      );
      for (const pin of [v2, v3]) {
        const example = { request_id: requestId };
        const spec = { certified_type: pin, example_input: example };
        const definition = pack(pin).definition;
        const project = (declaration) =>
          ui.projectAccess(
            {
              spec,
              certified_type: {
                ...definition,
                variants: [{ example_input: example }],
                capabilities: declaration,
              },
            },
            language,
            profile,
          );
        assert.equal(project(capabilities), "pricing");
        spec.example_input = { request_id: "SYN-UNREVIEWED" };
        assert.equal(project(capabilities), null);
        spec.example_input = example;
        assert.equal(access(pin), null);
        for (const bad of [
          undefined,
          { ...capabilities, result_digest: digest },
          { ...capabilities, admission_mode: "generic" },
          { ...capabilities, result_projection: "other" },
          { ...capabilities, caller_targets: [] },
        ])
          assert.equal(project(bad), null);
      }
      for (const pin of [
        historicalV2,
        historicalV3,
        { ...v2, digest },
        { ...v2, version: 4 },
      ])
        assert.equal(access(pin), null);
      assert.equal(
        ui.projectAccess(
          {
            spec: { certified_type: v2 },
            certified_type: { admission_mode: "generic" },
          },
          language,
          profile,
        ),
        null,
      );
    }
  }
});

test("historical pricing pins are identified separately from unknown pins and reject new calls", () => {
  for (const pin of [historicalV2, historicalV3]) {
    assert.equal(
      ui.historicalPricingRelease({ spec: { certified_type: pin } }),
      true,
    );
    assert.equal(ui.admissionMode(pack(pin)), null);
    assert.equal(
      ui.projectAccess(
        { spec: { certified_type: pin }, certified_type: pack(pin).definition },
        "python",
        "local",
      ),
      null,
    );
  }
  for (const pin of [
    v2,
    v3,
    { ...v2, digest },
    { ...historicalV3, id: "other" },
    undefined,
  ])
    assert.equal(
      ui.historicalPricingRelease({ spec: { certified_type: pin } }),
      false,
    );
});

test("workflows and request history each distinguish an empty answer, an error and a pending read", () => {
  for (const [kind, read] of [
    ["workflows", ui.readPricingWorkflows],
    ["requests", ui.readPricingRequests],
  ]) {
    assert.deepEqual(read([]), []);
    for (const malformed of [null, {}, [{}], ""])
      assert.throws(() => read(malformed), kind);
  }
  assert.deepEqual(ui.readPricingWorkflows([offer]), [offer]);
  assert.deepEqual(ui.readPricingRequests([sent]), [sent]);
  const render = (workflows, requests) =>
    ui.render(ui.h(ui.PricingReadStatus, { workflows, requests }));
  assert.match(render([], []), /No active pricing/);
  assert.match(render([], []), /No pricing requests/);
  assert.match(render(null, null), /Loading/);
  assert.doesNotMatch(render(null, null), /No active|No pricing requests/);
  assert.match(render("failed", []), /workflows could not be read/);
  assert.match(render([offer], "failed"), /requests could not be read/);
  assert.doesNotMatch(
    render("failed", "failed"),
    /No active|No pricing requests/,
  );
  assert.match(render("failed", "failed"), /role="alert"/);
});

const selected = { ...offer, release_digest: digest, typeVersion: 2 };
test("write before send, recover a lost answer by key after reload, keep its reference across another reload without a POST", async () => {
  const store = storage();
  const book = session(store);
  const calls = [];
  let before;
  const api = async (...args) => {
    calls.push(args);
    if (args[1] === "POST") {
      before = session(store).snapshot();
      throw new Error("lost");
    }
    return status;
  };
  await book.submit(api, selected, requestId);
  const { key } = book.snapshot();
  assert.match(key, /^ui-[a-f0-9-]{36}$/);
  assert.equal(before.key, key);
  assert.deepEqual(calls, [
    [
      path,
      "POST",
      {
        request_id: requestId,
        workflow_id: "prices",
        release_id: offer.release_id,
        key,
      },
    ],
  ]);
  const reloaded = session(store);
  assert.equal(reloaded.snapshot().key, key);
  await reloaded.recover(api);
  assert.deepEqual(calls[1], [path + "/by-key/" + key]);
  const again = session(store);
  assert.equal(again.snapshot().reference, receipt.reference);
  await again.recover(api);
  assert.deepEqual(calls[2], [path + "/" + receipt.reference + "/status"]);
  assert.equal(calls.length, 3);
});

test("an uncertain request cannot be replaced or silently closed by a denial, malformed read, stale pin or an unused key", async () => {
  const book = session(storage());
  const posts = [];
  await book.submit(
    async (...args) => {
      posts.push(args);
      return { reference: "bad", state: "being_admitted" };
    },
    selected,
    requestId,
  );
  const { key } = book.snapshot();
  for (const bad of [
    { state: "unrecorded" },
    {},
    { ...status, release_id: "rel_" + "c".repeat(24) },
    { ...status, release_digest: "b".repeat(64) },
    { ...status, request_id: "another" },
    { ...status, workflow_id: "another" },
  ]) {
    await book.recover(async () => bad);
    assert.equal(book.snapshot().key, key);
    assert.equal(book.snapshot().reference, undefined);
  }
  await book.submit(async (...args) => posts.push(args), selected, "different");
  assert.equal(posts.length, 1);
  await book.retry(async (...args) => {
    posts.push(args);
    throw { outcome: "rejected" };
  });
  assert.deepEqual(posts[1], posts[0]);
  assert.equal(book.snapshot().key, key);
  await book.retry(async (...args) => {
    posts.push(args);
    return receipt;
  });
  assert.deepEqual(posts[2], posts[0]);
  assert.equal(book.snapshot().reference, receipt.reference);
  await book.retry(async (...args) => posts.push(args));
  assert.equal(posts.length, 3);
  await book.recover(async () => ({
    ...status,
    reference: "adm-" + "e".repeat(32),
  }));
  assert.equal(book.snapshot().reference, receipt.reference);
});

test("only a definite first refusal releases the key and unavailable session storage cannot send", async () => {
  const store = storage();
  const book = session(store);
  await book.submit(
    async () => {
      throw { outcome: "rejected" };
    },
    selected,
    requestId,
  );
  assert.equal(session(store).snapshot(), null);
  assert.equal(book.snapshot(), null);
  let sent = false;
  const blocked = session({
    ...store,
    setItem() {
      throw new Error("blocked");
    },
  });
  await assert.rejects(
    blocked.submit(
      async () => {
        sent = true;
      },
      selected,
      requestId,
    ),
    /storage/i,
  );
  assert.equal(sent, false);
});

test("a different team or person cannot recover a pricing intent or a late answer", async () => {
  for (const next of [
    ["other", "requester", true],
    ["test", "other", true],
  ]) {
    const store = storage();
    const book = session(store);
    let finish;
    const pending = book.submit(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
      selected,
      requestId,
    );
    assert.ok(book.snapshot());
    book.confirm(...next);
    finish(receipt);
    await pending;
    assert.equal(book.snapshot(), null);
    assert.equal(store.values.size, 0);
    assert.equal(session(store).snapshot(), null);
  }
});

test("Builder and Run history use the same labelled, keyboard-operable pricing form, with a locked workflow in Builder", () => {
  for (const locked of [false, true]) {
    const props = {
      choices: [offer],
      locked,
      workflowId: "prices",
      requestId,
      selected: {
        ...selected,
        examples: examples.map((value, i) => ({
          label: "Synthetic " + i,
          value,
        })),
      },
    };
    const html = ui.render(ui.h(ui.PricingRequestForm, props));
    assert.match(html, /Workflow<select/);
    assert.equal(/Workflow<select[^>]*disabled/.test(html), locked);
    assert.match(html, /Synthetic example<select/);
    assert.match(html, /Source request ID<input/);
    for (const id of examples)
      assert.match(html, new RegExp('value="' + id + '"'));
    assert.match(html, /type="submit"[^>]*>.*Send for review/);
    assert.doesNotMatch(html, /type="submit"[^>]*disabled/);
    const pending = ui.render(
      ui.h(ui.PricingRequestForm, { ...props, uncertain: true }),
    );
    assert.match(pending, /type="submit"[^>]*disabled/);
    const inactive = ui.render(
      ui.h(ui.PricingRequestForm, { ...props, selected: null }),
    );
    assert.match(inactive, /type="submit"[^>]*disabled/);
  }
});

test("an exact status read explains a recovered reference without waiting for it to appear on a history page", async () => {
  const book = session(storage());
  await book.submit(
    async () => {
      throw new Error("offline");
    },
    selected,
    requestId,
  );
  assert.match(await book.recover(async () => status), /being admitted/);
  const answer = {
    ...status,
    state: "admitted",
    run_id: "pr2-" + "c".repeat(32),
    run_status: "in_review",
    existing: false,
    resubmission: 1,
  };
  assert.match(
    await book.recover(async () => answer),
    /waiting for a reviewer/,
  );
  assert.match(
    await book.recover(async () => ({
      ...answer,
      release_id: "rel_" + "e".repeat(24),
    })),
    /does not match/,
  );
  assert.match(
    await book.recover(async () => ({
      ...status,
      state: "refused",
      code: "request_not_available",
    })),
    /not available/,
  );
});

test("recovery ignores stale replies across a tab's identity exchange, retaining an unanswered intent on a refused switch", async () => {
  const store = storage();
  const book = session(store);
  let finish;
  const pending = book.submit(
    () =>
      new Promise((resolve) => {
        finish = resolve;
      }),
    selected,
    requestId,
  );
  const { key } = book.snapshot();
  book.disconnect();
  finish(receipt);
  await pending;
  assert.equal(book.snapshot(), null);
  assert.equal(session(store).snapshot().key, key);
  assert.equal(session(store).snapshot().reference, undefined);
});

const target = {
  id: offer.release_id,
  workflow_id: "prices",
  version: 11,
  digest,
};
const now = "2026-12-01T12:01:02Z";
const governance = {
  release_id: target.id,
  workflow_id: target.workflow_id,
  version: target.version,
  submission_policy: "required",
  current: null,
  activatable: true,
  activation_cases: null,
  release_digest: digest,
  authors: ["analyst"],
  publisher: "analyst",
  published_at: now,
  status: "published",
};

async function submission(pricing = false) {
  const cases = ["approve", "approve", "reject"].map((action, i) => ({
    name: "example-" + i,
    action,
    expected_outcome: action === "approve" ? "approved" : "returned",
    ...(pricing
      ? { expected_route: "route", inputs: { value: i } }
      : { expected: { route: "standard" }, form: { value: String(i) } }),
  }));
  const results = cases.map(({ name, action, expected_outcome }) => ({
    name,
    action,
    expected_outcome,
    actual_outcome: expected_outcome,
    status: action === "approve" ? "completed" : "rejected",
    passed: true,
    failures: [],
    ...(pricing
      ? { expected_route: "route", actual_route: "route" }
      : {
          expected: { route: "standard" },
          observed: { route: "standard", frozen_field: "original" },
        }),
  }));
  const material = {
    revision: 2,
    spec_digest: digest,
    operations_digest: digest,
    cases_digest: await ui.sha256(cases),
    results,
  };
  const summary = {
    name: "Frozen summary",
    description: "Synthetic",
    reads: ["Example input"],
    ai_drafts: [],
    rules: ["Rule v2"],
    decides: ["Reviewer"],
    saves: ["Result"],
    access: ["Read examples"],
    connections: [],
    blocks: [{ label: "Review", kind: "review", settings: [] }],
  };
  const results_digest = await ui.sha256(material);
  const summary_digest = await ui.sha256(summary);
  return {
    workflow_id: pricing ? "finance-acr-demo-v1" : target.workflow_id,
    version: target.version,
    release_id: target.id,
    release_digest: digest,
    revision: 2,
    cases,
    summary: { ...summary, digest: summary_digest },
    access: summary.access,
    run: {
      ...material,
      results_digest,
      mode: "synthetic/offline",
      ran_by: "analyst",
      ran_at: now,
    },
    confirmation: {
      revision: 2,
      results_digest,
      summary_digest,
      confirmed_by: "analyst",
      confirmed_at: now,
    },
    recorded_at: now,
  };
}

test("both activation surfaces display the checked, frozen submission with the fields recorded at the time", async () => {
  for (const legacy of [false, true]) {
    const raw = await submission(legacy);
    const selected = { ...target, workflow_id: raw.workflow_id };
    const info = { ...governance, workflow_id: selected.workflow_id };
    const verified = await ui.checkedEvidence(selected, raw);
    assert.ok(verified);
    assert.equal(ui.matchesGovernance(selected, info), true);
    assert.equal(
      ui.matchesGovernance(selected, {
        ...info,
        release_digest: "f".repeat(64),
      }),
      false,
    );
    assert.equal(
      ui.matchesGovernance(selected, { ...info, authors: null }),
      false,
    );
    const html = ui.render(
      ui.h(ui.FrozenSubmissionPanel, {
        governance: info,
        evidence: verified,
        target: selected,
      }),
    );
    assert.match(html, /At submission/);
    assert.match(html, /Frozen summary/);
    assert.match(html, /Read examples/);
    assert.match(html, /example-2/);
    assert.match(
      html,
      legacy ? /Rules chose/ : /original \(expected Not stated\)/,
    );
    assert.match(html, /Summary confirmed by analyst/);
    assert.doesNotMatch(html, /Cases run again/);
  }
});

test("historical warnings stay outside the unchanged confirmed summary on both release views", async () => {
  const original = await submission();
  const export_blocker =
    "The historical summary differs from the approved pricing result.";
  const evidence = await ui.checkedEvidence(target, {
    ...original,
    export_blocker,
  });
  assert.ok(evidence);
  const html = ui.render(
    ui.h(ui.FrozenSubmissionPanel, { governance, evidence, target }),
  );
  assert.match(
    html,
    /The historical summary differs from the approved pricing result/,
  );
  assert.match(html, /Frozen summary/);
  assert.deepEqual(evidence.summary, original.summary);
  for (const bad of [" ", {}, 1, null]) {
    assert.equal(
      await ui.checkedEvidence(target, { ...original, export_blocker: bad }),
      null,
    );
  }
});

test("a historical summary never implies unchanged behavior in an active comparison", async () => {
  const original = await submission();
  const activeTarget = { ...target, id: "rel_" + "b".repeat(24), version: 9 };
  const active = await ui.checkedEvidence(activeTarget, {
    ...original,
    release_id: activeTarget.id,
    version: activeTarget.version,
    export_blocker:
      "The historical summary differs from the approved pricing result.",
  });
  const current = await ui.checkedEvidence(target, original);
  assert.ok(active && current);
  assert.equal(ui.matchesSubmission(activeTarget, current), false);
  for (const [before, after] of [
    [active, current],
    [current, active],
  ]) {
    const html = ui.render(
      ui.h(ui.ComparedSummaries, { active: before, evidence: after }),
    );
    assert.match(html, /Version 9/);
    assert.match(html, /historical summary differs/);
    assert.doesNotMatch(html, /No change to what the workflow does/);
  }
});

test("absent, stale, partially replaced or mismatched evidence never qualifies for activation", async () => {
  const original = await submission();
  for (const mutate of [
    (e) => (e.release_id = "rel_" + "b".repeat(24)),
    (e) => (e.workflow_id = "elsewhere"),
    (e) => e.version++,
    (e) => (e.release_digest = "d"),
    (e) => e.revision++,
    (e) => e.run.revision++,
    (e) => e.confirmation.revision++,
    (e) => (e.confirmation.confirmed_by = ""),
    (e) => (e.confirmation.results_digest = digest),
    (e) => (e.confirmation.summary_digest = digest),
    (e) => (e.run.spec_digest = "c".repeat(64)),
    (e) => e.summary.saves.push("Unexpected result"),
    (e) => (e.summary.blocks = null),
    (e) => (e.cases[0].form.value = "other"),
    (e) => (e.cases = []),
    (e) => (e.run.results[0].observed.route = "senior"),
    (e) => (e.run.results[0].passed = false),
    (e) => e.run.results.reverse(),
    (e) => (e.run.results = []),
    (e) => (e.access = []),
    (e) => delete e.run,
    (e) => delete e.confirmation,
    (e) => delete e.summary,
  ]) {
    const copy = structuredClone(original);
    mutate(copy);
    assert.equal(await ui.checkedEvidence(target, copy), null, String(mutate));
  }
  for (const value of [undefined, null, {}, "failed"])
    assert.equal(await ui.checkedEvidence(target, value), null);
  const html = ui.render(
    ui.h(ui.FrozenSubmissionPanel, {
      governance,
      target,
      evidence: "mismatch",
    }),
  );
  assert.match(html, /role="alert"/);
  assert.doesNotMatch(html, /Frozen summary|<button.*Activate/);
});

test("subsequent activations are separate events, never a submission or a fabricated replay", () => {
  const receipt = {
    release_id: target.id,
    release_digest: target.digest,
    total: 3,
    passed: 3,
    ran_by: "release-owner",
    ran_at: now,
    rerun: true,
  };
  const next = {
    ...receipt,
    ran_at: "2026-12-02T12:01:02Z",
    ran_by: "second-owner",
  };
  const entry = {
    version: target.version,
    release_id: target.id,
    digest,
    status: "active",
  };
  const render = (values) =>
    ui.render(ui.h(ui.ActivationHistory, { entry: { ...entry, ...values } }));
  const legacy = render({ activation_cases: next });
  assert.match(legacy, /Latest recorded activation/);
  assert.doesNotMatch(legacy, /Activation 1/);
  const history = render({
    activation_history: [receipt, next],
    activation_cases: next,
  });
  assert.equal(
    (history.match(/Cases run again at activation/g) ?? []).length,
    2,
  );
  assert.match(history, /release-owner/);
  assert.match(history, /second-owner/);
  assert.match(history, /2026-12-02/);
  assert.match(
    render({ activation_history: [{ ...receipt, rerun: false }] }),
    /Cases from submission stand/,
  );
  assert.doesNotMatch(
    render({ activation_history: [{ ...next, release_digest: "wrong" }] }),
    /second-owner|Cases run again/,
  );
  assert.match(render({}), /unavailable/);
});

test("activation needs an open matching submission as well as independent permission and a submitted version", async () => {
  const evidence = await ui.checkedEvidence(target, await submission());
  const ready = (row, allowed = true, info = governance, version = target) =>
    ui.canActivateSubmission(allowed, version, info, row);
  assert.equal(ready(evidence), true);
  for (const missing of [null, "failed", "refused", "mismatch"])
    assert.equal(ready(missing), false);
  assert.equal(ready(evidence, false), false);
  assert.equal(ready(evidence, true, null), false);
  assert.equal(
    ready(evidence, true, { ...governance, status: "active" }),
    false,
  );
  assert.equal(
    ready(evidence, true, { ...governance, release_digest: "c".repeat(64) }),
    false,
  );
  assert.equal(
    ready(evidence, true, governance, { ...target, version: 12 }),
    false,
  );
  assert.equal(
    ready(evidence, true, governance, {
      ...target,
      id: "rel_" + "c".repeat(24),
    }),
    false,
  );
  assert.equal(
    ready(evidence, true, governance, { ...target, workflow_id: "changed" }),
    false,
  );
});

test("the action cannot be enabled with a manually assembled or modified copy of the evidence", async () => {
  const raw = await submission();
  assert.equal(ui.canActivateSubmission(true, target, governance, raw), false);
  const proof = await ui.checkedEvidence(target, raw);
  assert.throws(
    () => (proof.run.results[0].observed.route = "other"),
    TypeError,
  );
  assert.equal(ui.canActivateSubmission(true, target, governance, proof), true);
  const html = ui.render(
    ui.h(ui.FrozenSubmissionPanel, {
      governance,
      target: { ...target, version: 12 },
      evidence: proof,
    }),
  );
  assert.match(html, /role="alert"/);
  assert.doesNotMatch(html, /Frozen summary/);
});

test("legacy pricing shows its approved access requirements once", async () => {
  const raw = await submission(true);
  const legacy = { ...target, workflow_id: raw.workflow_id };
  const evidence = await ui.checkedEvidence(legacy, raw);
  const html = ui.render(
    ui.h(ui.FrozenSubmissionPanel, {
      governance: { ...governance, workflow_id: legacy.workflow_id },
      target: legacy,
      evidence,
    }),
  );
  assert.equal(html.match(/Read examples/g)?.length, 1);
});

test("request history rejects malformed statuses and never shows a source refusal reason", () => {
  const invalid = [
    { ...sent, state: "admitted", run_id: "bad", run_status: "approved" },
    { ...sent, run_status: "in_review" },
    { ...sent, state: "refused", reason: "detail" },
    {
      ...sent,
      state: "admitted",
      run_id: "pr2-" + "e".repeat(32),
      run_status: "__proto__",
    },
  ];
  for (const row of invalid) assert.throws(() => ui.readPricingRequests([row]));
});

test("only an explicit server confirmation closes an abandoned key, keeping the old key when a lookup races the first send", async () => {
  const store = storage();
  const book = session(store);
  await book.submit(
    async () => {
      throw new Error("offline");
    },
    selected,
    requestId,
  );
  const { key } = book.snapshot();
  await book.recover(async () => ({
    state: "abandoned",
    reference: receipt.reference,
  }));
  assert.equal(book.snapshot().key, key);
  await book.recover(async () => ({ state: "unrecorded" }));
  assert.equal(book.snapshot().key, key);
  let calls = [];
  await book.recover(async (...args) => {
    calls.push(args);
    return status;
  }, true);
  assert.deepEqual(calls, [[path + "/by-key/" + key + "/give-up", "POST"]]);
  assert.equal(book.snapshot().reference, receipt.reference);
  await book.recover(async () => ({ state: "abandoned" }));
  assert.equal(book.snapshot().reference, receipt.reference);

  await book.submit(
    async () => {
      throw new Error("offline");
    },
    selected,
    requestId,
  );
  await book.recover(async () => ({ state: "abandoned" }), true);
  assert.equal(session(store).snapshot(), null);
});

test("the recorded pricing examples are checked for omissions and duplicate source IDs", async () => {
  for (const cases of [
    [],
    pack(v2).cases.slice(0, 5),
    Array(6).fill(pack(v2).cases[0]),
  ]) {
    const api = async () => ({
      release: {
        id: offer.release_id,
        workflow_id: "prices",
        digest,
        material: {
          spec: { certified_type: v2 },
          certified_type: pack(v2).definition,
        },
      },
    });
    await assert.rejects(ui.pricingOffer(api, offer, { ...pack(v2), cases }));
  }
});
