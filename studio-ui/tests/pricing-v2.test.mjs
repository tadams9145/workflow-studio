import assert from "node:assert/strict";
import { test } from "node:test";
import {
  attachmentPath,
  checkStatusWords,
  decisionBody,
  downloadPath,
  extractedPrice,
  isPricingV2Run,
  isDifference,
  needsRaiserConfirmation,
  isContentRefusal,
  requestStateWords,
  runStatusWords,
  stepStatusWords,
  sourceRequestId,
  rowStatusWords,
  saveAttachment,
  sourcePrice,
  whereWords,
} from "../src/pricing-v2.ts";
import { parseWorkspaceRoute, workspaceHash } from "../src/workspace-route.ts";
import { asBlob, isBinaryDecode } from "../src/binary-response.ts";

const packet = (over = {}) => ({
  request: { request_id: "SYN-ACR-1", raiser_directory_id: "synthetic-raiser", ...over },
});

test("a difference is marked only where a document disagrees with the request", () => {
  for (const status of ["differs", "not-on-request"]) {
    assert.equal(isDifference({ status }), true);
  }
  for (const status of ["matches", "not-stated", "not-verified"]) {
    assert.equal(isDifference({ status }), false);
  }
  assert.equal(rowStatusWords("not-verified"), "Not verified");
  assert.equal(rowStatusWords("unknown"), "Not verified");
});

test("an AI-assisted check that added nothing never reads as passed", () => {
  assert.equal(checkStatusWords({ class: "ai-assisted", status: "passed" }), "Not verified");
  assert.equal(checkStatusWords({ class: "ai-assisted", status: "not-verified" }), "Not verified");
  assert.equal(checkStatusWords({ class: "ai-assisted", status: "fired" }), "Finding");
  assert.equal(checkStatusWords({ class: "source", status: "passed" }), "Passed");
  assert.equal(checkStatusWords({ class: "source", status: "not-applicable" }), "Not applicable");
});

test("source and extracted values are written with their units and places", () => {
  const row = { source: { requested_price: "150.00", currency: "USD" } };
  assert.equal(sourcePrice(row), "150.00 USD");
  assert.equal(sourcePrice({ source: null }), "Not on the request");
  assert.equal(extractedPrice({ price: "162.00", currency: null }), "162.00");
  assert.equal(extractedPrice({ price: "162.00", currency: "CAD" }), "162.00 CAD");
  assert.equal(extractedPrice({ price: null, currency: null }), "No price stated");
  assert.equal(
    whereWords({ attachment_id: "doc-1", line: 3 }, { "doc-1": "quote.txt" }),
    "quote.txt, line 3",
  );
  assert.equal(whereWords({ attachment_id: "doc-2", page: 2, line: 7 }, {}), "doc-2, page 2, line 7");
  assert.equal(whereWords(null, {}), "Location not given");
});

test("the raiser confirmation is sent only where the source named no identity", () => {
  assert.equal(needsRaiserConfirmation(packet()), false);
  assert.deepEqual(decisionBody("approve", packet(), true), {
    action: "approve",
    not_raiser_confirmed: false,
  });
  const unnamed = packet({ raiser_directory_id: null });
  assert.equal(needsRaiserConfirmation(unnamed), true);
  assert.deepEqual(decisionBody("return", unnamed, true), {
    action: "return",
    not_raiser_confirmed: true,
  });
  assert.deepEqual(decisionBody("approve", unnamed, false).not_raiser_confirmed, false);
});

test("download paths are encoded", () => {
  assert.equal(
    downloadPath("pr2-1", "doc a/b"),
    "/api/pricing-review/v2/runs/pr2-1/attachments/doc%20a%2Fb",
  );
});

test("an attachment is saved from what the gated helper read, and a refusal saves nothing", async () => {
  const saved = [];
  const env = {
    createObjectURL: (blob) => `blob:${blob.size}`,
    revokeObjectURL: () => {},
    save: (url, name) => saved.push([url, name]),
  };
  assert.equal(
    attachmentPath("pr2-1", "doc a/b"),
    "/pricing-review/v2/runs/pr2-1/attachments/doc%20a%2Fb",
  );
  await saveAttachment(async () => new Blob(["synthetic bytes"]), "price-list.txt", env);
  assert.deepEqual(saved, [["blob:15", "price-list.txt"]]);
  const refused = Object.assign(new Error("Not permitted"), { status: 403 });
  await assert.rejects(() => saveAttachment(async () => { throw refused; }, "x.txt", env), refused);
  assert.equal(saved.length, 1);
});

test("a binary decoder is told apart from a text decoder", () => {
  assert.equal(isBinaryDecode(asBlob), true);
  assert.equal(isBinaryDecode(async (text) => text), false);
  assert.equal(isBinaryDecode(undefined), false);
});

