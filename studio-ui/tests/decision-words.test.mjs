// The words every screen uses for a return, and the note on a pricing packet with no AI draft.
import assert from "node:assert/strict";
import { test } from "node:test";
import * as words from "../src/decision-words.ts";

test("a return reads Returned wherever a review's state is shown", () => {
  assert.equal(words.reviewStateWords.rejected, "Returned");
  assert.equal(words.returnedWords.press, "Return packet");
});

test("a pricing packet with no AI draft says so; one with a draft, or another workflow's, does not", () => {
  const drafted = { fields: { ai_summary: "Synthetic draft." }, origins: { ai_summary: "ai_draft" } };
  const refused = { fields: { requested: "118.00" }, origins: { requested: "caller" } };
  assert.equal(words.missingDraftNote(true, drafted), null);
  assert.equal(words.missingDraftNote(true, refused), words.NO_DRAFT_NOTE);
  assert.equal(words.missingDraftNote(false, refused), null);
  // A summary that does not come from the AI draft is not an AI draft.
  assert.equal(
    words.missingDraftNote(true, { fields: { ai_summary: "x" }, origins: { ai_summary: "caller" } }),
    words.NO_DRAFT_NOTE,
  );
});
