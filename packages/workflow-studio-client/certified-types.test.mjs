import assert from "node:assert/strict";
import { spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import {
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  rmSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import test from "node:test";
import { fileURLToPath, pathToFileURL } from "node:url";
import { canonicalJson, parseWireJson, sha256 } from "./dist/canonical.js";
import {
  applicable,
  builtinTypes,
  carriedTypes,
  certifiedIssues,
  deepFreeze,
  TypeUnavailable,
} from "./dist/certified-types.js";
import { shippedTypes } from "./dist/certified-types.generated.js";
import { approvedResult } from "./dist/dependency-contract.js";
import {
  bindWorkflow,
  Client,
  compareReleases,
  parseReleaseContract,
  parseWorkflowBundle,
  StudioRequestError,
} from "./dist/index.js";
import { certifiedType, getVerifiedShape } from "./dist/release-contract.js";
import { storedBundle } from "./dist/stored-form.js";

// The table of documents that the Python SDK answered, written by
// scripts/build_type_parity.py. It sits beside this file when the tests run from a
// staged copy, and in the Python tests' fixtures when they run in the repository.
const here = dirname(fileURLToPath(import.meta.url));
const tablePath = [
  join(here, "certified_types_parity.json"),
  join(here, "../../studio_tests/fixtures/certified_types_parity.json"),
].find(existsSync);
assert.ok(tablePath, "Copy certified_types_parity.json beside this test.");
// Numbers keep their written form, so 50.0 and 50 stay different in a digest.
const table = parseWireJson(readFileSync(tablePath, "utf8"));
const rows = new Map(table.rows.map((row) => [row.name, row]));
const textOf = (row) =>
  row.text
    .map((piece) =>
      typeof piece === "string" ? piece : table.parts[piece.part],
    )
    .join("");
const documents = table.rows.filter(
  (row) => row.kind === "release" || row.kind === "bundle",
);
const ofKind = (kind) => table.rows.filter((row) => row.kind === kind);

async function read(row) {
  const parse =
    row.kind === "release" ? parseReleaseContract : parseWorkflowBundle;
  return parse(textOf(row));
}

function partsOf(row) {
  const wire = parseWireJson(textOf(row));
  if (row.kind === "release") {
    const material = wire.release.material;
    return [material.spec, Object.values(material.operations), material];
  }
  // A version-1 bundle is read as it is stored: entries left out take their defaults.
  const { content } = wire.version === 2 ? wire : storedBundle(wire);
  return [content.workflow, content.operations, content];
}

// A Studio that answers every request with one document, as its exact text.
const respond = (text) => ({
  status: 200,
  text: async () => text,
  json: async () => JSON.parse(text),
});
const serving = (row) => new Client(async () => respond(textOf(row)));

// A Studio that takes an imported bundle and keeps the document it was sent.
function receiver() {
  const sent = [];
  const client = new Client(async (path, options) => {
    const { document } = JSON.parse(options.body);
    sent.push({ path, document });
    const spec = JSON.parse(document).content.workflow;
    return respond(
      JSON.stringify({ spec, revision: 1, saved_at: "2026-11-17T00:00:00Z" }),
    );
  });
  return { client, sent };
}

function everyValue(value, visit) {
  visit(value);
  if (value && typeof value === "object")
    for (const item of Object.values(value)) everyValue(item, visit);
}

test("the table holds every row the Python SDK answered", () => {
  assert.equal(table.schema_version, 1);
  assert.ok(table.rows.length >= 60);
  assert.equal(rows.size, table.rows.length);
  for (const kind of ["release", "bundle", "saved_result", "comparison"])
    assert.ok(ofKind(kind).length > 0, kind);
});

test("the client ships the built-in types the SDK ships, and no caller can change them", async () => {
  const shipped = builtinTypes();
  assert.deepEqual(
    shipped.map((kind) => [kind.pin.id, kind.definition.workflow_id]),
    [["pricing-review", "finance-acr-demo-v1"]],
  );
  for (const kind of shipped) {
    // The pin is the digest of the definition, computed here as Python computes it.
    assert.equal(await sha256(kind.definition), kind.pin.digest);
    assert.equal(kind.definition.id, kind.pin.id);
    assert.equal(kind.definition.version, kind.pin.version);
    const again = await certifiedType(
      parseWireJson(canonicalJson(kind.definition)),
    );
    assert.deepEqual(again.pin, kind.pin);
  }
  // The same pin and the same definition as the SDK recorded for the pricing review.
  const carried = rows.get("pricing/pinned-and-carried");
  assert.deepEqual(shipped[0].pin, carried.expect.carried.pin);
  assert.equal(
    canonicalJson(shipped[0].definition),
    canonicalJson(partsOf(carried)[2].certified_type),
  );

  const before = canonicalJson(shipped);
  const spoil = [
    () => shipped.pop(),
    () => (shipped[0].pin.digest = "0".repeat(64)),
    () => (shipped[0].definition.noun = "something else"),
    () => shipped[0].definition.roles.pop(),
    () => (shipped[0].definition.roles[0].required = false),
    () => shipped[0].definition.variants[0].nodes.pop(),
    () =>
      (shipped[0].definition.variants[0].nodes[0].equals = "something else"),
    () => delete shipped[0].definition.variants[0].nodes[0].bindings.value,
    () => shipped[0].definition.variants[1].edges.splice(0),
  ];
  for (const change of spoil) assert.throws(change, TypeError);
  // Nor can the generated text the definitions are read from.
  assert.throws(() => shippedTypes.pop(), TypeError);
  assert.throws(() => (shippedTypes[0].definition = "{}"), TypeError);
  assert.equal(
    shippedTypes[0].definition,
    canonicalJson(shipped[0].definition),
  );
  assert.equal(canonicalJson(builtinTypes()), before);
  assert.equal(builtinTypes()[0], shipped[0]);
  const pricing = await read(rows.get("pricing/release/with-summary"));
  assert.equal(
    applicable(pricing.release.material.spec, builtinTypes()),
    shipped[0],
  );
});

test("the client accepts and refuses every release and bundle exactly as the SDK does", async (t) => {
  for (const row of documents)
    await t.test(row.name, async () => {
      const text = textOf(row);
      if (!row.expect.accepted) {
        await assert.rejects(read(row), StudioRequestError);
        return;
      }
      const document = await read(row);
      const [material, recorded] =
        row.kind === "release"
          ? [document.release.material, document.release.digest]
          : [document.content, document.digest];
      // The digest the SDK took of these bytes is the one the client takes.
      assert.equal(recorded, row.expect.digest);
      assert.equal(await sha256(material), row.expect.digest);
      assert.equal(
        createHash("sha256").update(canonicalJson(material)).digest("hex"),
        row.expect.digest,
      );
      if (row.expect.as_stored === false) {
        // A version-1 bundle read from another way of writing it is kept as it is
        // stored, which is what its digest covers.
        assert.notEqual(
          canonicalJson(document),
          canonicalJson(parseWireJson(text)),
        );
        assert.equal(
          canonicalJson(document),
          canonicalJson(storedBundle(parseWireJson(text))),
        );
      } else {
        // What was read is written back as the same canonical bytes.
        assert.equal(
          canonicalJson(document),
          canonicalJson(parseWireJson(text)),
        );
        if (text === canonicalJson(parseWireJson(text)))
          assert.equal(canonicalJson(document), text);
      }
      assert.equal(
        Object.hasOwn(material, "certified_type"),
        row.expect.carried !== undefined,
      );
    });
});

test("a carried definition is held to every rule of a certified type, and pinned as the SDK pins it", async (t) => {
  const carrying = documents.filter((row) => row.expect.carried);
  assert.ok(carrying.some((row) => !row.expect.carried.valid));
  assert.ok(carrying.some((row) => row.expect.carried.stored_form === false));
  for (const row of carrying)
    await t.test(row.name, async () => {
      const definition = partsOf(row)[2].certified_type;
      const { valid, stored_form: stored, pin } = row.expect.carried;
      if (!valid || !stored) {
        await assert.rejects(certifiedType(definition), StudioRequestError);
        return;
      }
      const kind = await certifiedType(definition);
      assert.deepEqual(kind.pin, pin);
      // What is kept is a copy of its own, in the same bytes, frozen all the way down.
      assert.notEqual(kind.definition, definition);
      assert.equal(canonicalJson(kind.definition), canonicalJson(definition));
      everyValue(kind, (value) => assert.ok(Object.isFrozen(value)));
    });
});

test("a definition is read from a private copy taken before the first wait", async () => {
  const row = rows.get("tickets/release/with-summary");
  const fresh = () => partsOf(row)[2].certified_type;
  const written = canonicalJson(fresh());

  // The caller changes its object while the digests are still being taken.
  const mine = fresh();
  const reading = certifiedType(mine);
  mine.noun = "something else";
  mine.roles.pop();
  mine.variants[0].nodes[0].label = "Something else";
  mine.variants.length = 1;
  const kind = await reading;
  assert.deepEqual(kind.pin, row.expect.carried.pin);
  assert.equal(canonicalJson(kind.definition), written);
  assert.equal(await sha256(kind.definition), kind.pin.digest);

  // A container the caller froze is copied like any other, and the copy is frozen
  // through it; the caller's own object is left as it was.
  const shallow = Object.freeze(fresh());
  const kept = await certifiedType(shallow);
  everyValue(kept, (value) => assert.ok(Object.isFrozen(value)));
  assert.ok(
    !Object.isFrozen(shallow.roles) && !Object.isFrozen(shallow.variants),
  );
  assert.throws(() => kept.definition.roles.pop(), TypeError);
  assert.throws(
    () => (kept.definition.variants[0].nodes[0].equals = "x"),
    TypeError,
  );
  shallow.roles.pop();
  assert.equal(canonicalJson(kept.definition), written);

  // Freezing goes all the way down, through a container that is frozen already.
  const nested = deepFreeze(Object.freeze({ roles: [{ kind: "review" }] }));
  everyValue(nested, (value) => assert.ok(Object.isFrozen(value)));
});

test("a bundle that names a type is sent as it was checked, whatever its owner does meanwhile", async () => {
  const bundle = parseWireJson(textOf(rows.get("supplier/bundle/pinned")));
  const written = canonicalJson(bundle);
  const { client, sent } = receiver();
  const importing = client.importBundle(bundle);
  // These would each be refused, had they been there when the bundle was checked.
  bundle.content.workflow.nodes.pop();
  bundle.content.certified_type.noun = "something else";
  delete bundle.content.workflow.certified_type;
  assert.equal((await importing).revision, 1);
  assert.deepEqual(
    sent.map(({ path }) => path),
    ["/api/imports"],
  );
  assert.equal(sent[0].document, written);
});

test("the client finds the same departures from a governing type as the SDK", async (t) => {
  // A definition written any other way than it is stored is not read at all.
  const checked = documents.filter(
    (row) =>
      row.expect.type_issues && row.expect.carried?.stored_form !== false,
  );
  const codes = new Set(
    checked.flatMap((row) => row.expect.type_issues.map(([code]) => code)),
  );
  for (const code of [
    "certified_type_unavailable",
    "cycle",
    "draft_authority",
    "pricing_block_duplicate",
    "pricing_block_missing",
    "pricing_block_settings",
    "pricing_connection",
    "pricing_inputs",
    "pricing_operation_forbidden",
    "pricing_part_origin",
    "tickets_block_settings",
    "type_block_combination",
    "type_block_forbidden",
    "type_block_missing",
    "type_block_settings",
    "type_connection",
    "type_inputs",
    "type_operation_forbidden",
    "type_part_origin",
  ])
    assert.ok(codes.has(code), code);
  for (const row of checked)
    await t.test(row.name, async () => {
      const [spec, operations, holder] = partsOf(row);
      const carried = holder.certified_type
        ? await certifiedType(holder.certified_type)
        : undefined;
      const found = certifiedIssues(
        spec,
        new Map(operations.map((operation) => [operation.id, operation])),
        carriedTypes(spec, carried),
      );
      assert.deepEqual(
        found.map((issue) => [issue.code, issue.node_id, issue.field]),
        row.expect.type_issues,
      );
    });
});

test("a pin names a type only when exactly that definition is known", async () => {
  const [spec, , holder] = partsOf(rows.get("tickets/release/with-summary"));
  const tickets = await certifiedType(holder.certified_type);
  assert.equal(applicable(spec, [tickets, ...builtinTypes()]), tickets);
  assert.equal(applicable(spec, [tickets, tickets]), tickets);
  // An unknown type is refused, never treated as uncertified.
  assert.throws(() => applicable(spec, builtinTypes()), TypeUnavailable);
  assert.throws(() => applicable(spec, []), TypeUnavailable);
  assert.throws(() => carriedTypes(spec, undefined));
  assert.throws(() => carriedTypes(spec, builtinTypes()[0]));
  assert.deepEqual(carriedTypes(spec, tickets), [tickets]);
  const plain = partsOf(rows.get("unpinned/tickets/release/with-summary"))[0];
  assert.equal(applicable(plain, [tickets, ...builtinTypes()]), undefined);
  assert.deepEqual(carriedTypes(plain, undefined), []);
  assert.throws(() => carriedTypes(plain, tickets));
});

test("an approval saves what the governing type allows, as the SDK decides it", async (t) => {
  const contracts = new Map();
  for (const row of ofKind("saved_result"))
    await t.test(row.name, async () => {
      if (!contracts.has(row.release))
        contracts.set(row.release, await read(rows.get(row.release)));
      const contract = contracts.get(row.release);
      const saved = approvedResult(
        contract.release.material.spec,
        row.fields,
        row.origins,
        getVerifiedShape(contract).types,
      );
      if (row.expect.refused) {
        assert.equal(saved, undefined);
        return;
      }
      assert.deepEqual(saved, row.expect.saved);
      assert.equal(canonicalJson(saved), canonicalJson(row.expect.saved));
    });
});

test("a pinned workflow whose type is not known saves nothing", async () => {
  const [spec, , holder] = partsOf(rows.get("tickets/release/with-summary"));
  const packet = rows.get("saved/tickets-with-summary/reviewed-fields");
  const tickets = await certifiedType(holder.certified_type);
  assert.ok(approvedResult(spec, packet.fields, packet.origins, [tickets]));
  assert.equal(approvedResult(spec, packet.fields, packet.origins), undefined);
  assert.equal(
    approvedResult(spec, packet.fields, packet.origins, builtinTypes()),
    undefined,
  );
});

test("gaining, losing or changing a certified type is reported as the SDK reports it", async (t) => {
  for (const row of ofKind("comparison"))
    await t.test(row.name, async () => {
      const report = await compareReleases(
        textOf(rows.get(row.before)),
        textOf(rows.get(row.after)),
      );
      assert.deepEqual(report, row.expect);
    });
  const added = await compareReleases(
    await read(rows.get("unpinned/tickets/release/with-summary")),
    await read(rows.get("tickets/release/second-release")),
  );
  assert.deepEqual(
    added.changes.map(({ kind, code, path }) => [kind, code, path]),
    [["review_required", "certified_type_changed", "/workflow/certified_type"]],
  );
});

// A run of a pinned release, as the Studio would return it once a reviewer approved.
const runId = "run_" + "2".repeat(24);
const resultId = "rcp_" + "3".repeat(24);
const reviewId = "rev_" + "4".repeat(24);
const stamp = "2026-11-17T00:00:00+00:00";
const reviewed = {
  remaining_minutes: 60,
  queue: "standard",
  reason: "within_target",
};
const derived = {
  remaining_minutes: "derived",
  queue: "derived",
  reason: "derived",
};

function approvedRun(
  contract,
  packetFields,
  packetOrigins,
  saved,
  savedOrigins,
) {
  const { release } = contract;
  const packet = {
    schema_version: 1,
    id: reviewId,
    run_id: runId,
    workflow_id: release.workflow_id,
    release_id: release.id,
    release_digest: release.digest,
    node_id: "review",
    submitter: "author",
    fields: packetFields,
    origins: packetOrigins,
    receipt_digests: {},
    created_at: stamp,
    expires_at: "2026-11-17T01:00:00Z",
    evidence_max_age_seconds: 3600,
  };
  const packet_digest = createHash("sha256")
    .update(canonicalJson(packet))
    .digest("hex");
  const review = {
    packet,
    packet_digest,
    status: "approved",
    decision: {
      id: "dec_" + "6".repeat(24),
      reviewer: "reviewer",
      role: "reviewer",
      decision: "approve",
      reason: "Verified fixture.",
      idempotency_key: "review-key",
      packet_digest,
      decided_at: "2026-11-17T00:01:00Z",
    },
  };
  const run = {
    id: runId,
    release_id: release.id,
    release_digest: release.digest,
    version: release.version,
    workflow_name: release.material.spec.name,
    status: "completed",
    inputs: release.material.spec.example_input,
    created_at: stamp,
    finished_at: stamp,
    reason: null,
    approval: { review_id: reviewId, status: "approved", packet_digest },
    receipts: { review: "rcp_" + "5".repeat(24), publish: resultId },
    steps: [
      {
        sequence: 1,
        node_id: "publish",
        label: "publish",
        status: "completed",
        time: stamp,
        receipt_id: resultId,
      },
    ],
    result: {
      fields: saved,
      origins: savedOrigins,
      review: "approved",
      receipt_id: resultId,
    },
  };
  const respond = (body) => ({
    status: 200,
    text: async () => JSON.stringify(body),
    json: async () => structuredClone(body),
  });
  return new Client(async (path) =>
    respond(path.includes("/reviews/") ? review : run),
  );
}

test("a run of a pinned release is bound by the type its release carries", async () => {
  const text = textOf(rows.get("tickets/release/with-summary"));
  const contract = await parseReleaseContract(text);
  const shown = { ...reviewed, ai_summary: "A draft." };
  const labelled = { ...derived, ai_summary: "ai_draft" };
  const observe = (source, ...packet) =>
    bindWorkflow(approvedRun(contract, ...packet), source)
      .reopen(runId)
      .observe();

  // The result is what the reviewer saw less the one labelled AI draft.
  for (const source of [text, contract]) {
    const outcome = await observe(source, shown, labelled, reviewed, derived);
    assert.equal(outcome.approved, true);
    assert.deepEqual(outcome.fields, reviewed);
  }
  assert.equal(
    (await observe(text, reviewed, derived, reviewed, derived)).approved,
    true,
  );
  // The draft itself cannot be saved: the result has no such field.
  await assert.rejects(observe(text, shown, labelled, shown, labelled), {
    message: "The Studio run did not match the pinned workflow schema.",
  });
  const gateway = { ...derived, queue: "model-gateway" };
  const refused = [
    // A reviewed field came from a producer the shared policy has never admitted.
    [reviewed, gateway, reviewed, gateway],
    [{ ...reviewed, ai_summary: 7 }, labelled, reviewed, derived],
    [shown, { ...derived, ai_summary: "derived" }, reviewed, derived],
    [
      { ...reviewed, note: "x" },
      { ...derived, note: "ai_draft" },
      reviewed,
      derived,
    ],
    // What was saved is not what was reviewed.
    [shown, labelled, { ...reviewed, queue: "urgent" }, derived],
  ];
  for (const packet of refused)
    await assert.rejects(observe(text, ...packet), {
      message: "The Studio result did not match the recorded approval.",
    });

  // The same graph with no pin saves the exact packet, whatever its origins are.
  const plain = await parseReleaseContract(
    textOf(rows.get("unpinned/tickets/release/with-summary")),
  );
  const kept = await bindWorkflow(
    approvedRun(plain, reviewed, gateway, reviewed, gateway),
    plain,
  )
    .reopen(runId)
    .observe();
  assert.equal(kept.approved, true);
  await assert.rejects(
    bindWorkflow(approvedRun(plain, shown, labelled, reviewed, derived), plain)
      .reopen(runId)
      .observe(),
  );
});

test("an application checks result origins using only its own run", async () => {
  const contract = await parseReleaseContract(
    textOf(rows.get("tickets/release/with-summary")),
  );
  const observe = async (origins) => {
    const fixture = approvedRun(contract, reviewed, derived, reviewed, origins);
    const client = Client.application("https://studio.example.invalid", {
      token: () => "synthetic",
      fetch: async (url) => {
        assert.equal(new URL(url).pathname, `/api/runs/${runId}`);
        return Response.json(await fixture.inspect(runId));
      },
    });
    try {
      return await bindWorkflow(client, contract).reopen(runId).observe();
    } finally {
      client.close();
    }
  };
  assert.equal((await observe(derived)).approved, true);
  await assert.rejects(observe({ ...derived, queue: "ai_draft" }), {
    message: "The Studio result did not match the recorded approval.",
  });
});

test("the client reads and sends pinned releases and bundles through the Studio API", async () => {
  const release = rows.get("tickets/release/with-summary");
  const fetched = await serving(release).getReleaseContract(
    "rel_" + "0".repeat(23) + "1",
  );
  assert.equal(fetched.release.digest, release.expect.digest);
  assert.deepEqual(
    fetched.release.material.spec.certified_type,
    release.expect.carried.pin,
  );
  assert.ok(Object.isFrozen(fetched.release.material.certified_type));
  await assert.rejects(
    serving(rows.get("tickets/refused/draft-saved")).getReleaseContract(
      "rel_" + "0".repeat(23) + "1",
    ),
    StudioRequestError,
  );

  for (const [name, id] of [
    ["tickets/bundle/with-summary", "ticket-review"],
    ["supplier/bundle/pinned", "supplier-approval"],
    ["supplier/bundle/every-default-left-out", "supplier-approval"],
    ["unpinned/supplier/bundle", "supplier-approval"],
  ]) {
    const exported = await serving(rows.get(name)).exportBundle(id);
    assert.equal(exported.digest, rows.get(name).expect.digest);
  }
  for (const name of [
    "tickets/refused/reviewed-field-dropped/bundle",
    "supplier/refused/definition-in-another-form",
    "supplier/refused/empty-entry-on-the-workflow",
    "supplier/refused/default-left-out-under-the-digest-of-the-text",
    "forms/refused/empty-entry-on-the-bundle-content",
    "pins/refused/pinned-with-nothing-carried/bundle",
  ]) {
    const row = rows.get(name);
    const id = parseWireJson(textOf(row)).content.workflow.id;
    await assert.rejects(serving(row).exportBundle(id), StudioRequestError);
  }

  // A version-1 bundle that names or carries a type is checked before it is sent.
  const { client, sent } = receiver();
  for (const name of [
    "supplier/bundle/pinned",
    "supplier/bundle/every-default-left-out",
    "unpinned/supplier/bundle",
  ]) {
    const bundle = parseWireJson(textOf(rows.get(name)));
    assert.equal((await client.importBundle(bundle)).revision, 1);
    // What is sent is the bundle as its owner wrote it.
    assert.equal(sent.at(-1).document, canonicalJson(bundle));
  }
  assert.equal(sent.length, 3);
  for (const name of [
    "supplier/refused/definition-in-another-form",
    "supplier/refused/empty-entry-on-the-workflow",
    "supplier/refused/default-left-out-under-the-digest-of-the-text",
    "supplier/refused/expecting-a-result-nested-too-deep",
  ])
    await assert.rejects(
      client.importBundle(parseWireJson(textOf(rows.get(name)))),
      { outcome: "not_sent" },
    );
  assert.equal(sent.length, 3);
});

test("a version-1 bundle of a workflow with a reserved ID is held to its built-in type on import and export", async () => {
  const pricing = "finance-acr-demo-v1";
  const breaking = documents.filter(
    (row) => row.kind === "bundle" && row.name.startsWith("pricing/refused/"),
  );
  assert.ok(breaking.length >= 14);
  assert.ok(
    breaking.some((row) => row.name.endsWith("bundle-with-defaults-left-out")),
  );
  const { client, sent } = receiver();
  for (const row of breaking) {
    const text = textOf(row);
    // None of them names a type: only the workflow ID says which one governs.
    assert.ok(!text.includes("certified_type"), row.name);
    await assert.rejects(
      serving(row).exportBundle(pricing),
      StudioRequestError,
      row.name,
    );
    // However the bundle was read, with each number's written form or without.
    for (const bundle of [parseWireJson(text), JSON.parse(text)])
      await assert.rejects(
        client.importBundle(bundle),
        { outcome: "not_sent", message: "Invalid Studio workflow bundle." },
        row.name,
      );
  }
  assert.equal(sent.length, 0);

  // The review as shipped still passes both ways, read either way, as it did before.
  for (const name of [
    "pricing/bundle/with-summary",
    "pricing/bundle/without-summary",
  ]) {
    const row = rows.get(name);
    const text = textOf(row);
    const exported = await serving(row).exportBundle(pricing);
    assert.equal(exported.digest, row.expect.digest);
    assert.equal(canonicalJson(exported), text);
    for (const bundle of [parseWireJson(text), JSON.parse(text)]) {
      assert.equal((await client.importBundle(bundle)).revision, 1);
      assert.equal(sent.at(-1).document, canonicalJson(bundle));
    }
  }
  // So does one that leaves its defaults out, which the Studio reads as stored.
  const lenient = table.differences.find(
    (row) => row.name === "unpinned/pricing/bundle/every-default-left-out",
  );
  const bundle = parseWireJson(textOf(lenient));
  assert.equal((await client.importBundle(bundle)).revision, 1);
  assert.equal(sent.length, 5);

  // A workflow no type governs is not looked at, whatever its graph is.
  const other = JSON.parse(textOf(breaking[0]));
  other.content.workflow.id = "another-review";
  assert.equal((await client.importBundle(other)).revision, 1);
});

test("a coordinate written -0 is read as the SDK stores it, however the bundle is read", async (t) => {
  const written = documents.filter((row) =>
    /coordinate-[xy]-written-minus-zero/.test(row.name),
  );
  assert.equal(written.length, 8);
  for (const row of written)
    await t.test(row.name, async () => {
      const text = textOf(row);
      // The text holds the exact token: -0 for a whole zero, or -0.0.
      assert.match(text, /"position":\{[^}]*"[xy]":-0(\.0)?[,}]/);
      const { client, sent } = receiver();
      const ways = {
        parseWorkflowBundle: () => parseWorkflowBundle(text),
        exportBundle: () => serving(row).exportBundle("supplier-approval"),
        importBundle: () => client.importBundle(parseWireJson(text)),
      };
      // Every way of reading a bundle gives the SDK's answer for these bytes.
      for (const [way, read] of Object.entries(ways))
        if (row.expect.accepted) await read();
        else await assert.rejects(read(), StudioRequestError, way);
      assert.equal(sent.length, row.expect.accepted ? 1 : 0);
      if (!row.expect.accepted) return;
      const bundle = await parseWorkflowBundle(text);
      assert.equal(bundle.digest, row.expect.digest);
      assert.equal(await sha256(bundle.content), row.expect.digest);
      // What is kept is the stored form: 0.0 for a written -0, and -0.0 for -0.0.
      const stored = canonicalJson(bundle.content.workflow.nodes[0].position);
      assert.match(
        stored,
        text.includes(":-0.0") ? /"[xy]":-0\.0[,}]/ : /^[^-]*$/,
      );
    });
});

