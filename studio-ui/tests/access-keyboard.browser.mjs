// Run against a fresh, isolated local Studio --demo --no-worker on loopback.
// node studio-ui/tests/access-keyboard.browser.mjs http://127.0.0.1:PORT
// Supply the synthetic fixture codes as a role-to-code JSON object on stdin.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const subject = "browser-keyboard-grantee";
const grantPath = `/api/access/scope-grants/pricing-review/${subject}`;
let stage = "configure isolated browser";
let browser;

async function tabTo(page, target, key = "Tab") {
  await target.waitFor();
  for (let i = 0; i < 40; i += 1) {
    if (await target.evaluate((element) => element === document.activeElement))
      return;
    await page.keyboard.press(key);
  }
  throw new Error("Could not reach control from the keyboard");
}

async function focused(target) {
  assert.ok(
    await target.evaluate((element) => element === document.activeElement),
    "Unexpected focus",
  );
}

async function describes(page, selector, message) {
  const cdp = await page.context().newCDPSession(page);
  try {
    const { root } = await cdp.send("DOM.getDocument");
    const { nodeId } = await cdp.send("DOM.querySelector", {
      nodeId: root.nodeId,
      selector,
    });
    const { nodes } = await cdp.send("Accessibility.getPartialAXTree", {
      nodeId,
      fetchRelatives: false,
    });
    assert.ok(
      nodes[0]?.description?.value.includes(message),
      "Chromium exposes the field error description",
    );
  } finally {
    await cdp.detach();
  }
}

async function press(page, target, key = "Enter") {
  await tabTo(page, target);
  await page.keyboard.press(key);
}

async function axe(page, selector) {
  if (!(await page.evaluate(() => Boolean(window.axe)))) {
    // Evaluate the local axe bundle inside Chromium despite Studio's inline script CSP.
    await page.evaluate(
      readFileSync(fileURLToPath(import.meta.resolve("axe-core")), "utf8"),
    );
  }
  const violations = await page.evaluate(async (scope) => {
    await Promise.allSettled(
      document
        .getAnimations()
        .filter((animation) =>
          Number.isFinite(animation.effect?.getComputedTiming().endTime),
        )
        .map((animation) => animation.finished),
    );
    const result = await window.axe.run(scope, {
      runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
    });
    return result.violations.map(({ id }) => id);
  }, selector);
  if (violations.length) throw new Error(`axe rules: ${violations.join(", ")}`);
}

