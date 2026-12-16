import assert from "node:assert/strict";
import { chromium } from "playwright";

const origin = "http://127.0.0.1:8807";
let input = "";
for await (const chunk of process.stdin) input += chunk;
const { developer, requester } = JSON.parse(input);
const codes = { developer, requester };
const browser = await chromium.launch({
  executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
  headless: true,
  args: [
    "--disable-background-networking",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  ],
});
const button = (target, name) =>
  target.getByRole("button", { name, exact: true });
const heading = (target, name) =>
  target.getByRole("heading", { name, exact: true });
const sameIdentity = (page, role) =>
  page.locator(".identity-label").getByText(role, { exact: true }).waitFor();
async function beginSwitch(page, role) {
  await button(page, "Switch fixture identity").click();
  const dialog = page.getByRole("dialog", {
    name: "Switch synthetic identity",
  });
  await dialog.getByLabel("Fixture access code").fill(codes[role]);
  await button(dialog, "Use fixture identity").click();
  return dialog;
}
async function switchIdentity(page, role) {
  await beginSwitch(page, role);
  await sameIdentity(page, role);
}
function nav(page, name) {
  return button(
    page.getByRole("navigation", { name: "Workspace views" }),
    name,
  );
}
async function assertFocused(element) {
  assert.equal(
    await element.evaluate((node) => document.activeElement === node),
    true,
  );
}
async function createDraft(context, type, id, name) {
  const session = await (
    await context.request.get(`${origin}/api/session`)
  ).json();
  const response = await context.request.post(
    `${origin}/api/workflow-types/${type}/workflows`,
    {
      headers: {
        "x-studio-csrf": session.csrf,
        "x-studio-authoring-surface": "canvas",
      },
      data: { id, name, optional: [] },
    },
  );
  assert.equal(response.status(), 201);
}

