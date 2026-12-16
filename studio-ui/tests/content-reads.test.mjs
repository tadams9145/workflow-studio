import assert from "node:assert/strict";
import { test } from "node:test";
import { readWords, readsPath } from "../src/content-reads.ts";

test("each read names who read which kind of content", () => {
  const read = { reader: "reviewer", request_id: "pr2-1", content: "attachment", read_at: "t" };
  assert.equal(readWords(read), "reviewer read an attachment");
  assert.equal(readWords({ ...read, content: "packet" }), "reviewer read the review packet");
  assert.equal(readWords({ ...read, content: "draft" }), "reviewer read an AI draft");
});

test("one route lists a run's reads, whichever store holds it", () => {
  assert.equal(readsPath("pr2-abc"), "/runs/pr2-abc/access-records");
  assert.equal(readsPath("run_0123"), "/runs/run_0123/access-records");
  assert.equal(readsPath("a/b"), "/runs/a%2Fb/access-records");
});