test("the documents the client has always read more strictly are still answered as written down", async (t) => {
  assert.ok(table.differences.length >= 5);
  for (const row of table.differences)
    await t.test(row.name, async () => {
      assert.notEqual(row.client.accepted, row.expect.accepted);
      // None of them names a certified type; for those the two languages agree.
      assert.ok(!textOf(row).includes("certified_type"));
      if (row.client.accepted) await read(row);
      else await assert.rejects(read(row), StudioRequestError);
    });
});

// The Studio's answers for an approved run of a release, built as text so that the
// written form of each number, 1.0 or 1, reaches the client as the Studio sent it.
function approvedRunFromText(contract, shown, saved) {
  const { release } = contract;
  const [review, publish] = ["review", "publish"].map(
    (kind) => release.material.spec.nodes.find((node) => node.kind === kind).id,
  );
  const packet =
    `{"schema_version":1,"id":"${reviewId}","run_id":"${runId}",` +
    `"workflow_id":"${release.workflow_id}","release_id":"${release.id}",` +
    `"release_digest":"${release.digest}","node_id":"${review}",` +
    `"submitter":"author","fields":${shown.fields},"origins":${shown.origins},` +
    `"receipt_digests":{},"created_at":"${stamp}",` +
    `"expires_at":"2026-11-17T01:00:00Z","evidence_max_age_seconds":3600}`;
  const digest = createHash("sha256")
    .update(canonicalJson(parseWireJson(packet)))
    .digest("hex");
  const reviewText =
    `{"packet":${packet},"packet_digest":"${digest}","status":"approved",` +
    `"decision":{"id":"dec_${"6".repeat(24)}","reviewer":"reviewer",` +
    `"role":"reviewer","decision":"approve","reason":"Verified fixture.",` +
    `"idempotency_key":"review-key","packet_digest":"${digest}",` +
    `"decided_at":"2026-11-17T00:01:00Z"}}`;
  const runText =
    `{"id":"${runId}","release_id":"${release.id}",` +
    `"release_digest":"${release.digest}","version":${release.version},` +
    `"workflow_name":${JSON.stringify(release.material.spec.name)},` +
    `"status":"completed",` +
    `"inputs":${canonicalJson(release.material.spec.example_input)},` +
    `"created_at":"${stamp}","finished_at":"${stamp}","reason":null,` +
    `"approval":{"review_id":"${reviewId}","status":"approved",` +
    `"packet_digest":"${digest}"},` +
    `"receipts":{"${review}":"rcp_${"5".repeat(24)}","${publish}":"${resultId}"},` +
    `"steps":[{"sequence":1,"node_id":"${publish}","label":"${publish}",` +
    `"status":"completed","time":"${stamp}","receipt_id":"${resultId}"}],` +
    `"result":{"fields":${saved.fields},"origins":${saved.origins},` +
    `"review":"approved","receipt_id":"${resultId}"}}`;
  return new Client(async (path) =>
    respond(path.includes("/reviews/") ? reviewText : runText),
  );
}

