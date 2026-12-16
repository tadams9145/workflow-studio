import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import { chromium } from "playwright";

const fixtureCodes = JSON.parse(readFileSync(0, "utf8"));
const origin = process.argv[2] ?? "http://127.0.0.1:8807";
const observe = process.argv.includes("--observe-baseline");
const axePath = createRequire(import.meta.url).resolve("axe-core");
const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
  args: [
    "--disable-background-networking",
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
  ],
});
const viewNames = [
  "Builder",
  "Run history",
  "Review inbox",
  "API & SDK",
  "Releases",
  "Audit record",
  "Access",
];
const nav = (page) => page.getByRole("navigation", { name: "Workspace views" });
const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const focused = (locator) =>
  locator.evaluate((node) => node === document.activeElement);
const auditHeading = (page) =>
  page.getByRole("heading", { name: "Audit record", exact: true, level: 1 });
const violations = new Map();

async function watchAuditFocus(page) {
  const counter = await page.evaluateHandle(() => {
    let count = 0;
    const onFocus = (event) => {
      if (event.target.id === "audit-heading") count++;
    };
    document.addEventListener("focusin", onFocus);
    return () => {
      document.removeEventListener("focusin", onFocus);
      return count;
    };
  });
  return async () => {
    const count = await counter.evaluate((finish) => finish());
    await counter.dispose();
    return count;
  };
}

async function tabTo(page, locator) {
  await locator.waitFor();
  for (let stops = 0; stops < 100; stops++) {
    if (await focused(locator)) return;
    await page.keyboard.press("Shift+Tab");
  }
  assert.fail("Keyboard could not reach the requested control");
}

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
  const signInButton = button(page, "Switch fixture identity");
  await tabTo(page, signInButton);
  await page.keyboard.press("Enter");
  const dialog = page.getByRole("dialog", {
    name: "Switch synthetic identity",
  });
  await dialog.getByLabel("Fixture access code").fill(fixtureCodes[role]);
  await tabTo(page, button(dialog, "Use fixture identity"));
  await page.keyboard.press("Enter");
  await dialog.waitFor({ state: "hidden" });
  await page
    .locator(".identity-label")
    .getByText(role, { exact: true })
    .waitFor();
  await nav(page).waitFor();
  return page;
}

async function assertViews(page, expected) {
  const offered = await nav(page)
    .getByRole("button")
    .evaluateAll((buttons) =>
      buttons
        .filter((node) => !node.hasAttribute("data-panel-toggle"))
        .map((node) => node.getAttribute("aria-label")),
    );
  assert.deepEqual(offered, expected);
}

async function enter(page, name) {
  const control = button(nav(page), name);
  await tabTo(page, control);
  const auditFocus =
    name === "Audit record" && !observe ? await watchAuditFocus(page) : null;
  await page.keyboard.press("Enter");
  await control.waitFor();
  assert.equal(await control.getAttribute("aria-current"), "page");
  const main = page.getByRole("main");
  if (observe) return;
  const expected = name === "Builder" ? "Service response brief" : name;
  const heading = page.getByRole("heading", {
    name: expected,
    exact: true,
    level: 1,
  });
  await heading.waitFor();
  assert.equal(await page.getByRole("heading", { level: 1 }).count(), 1);
  assert.equal(await page.getByRole("main", { name, exact: true }).count(), 1);
  assert.equal(await focused(heading), true, `${name} receives route focus`);
  if (auditFocus) assert.equal(await auditFocus(), 1);
  if (name === "Releases") {
    // A fresh Studio may have no version rows. The owner's certification
    // controls appear once the settings read finishes.
    await main
      .getByRole("heading", { name: "Certification", exact: true })
      .waitFor();
    assert.equal(await focused(heading), true);
  }
  await page.keyboard.press("Tab");
  assert.equal(
    await main.evaluate((node) => node.contains(document.activeElement)),
    true,
  );
}

async function checkAuditArrival(context) {
  const page = await context.newPage();
  try {
    for (const arrival of ["direct load", "reload"]) {
      if (arrival === "direct load") await page.goto(`${origin}/#/audit`);
      else await page.reload();
      await auditHeading(page).waitFor();
      await page.locator(".audit-entries li").first().waitFor();
      await page.keyboard.press("Tab");
      assert.equal(
        await focused(page.getByRole("link", { name: "Skip to main content" })),
        true,
        `first Tab after Audit ${arrival} reaches the skip link`,
      );
      await page.keyboard.press("Enter");
      assert.equal(await focused(page.getByRole("main")), true);
      assert.equal(new URL(page.url()).hash, "#/audit");
    }
    await page.goto(`${origin}/#/access`);
    await page.getByRole("heading", { name: "Access", exact: true }).waitFor();
    const auditFocus = await watchAuditFocus(page);
    await page.goBack();
    await auditHeading(page).waitFor();
    await page.locator(".audit-entries li").first().waitFor();
    assert.equal(
      await auditFocus(),
      0,
      "Back does not focus the Audit heading",
    );
    console.log(
      "PASS Audit direct load and reload start at the skip link and hash Back leaves focus alone",
    );
  } finally {
    await page.close();
  }
}

