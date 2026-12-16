/** Copy into an application with the local @workflow-studio/client tarball installed. */
import assert from "node:assert/strict";
import fs from "node:fs";
import { Client } from "@workflow-studio/client";

const [address, bundleFile] = process.argv.slice(2);
const base = new URL(address);
if (
  base.protocol !== "http:" ||
  base.hostname !== "127.0.0.1" ||
  !base.port ||
  base.pathname !== "/" ||
  base.search ||
  base.hash ||
  base.username ||
  base.password
)
  throw new Error("Use an explicit loopback server address.");
let cookie = "";
const client = new Client(async (path, options) => {
  const response = await fetch(new URL(path, base), {
    ...options,
    headers: { ...options.headers, ...(cookie ? { cookie } : {}) },
    signal: AbortSignal.timeout(15000),
  });
  const issued = response.headers.get("set-cookie");
  if (issued) cookie = issued.split(";")[0];
  return response;
});
await client.connect();
const bundle = JSON.parse(fs.readFileSync(bundleFile, "utf8"));
const existing = (await client.workflows()).find(
  (d) => d.spec.id === bundle.content.workflow.id,
);
if (existing)
  throw new Error("Use a fresh synthetic workspace for this rehearsal.");
const draft = await client.importBundle(bundle);
for (const operation of bundle.content.operations)
  await client.approveFixture(operation.id);
const release = await client.publish(draft.spec.id, draft.revision);
const accepted = await client.submitRun(
  release.id,
  draft.spec.example_input,
  "typescript-consumer-demo",
);
const run = await client.waitForRun(accepted.id);
assert.equal(run.status, "completed");
assert.equal(run.result.fields.profile.credit_limit, "1250.00");
const receipt = await client.evidence(run.id, run.result.receipt_id);
const source = await client.evidence(
  run.id,
  receipt.lineage.supplier.receipt_id,
);
assert.equal(source.operation_id, "supplier.lookup.v1");
assert.deepEqual(receipt.lineage.supplier.path, ["name"]);
assert.equal(
  (
    await client.submitRun(
      release.id,
      draft.spec.example_input,
      "typescript-consumer-demo",
    )
  ).id,
  run.id,
);
console.log(
  JSON.stringify(
    {
      mode: "synthetic/loopback",
      installed_sdk: "@workflow-studio/client",
      run: run.status,
      execution: run.execution.mode,
      receipt_trace: "passed",
      request_replay: "passed",
    },
    null,
    2,
  ),
);