test("a kept number is saved in the form the reviewer saw it written in", async () => {
  const contract = await read(
    rows.get("numbers/release/as-the-type-writes-it"),
  );
  const origins = '{"case_id":"caller","level":"caller"}';
  const fraction = { fields: '{"case_id":"CASE-1","level":1.0}', origins };
  const whole = { fields: '{"case_id":"CASE-1","level":1}', origins };
  const observe = (shown, saved) =>
    bindWorkflow(approvedRunFromText(contract, shown, saved), contract)
      .reopen(runId)
      .observe();

  // The reviewer saw 1.0 and exactly that was saved; likewise 1.
  for (const packet of [fraction, whole]) {
    const outcome = await observe(packet, packet);
    assert.equal(outcome.approved, true);
    assert.equal(canonicalJson(outcome.fields), packet.fields);
  }
  // 1.0 and 1 are different bytes under a digest, so one is not an approval of the other.
  for (const [shown, saved] of [
    [fraction, whole],
    [whole, fraction],
  ])
    await assert.rejects(observe(shown, saved), {
      message: "The Studio result did not match the recorded approval.",
    });

  // The same holds when the labelled draft is left out of what is saved.
  const tickets = await read(rows.get("tickets/release/with-summary"));
  const packet = rows.get(
    "saved/tickets-with-summary/fraction-beside-the-labelled-draft",
  );
  const kept = approvedResult(
    tickets.release.material.spec,
    packet.fields,
    packet.origins,
    getVerifiedShape(tickets).types,
  );
  assert.equal(canonicalJson(kept), canonicalJson(packet.expect.saved));
  assert.ok(canonicalJson(kept.fields).includes("1.0"));
});

