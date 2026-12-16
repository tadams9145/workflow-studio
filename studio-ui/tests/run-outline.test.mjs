import assert from "node:assert/strict";
import { test } from "node:test";
import {
  decisionWords,
  outlineFromJson,
  outlineStepWords,
  readRunOrOutline,
} from "../src/run-outline.ts";

const WHO =
  "Only the person or application that submitted this request, a reviewer, or an auditor, each within their scope for this type, can see its content.";

const outline = (visible = false) => ({
  id: "run_0123456789abcdef01234567",
  workflow_name: "Ticket review",
  release_id: "rel_0123456789abcdef01234567",
  version: 2,
  release_digest: "a".repeat(64),
  status: "completed",
  created_at: "2026-12-11T10:00:00+00:00",
  finished_at: "2026-12-11T10:05:00+00:00",
  reason: null,
  steps: [
    {
      sequence: 1,
      node_id: "triage",
      label: "Triage",
      status: "completed",
      time: "2026-12-11T10:01:00+00:00",
      outcome: "standard",
    },
  ],
  decision: {
    status: "approved",
    decided_by: "reviewer",
    decided_at: "2026-12-11T10:04:00+00:00",
  },
  content: { visible, who: WHO },
});
const runId = outline().id;
const run = { id: runId, inputs: { severity: "high" } };

function refusal(statusCode) {
  return Object.assign(new Error("Studio request failed."), {
    statusCode,
    code: "request_failed",
  });
}

/** A Studio answering the full run only to an entitled reader, and the outline to all. */
function studio(entitled, asked) {
  return async (path) => {
    asked.push(path);
    if (path.endsWith("/outline")) return outline(entitled);
    if (entitled) return run;
    throw refusal(403);
  };
}

test("a reader without a content role reads the outline first and is never refused", async () => {
  const asked = [];
  const read = await readRunOrOutline(studio(false, asked), runId, false);
  assert.deepEqual(asked, [`/runs/${runId}/outline`]);
  assert.equal(read.run, undefined);
  assert.equal(read.outline.content.who, WHO);
  assert.equal("inputs" in read.outline, false);
});

test("the submitter, told by the outline, reads the run itself", async () => {
  const asked = [];
  const read = await readRunOrOutline(studio(true, asked), runId, false);
  assert.deepEqual(read, { run });
  assert.deepEqual(asked, [`/runs/${runId}/outline`, `/runs/${runId}`]);
});

test("a reviewer reads the run directly, and the outline only when it is refused", async () => {
  const asked = [];
  assert.deepEqual(await readRunOrOutline(studio(true, asked), runId, true), { run });
  assert.deepEqual(asked, [`/runs/${runId}`]);
  const refused = [];
  const read = await readRunOrOutline(studio(false, refused), runId, true);
  assert.deepEqual(refused, [`/runs/${runId}`, `/runs/${runId}/outline`]);
  assert.equal(read.outline.content.visible, false);
});

test("a Studio without the outline is read as before", async () => {
  const asked = [];
  const read = await readRunOrOutline(
    async (path) => {
      asked.push(path);
      if (path.endsWith("/outline")) throw refusal(404);
      return run;
    },
    runId,
    false,
  );
  assert.deepEqual(read, { run });
  assert.deepEqual(asked, [`/runs/${runId}/outline`, `/runs/${runId}`]);
});

test("a reader outside the scope, or any other failure, cannot open the run", async () => {
  for (const failure of [refusal(403), refusal(404), refusal(409), new Error("offline")]) {
    await assert.rejects(
      readRunOrOutline(async () => {
        throw failure;
      }, runId, false),
    );
    await assert.rejects(
      readRunOrOutline(async () => {
        throw failure;
      }, runId, true),
    );
  }
});

test("an outline with content in it, or for another run, is refused", () => {
  assert.ok(outlineFromJson(outline(), runId));
  assert.ok(outlineFromJson(outline(true), runId));
  assert.equal(outlineFromJson({ ...outline(), inputs: {} }, runId), null);
  assert.equal(outlineFromJson({ ...outline(), result: {} }, runId), null);
  assert.equal(
    outlineFromJson({ ...outline(), content: { visible: "yes", who: WHO } }, runId),
    null,
  );
  assert.equal(outlineFromJson(outline(), "run_ffffffffffffffffffffffff"), null);
  assert.equal(outlineFromJson(null, runId), null);
});

test("the outline says who decided and when, and each step's route", () => {
  const { decision, steps } = outline();
  assert.equal(decisionWords(decision), "Approved by reviewer at 2026-12-11T10:04:00+00:00");
  assert.equal(
    decisionWords({ status: "pending", decided_by: null, decided_at: null }),
    "Waiting for a reviewer",
  );
  assert.equal(decisionWords(null), "No review in this run");
  assert.equal(outlineStepWords(steps[0]), "Triage · completed · route standard");
  assert.equal(
    outlineStepWords({ ...steps[0], outcome: undefined, code: "blocked_x" }),
    "Triage · completed · blocked_x",
  );
});
