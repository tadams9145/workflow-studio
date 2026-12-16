import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { chromium } from "playwright";

const fixtureCodes = JSON.parse(readFileSync(0, "utf8"));
const origin = process.argv[2] ?? "http://127.0.0.1:8807";
const title = "Synthetic supplier handoff";
const button = (page, name) => page.getByRole("button", { name, exact: true });
const picker = (page) =>
  page.getByRole("combobox", {
    name: "Saved workflows",
    exact: true,
    includeHidden: true,
  });
const exactText = (page, name) => page.getByText(name, { exact: true });
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
  args: [
    "--disable-background-networking",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  ],
});

async function signIn(role) {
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
  const dialog = page.getByRole("dialog", {
    name: "Switch synthetic identity",
  });
  await dialog.getByLabel("Fixture access code").fill(fixtureCodes[role]);
  await button(dialog, "Use fixture identity").click();
  await dialog.waitFor({ state: "hidden" });
  await exactText(page.locator(".identity-label"), role).waitFor();
  await button(page, "Builder").click();
  return page;
}

async function followHandoff(page) {
  const control = picker(page);
  const editor = page.locator("#workflow-name");
  const current = await editor.inputValue();
  await control.click();
  const shared = page.getByRole("option", { name: title, exact: true });
  await shared.waitFor();
  assert.equal(
    await editor.inputValue(),
    current,
    "refresh preserves the open workflow",
  );
  assert.equal(
    await control.innerText(),
    current,
    "refresh preserves the selected option",
  );
  await shared.click();
  await button(page, "Builder").click();
}

try {
  const owner = await signIn("release-owner");
  const requester = await signIn("requester");
  assert.notEqual(owner.context(), requester.context());
  const documentReads = new Map([
    [owner, 0],
    [requester, 0],
  ]);
  for (const page of documentReads.keys()) {
    page.on("request", (request) => {
      if (
        request.isNavigationRequest() &&
        request.resourceType() === "document"
      )
        documentReads.set(page, documentReads.get(page) + 1);
    });
  }
  // The requester already has API & SDK open before the analyst creates the draft.
  await button(requester, "API & SDK").click();
  await picker(requester).click();
  await requester.getByRole("listbox").waitFor();
  assert.equal(
    await requester.getByRole("option", { name: title, exact: true }).count(),
    0,
  );
  await requester.keyboard.press("Escape");

  const analyst = await signIn("analyst");
  assert.notEqual(analyst.context(), owner.context());
  assert.notEqual(analyst.context(), requester.context());
  await button(analyst, "New workflow").click();
  const create = analyst.getByRole("dialog", { name: "New workflow" });
  await create
    .getByRole("radio", { name: "Supplier onboarding review", exact: true })
    .check();
  await create.getByLabel("Workflow name").fill("Synthetic supplier draft");
  await create.getByLabel("Workflow ID").fill("synthetic-supplier-handoff");
  await button(create, "Create draft").click();
  await create.waitFor({ state: "hidden" });
  await button(analyst, "API & SDK").click();
  let releaseRead;
  const holdRead = new Promise((resolve) => {
    releaseRead = resolve;
  });
  await analyst.route(
    "**/api/workflows",
    async (route) => {
      await holdRead;
      await route.continue();
    },
    { times: 1 },
  );
  const refreshed = analyst.waitForResponse(
    (response) => new URL(response.url()).pathname === "/api/workflows",
  );
  await picker(analyst).click();
  await analyst.getByRole("listbox").waitFor();
  await analyst.keyboard.press("Escape");
  await analyst.locator("#workflow-name").fill(title);
  releaseRead();
  await (await refreshed).finished();
  assert.equal(await analyst.locator("#workflow-name").inputValue(), title);
  assert.equal(
    await picker(analyst).isDisabled(),
    true,
    "the pending edit still prevents switching",
  );
  await button(analyst, "Builder").click();
  await button(analyst, "Save draft").click();
  await exactText(analyst, "Draft saved in Studio.").waitFor();
  await button(analyst, "Run cases").click();
  await exactText(
    analyst,
    "Read and confirm the summary for these results.",
  ).waitFor();
  await button(
    analyst,
    "I have read the summary and it does what I meant",
  ).click();
  await exactText(analyst, "Ready to submit for activation.").waitFor();
  await button(analyst, "Submit for activation").click();
  await exactText(analyst, "Submitted, waiting for activation").waitFor();
  console.log(
    "PASS Analyst creates, rehearses, confirms and submits a supplier workflow",
  );

  await button(owner, "API & SDK").click();
  await followHandoff(owner);
  const release = owner.getByRole("region", { name: "Release for activation" });
  await exactText(release, "Submitted, waiting for activation").waitFor();
  await exactText(release, "Case results").waitFor();
  await button(release, "Activate").click();
  await exactText(release, "Active").waitFor();
  console.log(
    "PASS already signed-in Release owner selects the workflow and activates it",
  );

  await followHandoff(requester);
  const form = requester.getByRole("region", {
    name: "Supplier onboarding review request",
    exact: true,
  });
  await form.waitFor();
  await form.getByRole("button", { name: /^Submit .*request$/ }).waitFor();
  assert.deepEqual(
    [...documentReads.values()],
    [0, 0],
    "handoffs use the same documents",
  );
  console.log(
    "PASS already signed-in Requester reopens the picker and finds the active request form",
  );
} finally {
  await browser.close();
}