test("the TypeScript project exported from a pinned release loads and passes its own release check", async (t) => {
  const directory = mkdtempSync(join(tmpdir(), "workflow-studio-pinned-project-"));
  t.after(() => rmSync(directory, { recursive: true, force: true }));
  for (const [name, content] of Object.entries(table.project.files))
    writeFileSync(join(directory, name), content);
  // The project imports the client by its package name; this copy is that package.
  mkdirSync(join(directory, "node_modules/@workflow-studio"), { recursive: true });
  symlinkSync(
    here,
    join(directory, "node_modules/@workflow-studio/client"),
    "dir",
  );

  const baseline = textOf(rows.get(table.project.release));
  assert.equal(table.project.files["release-contract.json"], baseline);
  const candidates = {
    "same.json": [baseline, 0, "compatible", []],
    "published-again.json": [
      textOf(rows.get("tickets/release/second-release")),
      0,
      "compatible",
      [],
    ],
    "unpinned.json": [
      textOf(rows.get("unpinned/tickets/release/with-summary")),
      3,
      "review_required",
      ["certified_type_changed"],
    ],
    "refused.json": [
      textOf(rows.get("tickets/refused/draft-saved")),
      1,
      undefined,
      [],
    ],
  };
  for (const [name, [text, status, verdict, codes]] of Object.entries(
    candidates,
  )) {
    writeFileSync(join(directory, name), text);
    const ran = spawnSync(process.execPath, ["check-release.mjs", name], {
      cwd: directory,
      encoding: "utf8",
    });
    assert.equal(ran.status, status, `${name}: ${ran.stderr}`);
    if (verdict === undefined) continue;
    const report = JSON.parse(ran.stdout);
    assert.equal(report.status, verdict);
    assert.deepEqual(
      report.changes.map((change) => change.code),
      codes,
    );
  }

  // Its generated module binds the pinned release, definition included.
  const generated = await import(
    pathToFileURL(join(directory, "workflow.ts")).href
  );
  assert.equal(generated.releaseContractJson, baseline);
  const contract = await parseReleaseContract(generated.releaseContractJson);
  const outcome = await generated
    .bind(
      approvedRun(
        contract,
        { ...reviewed, ai_summary: "A draft." },
        { ...derived, ai_summary: "ai_draft" },
        reviewed,
        derived,
      ),
    )
    .reopen(runId)
    .observe();
  assert.deepEqual([outcome.state, outcome.approved], ["completed", true]);
});

test("certified bundle carries authored definitions and forbids imported proof", async () => {
  const original = ofKind("bundle").find((row) => row.expect.accepted && row.expect.carried?.valid);
  const base = await read(original);
  const caseDefinition = {
    name: "authored",
    form: { synthetic: "sample" },
    inputs: null,
    action: "approve",
    expected_outcome: "approved",
    expected: {},
  };
  const cases = [caseDefinition, { ...caseDefinition, name: "another" }, {
    ...caseDefinition, name: "returns", action: "reject", expected_outcome: "returned",
  }];
  const content = { ...base.content, cases };
  const authored = { ...base, content, digest: await sha256(content) };
  assert.deepEqual((await parseWorkflowBundle(canonicalJson(authored))).content.cases, cases);
  const forged = { ...content, cases: [{ ...caseDefinition, passed: true }, ...cases.slice(1)] };
  await assert.rejects(
    parseWorkflowBundle(canonicalJson({ ...base, content: forged, digest: await sha256(forged) })),
    StudioRequestError,
  );
});