async function signIn(origin, code, hash = "") {
  const context = await browser.newContext({ serviceWorkers: "block" });
  await context.route("**/*", (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort(),
  );
  const session = await context.request.get(`${origin}/api/session`);
  assert.equal(session.status(), 200);
  const signedIn = await context.request.post(
    `${origin}/api/session/identity`,
    {
      data: { access_code: code },
      headers: { "x-studio-csrf": (await session.json()).csrf },
    },
  );
  assert.equal(signedIn.status(), 200);
  const page = await context.newPage();
  page.setDefaultTimeout(5000);
  await page.goto(`${origin}/${hash}`);
  // The document opened a browser session after the initial API sign-in.
  const opened = await context.request.get(`${origin}/api/session`);
  assert.equal(opened.status(), 200);
  return { context, page, csrf: (await opened.json()).csrf };
}

function mutation(page, method, path = grantPath) {
  return page.waitForResponse(
    (response) =>
      new URL(response.url()).pathname === path &&
      response.request().method() === method,
  );
}

try {
  const origin = process.argv[2];
  assert.match(origin, /^http:\/\/127\.0\.0\.1:\d+$/);
  const codes = JSON.parse(readFileSync(0, "utf8"));
  browser = await chromium.launch({
    headless: true,
    executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
    args: [
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
      "--disable-quic",
      "--no-proxy-server",
    ],
  });
  const { page } = await signIn(origin, codes["release-owner"]);
  const errors = [];
  page.on("pageerror", () => errors.push("page error"));
  const keyboard = page.keyboard;

  stage = "enter the role-authorized view and check eligible types";
  await press(
    page,
    page
      .getByRole("navigation", { name: "Workspace views" })
      .getByRole("button", { name: "Access" }),
  );
  const scope = page.getByRole("region", { name: "Scope grants" });
  const form = scope.getByRole("form", { name: "Grant a scope" });
  const type = form.getByRole("combobox", { name: "Type" });
  await type
    .getByRole("option", { name: "Pricing change review" })
    .waitFor({ state: "attached" });
  const catalog = await page.context().request.get(`${origin}/api/access/scope-types`);
  assert.equal(catalog.status(), 200);
  const offered = await catalog.json();
  assert.deepEqual(
    await type.locator("option[value]:not([value=''])").evaluateAll((items) =>
      items.map((item) => [item.value, item.label])),
    offered.map((item) => [item.id, item.label]),
  );
  const initialRows = await scope.locator("tbody tr").allInnerTexts();
  assert.equal(await type.inputValue(), "");
  await tabTo(page, type);
  assert.ok(
    await type.evaluate((element) => element.matches(":focus-visible")),
  );
  await axe(page, ".access-view");

  stage = "validate the inline form and grant a scope by keyboard";
  await keyboard.type("Pricing");
  assert.equal(await type.inputValue(), "pricing-review");
  const objectId = form.getByRole("textbox", { name: "Object ID" });
  const grant = form.getByRole("button", { name: "Grant scope" });
  await keyboard.press("Tab");
  await focused(objectId);
  await keyboard.type("bad syntax");
  await press(page, grant);
  await focused(objectId);
  await describes(page, "#grant-subject", "Enter an object ID");
  assert.equal(await objectId.getAttribute("aria-invalid"), "true");
  await keyboard.press("ControlOrMeta+a");
  await keyboard.type(subject);
  assert.equal(await objectId.getAttribute("aria-invalid"), null);
  await press(page, form.getByRole("checkbox", { name: "All values" }), "Space");
  const created = mutation(page, "PUT");
  await press(page, grant);
  assert.equal((await created).status(), 200);
  await scope
    .getByRole("status")
    .filter({ hasText: "Scope granted." })
    .waitFor();
  const row = scope.getByRole("row").filter({ hasText: subject });
  await row.waitFor();
  await page.setViewportSize({ width: 320, height: 800 });
  assert.ok(
    await page.evaluate(() => {
      const view = document.querySelector(".access-view");
      return view.scrollWidth <= view.clientWidth;
    }),
    "The populated Access view fits at 320 CSS pixels",
  );
  await page.setViewportSize({ width: 1280, height: 720 });

  stage =
    "trap focus and handle validation and server refusal in the change dialog";
  const change = row.getByRole("button", { name: /^Change/ });
  await press(page, change, "Space");
  const edit = page.getByRole("dialog", { name: "Change scope grant" });
  const all = edit.getByRole("checkbox", { name: "All values" });
  const values = edit.getByRole("textbox", { name: "Values" });
  const save = edit.getByRole("button", { name: "Save scope grant" });
  await edit.waitFor();
  await focused(all);
  await keyboard.press("Shift+Tab");
  await focused(edit.getByRole("button", { name: "Close" }));
  await keyboard.press("Tab");
  await focused(all);
  await keyboard.press("Space");
  await press(page, save);
  await focused(values);
  await describes(page, "#edit-grant-values", "Name at least one value");
  await keyboard.type("UNKNOWN");
  const refused = mutation(page, "PUT");
  await press(page, save);
  const refusal = await refused;
  assert.equal(refusal.status(), 422);
  assert.equal((await refusal.json()).code, "invalid_scope");
  await edit
    .getByRole("alert")
    .filter({ hasText: "This Studio has no such division." })
    .waitFor();
  assert.match(
    await edit.ariaSnapshot(),
    /alert: This Studio has no such division/,
  );
  await focused(save);
  await axe(page, '[role="dialog"]');

  stage = "save a corrected scope and restore focus";
  await tabTo(page, values, "Shift+Tab");
  await keyboard.press("ControlOrMeta+a");
  await keyboard.type("DEMO");
  const changed = mutation(page, "PUT");
  await press(page, save);
  assert.equal((await changed).status(), 200);
  await scope
    .getByRole("status")
    .filter({ hasText: "Scope grant changed." })
    .waitFor();
  await focused(change);

  stage = "cancel then confirm revocation and verify persistence";
  const remove = row.getByRole("button", { name: /^Remove/ });
  await press(page, remove);
  const revoke = page.getByRole("dialog", { name: "Remove scope grant" });
  await revoke.waitFor();
  await focused(revoke.getByRole("button", { name: "Cancel" }));
  await axe(page, '[role="dialog"]');
  await keyboard.press("Escape");
  await revoke.waitFor({ state: "detached" });
  // Radix restores focus after the portalled focus scope unmounts.
  await page.waitForFunction(() =>
    document.activeElement?.getAttribute("aria-label")?.startsWith("Remove "),
  );
  await focused(remove);
  assert.equal(await row.count(), 1);

  await keyboard.press("Enter");
  await revoke.waitFor();
  const removed = mutation(page, "DELETE");
  await press(page, revoke.getByRole("button", { name: "Remove scope grant" }));
  assert.equal((await removed).status(), 200);
  await scope
    .getByRole("status")
    .filter({ hasText: "Scope removed." })
    .waitFor();
  await focused(scope.getByRole("heading", { name: "Scope grants" }));
  await page.reload();
  await type
    .getByRole("option", { name: "Pricing change review" })
    .waitFor({ state: "attached" });
  assert.equal(await row.count(), 0);
  assert.deepEqual(await scope.locator("tbody tr").allInnerTexts(), initialRows);

  stage = "switch the populated grant form after a refused division";
  await tabTo(page, type);
  await keyboard.type("Pricing");
  assert.equal(await type.inputValue(), "pricing-review");
  await tabTo(page, objectId);
  await keyboard.type(subject);
  const department = form.getByRole("textbox", { name: "Values" });
  await tabTo(page, department);
  await keyboard.type("UNKNOWN");
  const unknown = mutation(page, "PUT");
  await press(page, grant);
  assert.equal((await unknown).status(), 422);
  const oldMessage = scope.getByRole("alert").filter({ hasText: "This Studio has no such division." });
  await oldMessage.waitFor();
  await tabTo(page, type, "Shift+Tab");
  await keyboard.type("Synthetic invoice");
  assert.equal(await type.inputValue(), "invoice-discrepancy");
  await form.getByText(/department values include/).waitFor();
  assert.equal(await oldMessage.count(), 0, "the division refusal belongs to the prior type");
  assert.equal(await objectId.inputValue(), subject);
  assert.equal(await department.inputValue(), "");
  assert.equal(await form.getByRole("checkbox", { name: "All values" }).isChecked(), false);
  await describes(page, 'form[aria-label="Grant a scope"] button[type="submit"]',
    "replaces all existing values for this recipient across every version of the selected type");

  stage = "grant a named department by keyboard";
  await tabTo(page, department);
  await keyboard.type("OPS");
  const granted = mutation(page, "PUT", `/api/access/scope-grants/invoice-discrepancy/${subject}`);
  await press(page, grant);
  assert.deepEqual((await (await granted).json()).values, ["OPS"]);
  await row.getByRole("cell", { name: "department: OPS" }).waitFor();
  await row.getByRole("button", { name: /^Change/ }).waitFor();
  const success = scope.getByRole("status").filter({ hasText: "Scope granted." });
  await success.waitFor();
  await tabTo(page, type, "Shift+Tab");
  await keyboard.type("Pricing");
  assert.equal(await type.inputValue(), "pricing-review");
  assert.equal(await success.count(), 0);
  assert.equal(await department.inputValue(), "");

  stage = "register and remove an application by keyboard";
  const apps = page.getByRole("region", { name: "Calling applications" });
  const appId = apps.getByRole("textbox", { name: "Object ID" });
  const name = apps.getByRole("textbox", { name: "Display name" });
  const workflows = apps.getByRole("textbox", { name: "Workflow IDs" });
  const register = apps.getByRole("button", { name: "Register application" });
  await tabTo(page, appId);
  await keyboard.type("d4e5f6a7-1234-4f67-8901-a1b2c3d4e5f6");
  await press(page, register);
  await focused(name);
  await describes(page, "#app-name", "Give the application a display name");
  await keyboard.type("Keyboard test caller");
  await keyboard.press("Tab");
  await focused(workflows);
  await keyboard.type("pricing-review");
  await press(page, register);
  await apps
    .getByRole("status")
    .filter({ hasText: "Application registered." })
    .waitFor();
  await press(
    page,
    apps.getByRole("button", { name: "Remove Keyboard test caller" }),
  );
  const removeApp = page.getByRole("dialog", {
    name: "Remove calling application",
  });
  await removeApp.waitFor();
  await axe(page, '[role="dialog"]');
  await press(
    page,
    removeApp.getByRole("button", { name: "Remove calling application" }),
  );
  await apps
    .getByRole("status")
    .filter({ hasText: "Application removed." })
    .waitFor();
  await focused(apps.getByRole("heading", { name: "Calling applications" }));

  stage = "verify server block refusal, block a caller and unblock by keyboard";
  const blocks = page.getByRole("region", { name: "Blocks" });
  const blockId = blocks.getByRole("textbox", { name: "Object ID" });
  const block = blocks.getByRole("button", { name: "Block caller" });
  await tabTo(page, blockId);
  await keyboard.type("release-owner");
  const blockedSelf = mutation(page, "PUT", "/api/access/blocks/release-owner");
  await press(page, block);
  const blockRefusal = await blockedSelf;
  assert.equal(blockRefusal.status(), 409);
  assert.equal((await blockRefusal.json()).code, "self_block");
  await blocks
    .getByRole("alert")
    .filter({ hasText: "Ask another release owner" })
    .waitFor();
  await focused(block);
  await tabTo(page, blockId, "Shift+Tab");
  await keyboard.press("ControlOrMeta+a");
  await keyboard.type(subject);
  await press(page, block);
  await blocks
    .getByRole("status")
    .filter({ hasText: "Caller blocked." })
    .waitFor();
  await press(page, blocks.getByRole("button", { name: /^Unblock/ }));
  const unblock = page.getByRole("dialog", { name: "Unblock caller" });
  await unblock.waitFor();
  await axe(page, '[role="dialog"]');
  await press(page, unblock.getByRole("button", { name: "Unblock caller" }));
  await blocks
    .getByRole("status")
    .filter({ hasText: "Caller unblocked." })
    .waitFor();
  await focused(blocks.getByRole("heading", { name: "Blocks" }));

  stage = "open dark, choose light and the system's theme by keyboard, and keep the choice";
  const themeState = () =>
    page.evaluate(() => {
      const root = document.documentElement;
      const style = getComputedStyle(root);
      return {
        attribute: root.dataset.theme ?? null,
        stored: Object.keys(localStorage).map((key) => [key, localStorage.getItem(key)]),
        background: style.getPropertyValue("--background").trim(),
        scheme: style.colorScheme,
      };
    });
  const themeChoice = (name) =>
    page
      .getByRole("group", { name: "Theme" })
      .getByRole("radio", { name, exact: true });
  assert.deepEqual(await themeState(), {
    attribute: null,
    stored: [],
    background: "#171717",
    scheme: "dark",
  });
  assert.ok(await themeChoice("Dark").isChecked());
  await page.getByRole("button", { name: "Switch fixture identity" }).focus();
  await tabTo(page, themeChoice("Dark"));
  await keyboard.press("ArrowRight");
  await focused(themeChoice("Light"));
  // The theme changes at once. Colours easing between two inverted palettes pass through
  // text too faint to read, so nothing may be left animating between the themes.
  const easing = () =>
    page.evaluate(
      () =>
        document
          .getAnimations()
          .filter((animation) => Number.isFinite(animation.effect?.getComputedTiming().endTime))
          .length,
    );
  assert.equal(await easing(), 0, "nothing eases from dark to light");
  assert.deepEqual(await themeState(), {
    attribute: "light",
    stored: [["workflow-studio.theme", "light"]],
    background: "#f5f5f5",
    scheme: "light",
  });
  await axe(page, ".access-view");
  await page.reload();
  assert.ok(await themeChoice("Light").isChecked());
  assert.equal((await themeState()).attribute, "light");
  await page.getByRole("button", { name: "Switch fixture identity" }).focus();
  await tabTo(page, themeChoice("Light"));
  await keyboard.press("ArrowRight");
  await focused(themeChoice("Match system"));
  await page.emulateMedia({ colorScheme: "light" });
  assert.equal(await easing(), 0, "nothing eases when the system changes to light");
  assert.deepEqual(await themeState(), {
    attribute: "system",
    stored: [["workflow-studio.theme", "system"]],
    background: "#f5f5f5",
    scheme: "light",
  });
  await page.emulateMedia({ colorScheme: "dark" });
  assert.equal(await easing(), 0, "nothing eases when the system changes to dark");
  assert.equal((await themeState()).background, "#171717");
  await keyboard.press("ArrowRight");
  await focused(themeChoice("Dark"));
  assert.equal(await easing(), 0, "nothing eases back to dark");
  assert.deepEqual(await themeState(), {
    attribute: null,
    stored: [],
    background: "#171717",
    scheme: "dark",
  });

  stage = "verify requester and auditor restrictions through the local bridge";
  for (const role of ["requester", "auditor"]) {
    const denied = await signIn(origin, codes[role], "#/access");
    await denied.page
      .getByText(
        "Only a release owner manages scopes, calling applications and blocks.",
      )
      .waitFor();
    const nav = denied.page.getByRole("navigation", {
      name: "Workspace views",
    });
    assert.equal(await nav.getByRole("button", { name: "Access" }).count(), 0);
    const response = await denied.context.request.delete(
      `${origin}${grantPath}`,
      {
        headers: { "x-studio-csrf": denied.csrf },
      },
    );
    assert.equal(response.status(), 403);
    assert.equal((await response.json()).code, "permission_denied");
    await denied.context.close();
  }
  assert.deepEqual(errors, []);
  console.log(
    "PASS Manage access keyboard journey, 320 CSS pixel reflow, Chromium accessibility semantics, five focused axe scans in the dark theme and one in light, and the theme choice",
  );
} catch (error) {
  const diagnostics = error.message.startsWith("axe rules: ")
    ? error.message
    : "";
  console.error(
    `FAIL Manage access at ${stage}${diagnostics ? ` — ${diagnostics}` : ""}`,
  );
  process.exitCode = 1;
} finally {
  await browser?.close();
}
