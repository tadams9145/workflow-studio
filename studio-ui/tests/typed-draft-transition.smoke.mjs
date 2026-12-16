import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { chromium } from "playwright";

const origin = process.argv[2] ?? "http://127.0.0.1:8807";
const fixtureCodes = JSON.parse(readFileSync(0, "utf8"));
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
  args: [
    "--disable-background-networking",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  ],
});
const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const text = (scope, name) => scope.getByText(name, { exact: true });
const sales = {
  type: "Sales movers review",
  name: "Synthetic sales draft",
  id: "synthetic-sales-draft",
};
const supplier = {
  type: "Supplier onboarding review",
  name: "Synthetic supplier draft",
  id: "synthetic-supplier-draft",
};

try {
  const context = await browser.newContext({ serviceWorkers: "block" });
  await context.route("**/*", (route) =>
    new URL(route.request().url()).origin === origin
      ? route.continue()
      : route.abort(),
  );
  const page = await context.newPage();
  page.setDefaultTimeout(10_000);
  await page.goto(origin);
  await button(page, "Switch fixture identity").click();
  const identity = page.getByRole("dialog", {
    name: "Switch synthetic identity",
  });
  await identity.getByLabel("Fixture access code").fill(fixtureCodes.developer);
  await button(identity, "Use fixture identity").click();
  await identity.waitFor({ state: "hidden" });
  await text(page.locator(".identity-label"), "developer").waitFor();
  await button(page, "Builder").click();

  let documents = 0;
  page.on("request", (request) => {
    if (request.isNavigationRequest() && request.resourceType() === "document")
      documents++;
  });
  const builder = (type) =>
    page.getByRole("region", { name: `${type} blocks`, exact: true });
  const checked = (panel) =>
    text(panel, "The server found no problems with this draft.").waitFor();
  const readDraft = async (id) => {
    const response = await context.request.get(`${origin}/api/workflows/${id}`);
    assert.equal(response.status(), 200);
    return response.json();
  };
  async function create({ type, name, id }) {
    await button(page, "New workflow").click();
    const dialog = page.getByRole("dialog", { name: "New workflow" });
    await dialog.getByRole("radio", { name: type, exact: true }).check();
    await dialog.getByLabel("Workflow name").fill(name);
    await dialog.getByLabel("Workflow ID").fill(id);
    await button(dialog, "Create draft").press("Enter");
    await dialog.waitFor({ state: "hidden" });
    await page.waitForURL(`**/#/workflows/${id}`);
    await page
      .getByRole("heading", { name: `${type} blocks`, exact: true })
      .waitFor();
  }

  await create(sales);
  const oldPanel = builder(sales.type);
  await checked(oldPanel);
  // A Developer can have both the authoring and requester panels on the same screen.
  await page
    .getByRole("heading", { name: `${sales.type} request`, exact: true })
    .waitFor();
  await button(oldPanel, "Remove Rank the movers").click();
  await button(oldPanel, "Add Rank the movers").click();
  await checked(oldPanel);
  await button(oldPanel, "Save draft").press("Enter");
  await text(page, "Draft saved in Studio.").waitFor();
  const oldAnnouncement = "Restored Rank the movers.";
  await oldPanel
    .locator('[aria-live="polite"]')
    .getByText(oldAnnouncement, { exact: true })
    .waitFor();
  const original = await readDraft(sales.id);
  console.log(
    "PASS Developer opens both typed panels and saves the first draft",
  );

  await create(supplier);
  const newPanel = builder(supplier.type);
  assert.deepEqual(
    await page.locator("#type-builder-title").allTextContents(),
    [`${supplier.type} blocks`],
    "exactly one typed builder title remains after creating a second type",
  );
  assert.equal(await page.locator(".type-builder").count(), 1);
  assert.equal(await oldPanel.count(), 0);
  assert.equal(
    await page
      .getByRole("button", { name: "Remove Rank the movers", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await page
      .locator("[aria-live]")
      .getByText(oldAnnouncement, { exact: true })
      .count(),
    0,
  );
  assert.equal(
    await page
      .getByRole("heading", { name: `${sales.type} request`, exact: true })
      .count(),
    0,
  );
  await checked(newPanel);
  const name = newPanel.getByRole("textbox", {
    name: "Workflow name",
    exact: true,
  });
  assert.equal(
    await name.evaluate((node) => node === document.activeElement),
    true,
  );
  console.log(
    "PASS new creation removes the old controls and live text and focuses the new Workflow name",
  );

  const edited = "Synthetic supplier draft (edited)";
  await name.fill(edited);
  await checked(newPanel);
  await button(newPanel, "Save draft").press("Enter");
  await text(page, "Draft saved in Studio.").waitFor();
  const saved = await readDraft(supplier.id);
  assert.equal(saved.spec.name, edited);
  assert.equal(saved.revision, 2);
  assert.deepEqual(await readDraft(sales.id), original);

  await button(page, "API & SDK").click();
  await page
    .getByRole("combobox", { name: "Saved workflows", exact: true })
    .click();
  await page.getByRole("option", { name: sales.name, exact: true }).click();
  await button(page, "Builder").click();
  await checked(oldPanel);
  assert.equal(
    await oldPanel
      .getByRole("textbox", { name: "Workflow name", exact: true })
      .inputValue(),
    sales.name,
  );
  assert.deepEqual(
    await page.locator("#type-builder-title").allTextContents(),
    [`${sales.type} blocks`],
  );
  assert.equal(
    documents,
    0,
    "draft creation, save and re-opening all stay in the same document",
  );
  console.log(
    "PASS saving targets only the new draft and the original reopens from Saved workflows",
  );
} finally {
  await browser.close();
}
