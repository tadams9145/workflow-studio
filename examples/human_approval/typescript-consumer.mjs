/** Copy into an application with the local @workflow-studio/client tarball installed. */
import assert from "node:assert/strict";
import fs from "node:fs";
import { Client, StudioRequestError } from "@workflow-studio/client";

const [address, mode, ...extra] = process.argv.slice(2);
const acceptance = mode === "--acceptance";
assert(!extra.length && (mode === undefined || acceptance));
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
let dropApproval = false;
let droppedDecisionId;
let requests = 0;
const approvalKeys = [];
const client = new Client(async (path, options) => {
  const target = new URL(path, base);
  assert(target.origin === base.origin && target.pathname.startsWith("/api/"));
  const response = await fetch(target, {
    ...options,
    redirect: "error",
    headers: { ...options.headers, ...(cookie ? { cookie } : {}) },
    signal: AbortSignal.timeout(15000),
  });
  requests++;
  const issued = response.headers.get("set-cookie");
  if (issued) cookie = issued.split(";")[0];
  if (
    acceptance &&
    response.ok &&
    options.method === "POST" &&
    target.pathname.endsWith("/decisions")
  ) {
    const payload = JSON.parse(options.body);
    if (payload.decision === "approve") {
      approvalKeys.push(payload.idempotency_key);
      if (dropApproval) {
        dropApproval = false;
        droppedDecisionId = (await response.json()).decision.id;
        throw new Error("Synthetic loss after the HTTP acknowledgement.");
      }
    }
  }
  return response;
});
await client.connect();
// The default expects one reviewer code. Acceptance expects author, then reviewer.
const codes = fs.readFileSync(0, "utf8").trim().split(/\r?\n/);
assert.equal(codes.length, acceptance ? 2 : 1);
if (acceptance) await client.signInFixture(codes[0]);
const accessCode = codes.at(-1);
const draft = (await client.workflows()).find(
  (d) => d.spec.id === "service-review",
);
assert(draft);
const release = await client.publish(draft.spec.id, draft.revision);
const accepted = await client.submitRun(
  release.id,
  { case_id: "CASE-1042" },
  "typescript-approval-001",
);
const run = await client.waitForRun(accepted.id);
assert(run.approval);
const packet = await client.getReview(run.approval.review_id);
const request = {
  packet_digest: packet.packet_digest,
  decision: "approve",
  reason: "Reviewed synthetic source receipts and the exact proposed result.",
  idempotency_key: "typescript-decision-001",
};
let rejectionPacket;
let stale;
if (acceptance) {
  assert.equal(run.status, "awaiting_review");
  assert.equal(run.result, null);
  assert.equal(packet.decision, null);
  await assert.rejects(
    client.decideReview(packet.packet.id, request),
    (error) => error instanceof StudioRequestError && error.statusCode === 403,
  );
  const rejecting = await client.submitRun(
    release.id,
    { case_id: "CASE-1043" },
    "typescript-rejection-001",
  );
  const waiting = await client.waitForRun(rejecting.id);
  assert.equal(waiting.status, "awaiting_review");
  assert(waiting.approval);
  rejectionPacket = await client.getReview(waiting.approval.review_id);
  const blocked = await client.submitRun(
    release.id,
    { case_id: "CASE-STALE" },
    "typescript-review-stale-001",
  );
  stale = await client.waitForRun(blocked.id);
  assert.equal(stale.status, "blocked");
  assert.equal(stale.reason.code, "stale_source");
  assert.equal(stale.result, null);
  assert(!stale.approval);
}
await client.signInFixture(accessCode);
let committed;
if (acceptance) {
  dropApproval = true;
  await assert.rejects(
    client.decideReview(packet.packet.id, request),
    (error) =>
      error instanceof StudioRequestError &&
      error.statusCode === undefined &&
      error.requestKey === request.idempotency_key,
  );
  assert(droppedDecisionId);
  committed = await client.getReview(packet.packet.id);
  assert.equal(committed.decision.id, droppedDecisionId);
}
const decision = await client.decideReview(packet.packet.id, request);
if (acceptance) {
  assert.deepEqual(decision, committed);
  assert.deepEqual(approvalKeys, [
    request.idempotency_key,
    request.idempotency_key,
  ]);
} else {
  assert.deepEqual(
    await client.decideReview(packet.packet.id, request),
    decision,
  );
}
const finished = await client.waitForRun(run.id);
assert.equal(finished.status, "completed");
assert.equal(finished.result.review, "approved");
assert.deepEqual(finished.result.fields, packet.packet.fields);
const receipt = await client.evidence(run.id, finished.result.receipt_id);
const reviewReceipt = await client.evidence(run.id, finished.receipts.review);
assert.equal(reviewReceipt.payload.decision_id, decision.decision.id);
const trace = [receipt.id, reviewReceipt.id];
let outcomes = {};
if (rejectionPacket) {
  const rejection = await client.decideReview(rejectionPacket.packet.id, {
    packet_digest: rejectionPacket.packet_digest,
    decision: "reject",
    reason: "The synthetic proposal needs revision.",
    idempotency_key: "typescript-reject-decision-001",
  });
  const rejected = await client.waitForRun(rejectionPacket.packet.run_id);
  assert.equal(rejected.status, "rejected");
  assert.equal(rejected.result, null);
  assert(!rejected.receipts.publish);
  const rejectionReceipt = await client.evidence(
    rejected.id,
    rejected.receipts.review,
  );
  assert.equal(rejectionReceipt.payload.decision_id, rejection.decision.id);
  assert.equal(reviewReceipt.payload.review_id, packet.packet.id);
  assert.equal(reviewReceipt.payload.packet_digest, packet.packet_digest);
  const model = await client.evidence(
    run.id,
    receipt.lineage.summary.receipt_id,
  );
  const source = await client.evidence(
    run.id,
    model.lineage.description.receipt_id,
  );
  assert.equal(source.operation_id, "case.lookup.v1");
  trace.splice(1, 0, model.id, source.id);
  outcomes = {
    author_decision_denied: true,
    lost_response_replayed: true,
    rejected_run: rejected.id,
    rejected_status: rejected.status,
    blocked_run: stale.id,
    blocked_reason: stale.reason.code,
    loopback_responses: requests,
  };
}
console.log(
  JSON.stringify(
    {
      mode: "synthetic/loopback",
      installed_sdk: "@workflow-studio/client",
      run_id: run.id,
      status: finished.status,
      review_id: packet.packet.id,
      decision_id: decision.decision.id,
      receipt_trace: trace,
      decision_replay: true,
      ...outcomes,
    },
    null,
    2,
  ),
);
