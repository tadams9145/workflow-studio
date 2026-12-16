import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const {
  outputFiles: [bundle],
} = await build({
  entryPoints: [new URL("../src/edit-history.ts", import.meta.url).pathname],
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
});
const { emptyHistory, record, undo, redo, undoShortcut } = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

test("an edit can be undone and redone, one edit at a time", () => {
  let history = emptyHistory();
  assert.equal(undo(history, "a"), null);
  assert.equal(redo(history, "a"), null);
  history = record(history, "a");
  history = record(history, "b");
  // Now at "c", with "a" and "b" behind it.
  const back = undo(history, "c");
  assert.equal(back.value, "b");
  const further = undo(back.history, back.value);
  assert.equal(further.value, "a");
  assert.equal(undo(further.history, further.value), null);
  const forward = redo(further.history, further.value);
  assert.equal(forward.value, "b");
  const again = redo(forward.history, forward.value);
  assert.equal(again.value, "c");
  assert.equal(redo(again.history, again.value), null);
});

test("a new edit after an undo drops what could have been redone", () => {
  let history = record(record(emptyHistory(), "a"), "b");
  const back = undo(history, "c");
  history = record(back.history, back.value);
  assert.equal(redo(history, "d"), null);
  assert.equal(undo(history, "d").value, "b");
});

test("only the most recent edits are kept", () => {
  let history = emptyHistory();
  for (let edit = 0; edit < 40; edit += 1) history = record(history, edit);
  let steps = 0;
  let value = 40;
  for (let back = undo(history, value); back; back = undo(history, value)) {
    ({ history, value } = back);
    steps += 1;
  }
  assert.equal(steps, 25);
  assert.equal(value, 15);
});

test("the shortcut is the platform's, and never a plain or text-field keystroke", () => {
  const key = (over) => ({
    key: "z",
    ctrlKey: false,
    metaKey: false,
    shiftKey: false,
    altKey: false,
    ...over,
  });
  assert.equal(undoShortcut(key({ ctrlKey: true }), false), "undo");
  assert.equal(undoShortcut(key({ metaKey: true }), false), "undo");
  assert.equal(
    undoShortcut(key({ metaKey: true, shiftKey: true, key: "Z" }), false),
    "redo",
  );
  assert.equal(undoShortcut(key({ ctrlKey: true, key: "y" }), false), "redo");
  // A single character on its own is never a shortcut.
  assert.equal(undoShortcut(key({}), false), null);
  assert.equal(undoShortcut(key({ ctrlKey: true, altKey: true }), false), null);
  assert.equal(undoShortcut(key({ ctrlKey: true, key: "x" }), false), null);
  // In a text field the keystroke undoes typing, as it does everywhere else.
  assert.equal(undoShortcut(key({ ctrlKey: true }), true), null);
});