test("a version 2 run opens from the review route, and nothing else of its shape does", () => {
  const run = `pr2-${"a1".repeat(16)}`;
  assert.equal(isPricingV2Run(run), true);
  assert.deepEqual(parseWorkspaceRoute(`#/reviews/${run}`), { view: "reviews", reviewId: run });
  assert.equal(workspaceHash({ view: "reviews", reviewId: run }), `#/reviews/${run}`);
  for (const bad of ["pr2-", `pr2-${"A1".repeat(16)}`, `pr2-${"a1".repeat(17)}`, "pr2-x/../y"]) {
    assert.equal(isPricingV2Run(bad), false, bad);
    assert.equal(parseWorkspaceRoute(`#/reviews/${bad}`).invalid, true, bad);
  }
  assert.equal(isPricingV2Run(undefined), false);
  const legacy = `rev_${"0".repeat(24)}`;
  assert.deepEqual(parseWorkspaceRoute(`#/reviews/${legacy}`), { view: "reviews", reviewId: legacy });
});

test("a requester's states read plainly, and every refusal reads the same", () => {
  assert.equal(requestStateWords({ state: "refused", code: "request_not_available" }), "not available");
  assert.equal(requestStateWords({ state: "being_admitted" }), "being admitted");
  assert.equal(requestStateWords({ state: "admitted", run_status: "in_review" }), "waiting for a reviewer");
  assert.equal(requestStateWords({ state: "admitted", run_status: "approved" }), "approved");
  assert.equal(requestStateWords({ state: "admitted" }), "admitted");
  assert.equal(sourceRequestId.test("SYN-ACR-1a2b"), true);
  for (const bad of ["", " x", "-x", "a/b", "x".repeat(129)]) assert.equal(sourceRequestId.test(bad), false, bad);
});

test("version 2 of the pricing review is named by version, and version 1 keeps its name", async () => {
  const { typeKey, parseTypeKey, dialogTypes, keyOfType, readTypeDetail, createTypedDraft } =
    await import("../src/workflow-types.ts");
  const pin = (id, version) => ({ id, version, digest: `${id}-${version}` });
  const offered = [
    { id: "pricing-review", version: 1, workflow_id: "finance-acr-demo-v1", pin: pin("pricing-review", 1) },
    { id: "pricing-review", version: 2, workflow_id: null, pin: pin("pricing-review", 2) },
    { id: "supplier-onboarding", version: 1, workflow_id: null, pin: pin("supplier-onboarding", 1) },
  ];
  assert.deepEqual(offered.map((item) => typeKey(item, offered)), [
    "pricing-review",
    "pricing-review@2",
    "supplier-onboarding",
  ]);
  assert.deepEqual(dialogTypes({ offered, types: [] }), ["pricing-review@2", "supplier-onboarding"]);
  assert.deepEqual(parseTypeKey("pricing-review@2"), { id: "pricing-review", version: 2 });
  assert.deepEqual(parseTypeKey("pricing-review"), { id: "pricing-review" });
  assert.deepEqual(parseTypeKey("pricing-review@x"), { id: "pricing-review@x" });
  assert.equal(keyOfType({ pin: pin("pricing-review", 2) }, offered), "pricing-review@2");
  assert.equal(keyOfType({ pin: pin("pricing-review", 9) }, offered), undefined);
  const calls = [];
  const api = async (path, method, body) => {
    calls.push([path, method ?? "GET", body]);
    return {};
  };
  await readTypeDetail(api, "pricing-review@2");
  await readTypeDetail(api, "supplier-onboarding");
  await createTypedDraft(api, "pricing-review@2", { id: "desk", name: "Desk", optional: [] });
  assert.deepEqual(calls.map(([path, method]) => [path, method]), [
    ["/workflow-types/pricing-review?version=2", "GET"],
    ["/workflow-types/supplier-onboarding", "GET"],
    ["/workflow-types/pricing-review/workflows?version=2", "POST"],
  ]);
});

test("an observer reads a run's status in the requester's words", () => {
  assert.equal(runStatusWords("in_review"), "waiting for a reviewer");
  assert.equal(runStatusWords("approved"), "approved");
  assert.equal(runStatusWords("returned"), "returned");
  assert.equal(runStatusWords("some_new_state"), "some new state");
});

test("a step reads its status and version; its time is shown only where recorded", () => {
  const step = { id: "check", label: "Check", status: "completed", version: "3", time: null };
  assert.equal(stepStatusWords(step), "Completed · 3");
  assert.equal(stepStatusWords({ ...step, version: null, status: "no-draft" }), "No AI draft");
  assert.equal(stepStatusWords({ ...step, version: null, status: "waiting" }), "Waiting");
});

test("only a refusal of content leads a packet page to the run's outline", () => {
  assert.equal(isContentRefusal({ code: "content_not_permitted", statusCode: 403 }), true);
  for (const other of [
    { code: "unavailable", statusCode: 404 },
    { code: "permission_denied", statusCode: 403 },
    { code: "request_failed", statusCode: 403 },
    new Error("offline"),
    null,
  ])
    assert.equal(isContentRefusal(other), false);
});

test("a request whose run was retained says so, not that it was admitted", () => {
  assert.equal(
    requestStateWords({ state: "admitted", run_id: "pr2-1", run_status: "retained" }),
    "removed after its retention period",
  );
});
