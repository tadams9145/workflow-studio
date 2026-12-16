import assert from "node:assert/strict";
import test from "node:test";

import { shouldReturnFocus } from "../src/focus-return.ts";

const body = { tag: "body" };
const button = (connected = true, disabled = false) => ({ isConnected: connected, disabled });

test("focus goes back to the control only when it fell to the page", () => {
  assert.equal(shouldReturnFocus(body, button(), body), true);
  assert.equal(shouldReturnFocus(null, button(), body), true);
  // Someone or something has put focus elsewhere: leave it there.
  assert.equal(shouldReturnFocus({ tag: "textarea" }, button(), body), false);
  // A control that left the page, or is still disabled, cannot take it.
  assert.equal(shouldReturnFocus(body, button(false), body), false);
  assert.equal(shouldReturnFocus(body, button(true, true), body), false);
  assert.equal(shouldReturnFocus(body, null, body), false);
});