async function checkEmptyAuditEntry(context) {
  const page = await context.newPage();
  try {
    // Keep the signed-in session and audit data real. Supply an empty workspace list.
    await page.route(
      (url) => url.pathname === "/api/workflows",
      (route) => route.fulfill({ json: [] }),
    );
    await page.goto(origin);
    await page.getByRole("heading", { name: "No workflows yet" }).waitFor();
    await tabTo(page, button(page.getByRole("main"), "Audit record"));
    const auditFocus = await watchAuditFocus(page);
    await page.keyboard.press("Enter");
    await auditHeading(page).waitFor();
    assert.equal(await focused(auditHeading(page)), true);
    assert.equal(await auditFocus(), 1);
    console.log(
      "PASS the empty-workspace button moves focus to the Audit heading once",
    );
  } finally {
    await page.close();
  }
}

async function scan(page, label) {
  const found = await page.evaluate(async () => {
    const result = await window.axe.run({
      runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"],
    });
    return result.violations.map(({ id, nodes }) => ({
      id,
      targets: nodes.map(({ target }) => target),
    }));
  });
  violations.set(label, found);
  console.log(`AXE ${label}: ${JSON.stringify(found)}`);
}

try {
  const owner = await signIn("release-owner");
  await assertViews(owner, viewNames);
  if (!observe) {
    const current = new URL(owner.url()).hash;
    await owner.keyboard.press("Tab");
    assert.equal(
      await focused(owner.getByRole("link", { name: "Skip to main content" })),
      true,
    );
    await owner.keyboard.press("Enter");
    assert.equal(await focused(owner.getByRole("main")), true);
    assert.equal(new URL(owner.url()).hash, current);
    await owner.keyboard.press("Tab");
    assert.equal(
      await owner
        .getByRole("main")
        .evaluate((node) => node.contains(document.activeElement)),
      true,
    );
    console.log(
      "PASS first Tab reaches the skip link and enters the main landmark without changing route",
    );
    await checkAuditArrival(owner.context());
    await checkEmptyAuditEntry(owner.context());
  }
  await owner.route("**/__workspace-axe.js", (route) =>
    route.fulfill({ path: axePath }),
  );
  await owner.addScriptTag({ url: `${origin}/__workspace-axe.js` });
  for (const name of viewNames) {
    await enter(owner, name);
    await scan(owner, name);
  }
  console.log("PASS Release owner reaches all seven route names by keyboard");

  if (!observe) {
    let passRead;
    const waitForInput = new Promise((resolve) => {
      passRead = resolve;
    });
    const auditList = (url) => url.pathname === "/api/audit";
    await owner.route(
      auditList,
      async (route) => {
        await waitForInput;
        await route.continue();
      },
      { times: 1 },
    );
    try {
      await enter(owner, "Audit record");
      const actor = owner.getByRole("textbox", { name: "Actor", exact: true });
      await tabTo(owner, actor);
      await owner.keyboard.type("synthetic");
      const loaded = owner.waitForResponse((response) =>
        auditList(new URL(response.url())),
      );
      passRead();
      await (await loaded).finished();
      await owner.locator(".audit-entries li").first().waitFor();
      assert.equal(await focused(actor), true);
      assert.equal(await actor.inputValue(), "synthetic");
      console.log(
        "PASS an audit list read leaves focus and text in the filter field",
      );
      await enter(owner, "Audit record");
      console.log(
        "PASS activating the current Audit view focuses its heading once",
      );
    } finally {
      passRead();
    }
  }

  const analyst = await signIn("analyst");
  await assertViews(analyst, viewNames.slice(0, 5));
  const requester = await signIn("requester");
  await assertViews(requester, viewNames.slice(0, 4));
  for (const [page, routes] of [
    [analyst, ["audit", "access"]],
    [requester, ["audit", "access", "releases"]],
  ]) {
    const protectedReads = [];
    page.on("request", (request) => {
      if (
        /^\/api\/(?:audit|access)(?:\/|$)/.test(new URL(request.url()).pathname)
      )
        protectedReads.push(request);
    });
    for (const path of routes) {
      await page.goto(`${origin}/#/${path}`);
      if (path === "audit")
        await page
          .getByText("Your role cannot read the audit record.", { exact: true })
          .waitFor();
      else if (path === "access")
        await page
          .getByText(
            "Only a release owner manages scopes, calling applications and blocks.",
            { exact: true },
          )
          .waitFor();
      else
        await page
          .getByRole("heading", { name: "Releases", exact: true, level: 1 })
          .waitFor();
      assert.equal(await nav(page).locator('[aria-current="page"]').count(), 0);
      assert.equal(
        await page.locator(".audit-entries, .access-table").count(),
        0,
      );
      assert.equal(await button(page, "Activate").count(), 0);
    }
    assert.deepEqual(protectedReads, []);
  }
  console.log(
    "PASS Analyst and Requester navigation filters routes and direct Audit/Access routes show denials",
  );

  if (!observe)
    assert.deepEqual(
      [...violations].filter(([, found]) => found.length > 0),
      [],
    );
} finally {
  await browser.close();
}