try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1000 },
  });
  await context.route("**/*", (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort(),
  );
  const first = await context.newPage();
  first.on("dialog", (dialog) =>
    dialog.type() === "beforeunload" ? dialog.accept() : dialog.dismiss(),
  );
  await first.goto(origin);
  await switchIdentity(first, "developer");
  // Opt in to the full minute of startup backoff. Only this tab's opening
  // session reads are simulated. The reload must fetch a fresh document.
  if (process.argv.includes("--delayed-startup")) {
    const tab = await context.newPage();
    try {
      let reads = 0;
      await tab.route("**/api/session", (route) => {
        reads++;
        return route.fulfill({
          status: 401,
          json: { code: "session_expired", message: "Reload the page." },
        });
      });
      await tab.goto(origin);
      const reload = button(tab, "Reload workspace");
      await reload.waitFor({ timeout: 90_000 });
      assert.equal(reads, 35);
      await tab.unroute("**/api/session");
      const navigation = tab.waitForResponse(
        (res) => res.request().resourceType() === "document" && res.ok(),
      );
      await Promise.all([navigation, reload.click()]);
      await sameIdentity(tab, "developer");
      await nav(tab, "API & SDK").waitFor();
      console.log("PASS expired startup, document reload and workspace recovery");
    } finally {
      await tab.close();
    }
  }
  const pricingId = "finance-acr-demo-v1";
  await createDraft(
    context,
    "pricing-review",
    pricingId,
    "Synthetic pricing review",
  );
  const supplierId = "synthetic-supplier-desk";
  const supplierName = "Synthetic supplier desk";
  await createDraft(context, "supplier-onboarding", supplierId, supplierName);
  await first.goto(`${origin}/#/workflows/${supplierId}`);
  const cases = first.getByRole("region", {
    name: "Example cases",
    exact: true,
  });
  const firstCase = cases
    .getByRole("group", { name: "Case 1", exact: true })
    .getByRole("textbox", { name: "Name", exact: true });
  const caseName = "Synthetic case edited in this tab";
  await firstCase.fill(caseName);
  await first.reload();
  await button(cases, "Discard case changes").waitFor();
  assert.equal(await firstCase.inputValue(), caseName);
  const caseSwitch = await beginSwitch(first, "requester");
  await caseSwitch.getByText(supplierName, { exact: true }).waitFor();
  await caseSwitch
    .getByRole("alert")
    .filter({ hasText: "have not been run" })
    .waitFor();
  await first.keyboard.press("Escape");
  await button(cases, "Discard case changes").click();
  assert.notEqual(await firstCase.inputValue(), caseName);

  await first.goto(`${origin}/#/workflows/service-brief`);
  await nav(first, "API & SDK").click();
  const name = first.getByRole("textbox", { name: "Workflow name" });
  await first.locator("#workflow-name[readonly]").waitFor();
  assert.equal(await name.isEditable(), false);
  // The built-in service example belongs to Python. Edit a separate canvas copy.
  const exampleDraft = await context.request.get(`${origin}/api/workflows/service-brief`);
  assert.equal(exampleDraft.status(), 200);
  const { spec, authoring_surface } = await exampleDraft.json();
  assert.equal(authoring_surface, "python");
  const session = await (await context.request.get(`${origin}/api/session`)).json();
  const copyId = "synthetic-service-copy";
  const copy = await context.request.put(`${origin}/api/workflows/${copyId}`, {
    headers: {
      "x-studio-csrf": session.csrf,
      "x-studio-authoring-surface": "canvas",
    },
    data: { revision: 0, spec: { ...spec, id: copyId, name: "Synthetic service copy" } },
  });
  assert.equal(copy.status(), 200);
  assert.equal((await copy.json()).authoring_surface, "canvas");
  await first.goto(`${origin}/#/workflows/${copyId}`);
  await first.reload();
  await nav(first, "API & SDK").click();
  await first.locator("#workflow-name:not([readonly])").waitFor();
  assert.equal(await name.inputValue(), "Synthetic service copy");
  const chooser = first.getByRole("combobox", { name: "Saved workflows" });
  await chooser.focus();
  await first.keyboard.press("Space");
  await first.getByRole("listbox").waitFor();
  await first.keyboard.press("Escape");
  await first.getByRole("listbox").waitFor({ state: "hidden" });
  await first.waitForFunction(
    (trigger) => document.activeElement === trigger,
    await chooser.elementHandle(),
  );

  const editedName = "Synthetic editor change in this tab";
  await name.fill(editedName);
  await assertFocused(name);
  await button(first, "Edit workflow inputs").click();
  const editor = first.getByRole("dialog", { name: "Edit workflow inputs" });
  const example = editor.getByRole("textbox", { name: "Example inputs JSON" });
  const newExample = '{"case_id":"SYNTHETIC-NEW-CASE"}';
  await example.fill(newExample);
  await button(editor, "Keep editing later").click();
  assert.ok(
    await first.evaluate(() =>
      sessionStorage.getItem("workflow-studio.draft-edits.v1"),
    ),
  );
  await first.reload();
  const recovery = first.getByRole("region", { name: "Unsaved edits" });
  await recovery
    .getByText(`Restore the unsaved edits to ${editedName} from this tab?`)
    .waitFor();
  await button(recovery, "Restore edits").click();
  await editor.waitFor();
  assert.equal(await example.inputValue(), newExample);
  await button(editor, "Discard input edits").click();
  await first
    .locator(".product-context")
    .getByText(editedName, { exact: true })
    .waitFor();

  const second = await context.newPage();
  await second.goto(origin);
  await sameIdentity(second, "developer");
  let releaseSwitch;
  const holdSwitch = new Promise((resolve) => {
    releaseSwitch = resolve;
  });
  await second.route("**/api/session/identity", async (route) => {
    await holdSwitch;
    return route.continue();
  });
  try {
    await beginSwitch(second, "requester");
    await heading(first, "Checking your Studio identity").waitFor();
    assert.equal(await first.getByText(editedName, { exact: true }).count(), 0);
    assert.equal(
      await first.getByRole("navigation", { name: "Workspace views" }).count(),
      0,
    );
  } finally {
    releaseSwitch();
  }
  await sameIdentity(second, "requester");
  await sameIdentity(first, "requester");
  assert.equal(await recovery.count(), 0);
  assert.equal(await first.getByText(editedName, { exact: true }).count(), 0);
  assert.equal(
    await first.evaluate(() =>
      sessionStorage.getItem("workflow-studio.draft-edits.v1"),
    ),
    null,
  );
  assert.deepEqual(await first.evaluate(() => Object.keys(localStorage)), []);

  // Offer an active version and lose its submission response. The draft, preparation,
  // case registration and identity exchange use the real local server.
  await first.route(`**/api/workflows/${pricingId}/current-release`, (route) =>
    route.fulfill({
      json: {
        id: `rel_${"7".repeat(24)}`,
        workflow_id: pricingId,
        version: 1,
        status: "active",
      },
    }),
  );
  await first.route("**/api/submissions", (route) => route.abort("failed"));
  await first.goto(`${origin}/#/workflows/${pricingId}`);
  const pricing = first.getByRole("region", {
    name: "Pricing request",
    exact: true,
  });
  const price = pricing.getByRole("textbox", { name: "Requested price (USD)" });
  await price.fill("123.45");
  await first.keyboard.type("6");
  assert.equal(await price.inputValue(), "123.456");
  await assertFocused(price);
  await price.fill("123.45");
  await button(pricing, "Submit pricing request").click();
  await pricing
    .getByRole("alert")
    .filter({ hasText: "acknowledgement" })
    .waitFor();
  const workflowName = await first.locator(".product-context h1").innerText();
  const dialog = await beginSwitch(first, "developer");
  await dialog.getByText(workflowName, { exact: true }).waitFor();
  await dialog
    .getByRole("alert")
    .filter({ hasText: "has no answer yet" })
    .waitFor();
  await sameIdentity(first, "requester");
  assert.deepEqual(await first.evaluate(() => Object.keys(sessionStorage)), [
    "workflow-studio.unanswered-requests.v1",
  ]);

  await switchIdentity(second, "developer");
  await sameIdentity(first, "developer");
  await pricing.waitFor({ state: "detached" });
  assert.deepEqual(await first.evaluate(() => Object.keys(sessionStorage)), []);
  await context.close();
  console.log(
    "PASS dropdown and requester focus, scoped draft/input/case restore, cross-tab identity fencing, and named held work",
  );
} finally {
  await browser.close();
}
