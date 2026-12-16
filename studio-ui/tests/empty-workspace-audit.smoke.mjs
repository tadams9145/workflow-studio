import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { chromium } from "playwright";

const { site, backend, authority, tokens } = JSON.parse(
  readFileSync(0, "utf8"),
);
const authorityOrigin = new URL(authority).origin;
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
const heading = (scope, name) =>
  scope.getByRole("heading", { name, exact: true });
const nav = (page) => page.getByRole("navigation", { name: "Workspace views" });
const workspace = (page) => page.getByRole("main");
const closing = new WeakSet();

async function close(page) {
  const context = page.context();
  closing.add(context);
  await context.close();
}

async function signIn(role) {
  const context = await browser.newContext({ serviceWorkers: "block" });
  let challenge;
  await context.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === authorityOrigin) {
      // The browser uses Studio's code flow. The local fixture answers for the identity provider.
      const headers = { "Access-Control-Allow-Origin": site };
      if (url.pathname.endsWith("/authorize")) {
        challenge = url.searchParams.get("code_challenge");
        const back = new URL(url.searchParams.get("redirect_uri"));
        assert.equal(back.origin, site);
        back.searchParams.set("code", "synthetic-code");
        back.searchParams.set("state", url.searchParams.get("state"));
        return route.fulfill({
          contentType: "text/html",
          body: `<!doctype html><script>location.replace(${JSON.stringify(back.href)})</script>`,
        });
      }
      if (url.pathname.endsWith("/token")) {
        if (request.method() === "OPTIONS")
          return route.fulfill({
            status: 204,
            headers: {
              ...headers,
              "Access-Control-Allow-Methods": "POST",
              "Access-Control-Allow-Headers": "content-type",
            },
          });
        const form = new URLSearchParams(request.postData() ?? "");
        const hash = createHash("sha256")
          .update(form.get("code_verifier"))
          .digest("base64url");
        assert.equal(hash, challenge);
        return route.fulfill({
          headers,
          json: { access_token: tokens[role], expires_in: 3600 },
        });
      }
      return route.abort();
    }
    if (url.origin !== site) return route.abort();
    try {
      await route.fulfill({
        response: await route.fetch({
          url: `${backend}${url.pathname}${url.search}`,
          maxRedirects: 0,
        }),
      });
    } catch (error) {
      if (!closing.has(context)) throw error;
    }
  });
  const page = await context.newPage();
  page.setDefaultTimeout(10_000);
  await page.goto(site);
  await page.getByText("Entra · synthetic", { exact: true }).waitFor();
  return page;
}

async function seeAudit(page) {
  await page.waitForURL("**/#/audit");
  await heading(page, "Audit record").waitFor();
  // Deployment records already exist before anyone saves a workflow.
  await page
    .locator(".audit-entries")
    .getByText("register operation", { exact: true })
    .first()
    .waitFor();
}

async function checkDenial(page) {
  assert.equal(await button(page, "Audit record").count(), 0);
  const auditRequests = [];
  page.on("request", (request) => {
    if (new URL(request.url()).pathname === "/api/audit")
      auditRequests.push(request);
  });
  await page.goto(`${site}/#/audit`);
  await page
    .getByText("Your role cannot read the audit record.", { exact: true })
    .waitFor();
  assert.equal(await page.locator(".audit-entries").count(), 0);
  assert.deepEqual(auditRequests, []);
}

try {
  const auditor = await signIn("auditor");
  await heading(auditor, "No workflows yet").waitFor();
  await button(workspace(auditor), "Audit record").click();
  await seeAudit(auditor);
  await button(nav(auditor), "Builder").click();
  await heading(auditor, "No workflows yet").waitFor();
  await close(auditor);
  console.log(
    "PASS Auditor opens deployment records from the empty workspace and returns to Builder",
  );

  const requester = await signIn("requester");
  await heading(requester, "No workflows yet").waitFor();
  await checkDenial(requester);
  await close(requester);
  console.log(
    "PASS empty workspace gives Requester no Audit entry and denies the direct route",
  );

  const releaseOwner = await signIn("release-owner");
  await heading(releaseOwner, "No workflows yet").waitFor();
  await button(workspace(releaseOwner), "Manage access").click();
  await releaseOwner.waitForURL("**/#/access");
  await heading(releaseOwner, "Access").waitFor();
  await close(releaseOwner);
  console.log(
    "PASS Release owner can still open Access from the empty workspace",
  );

  const analyst = await signIn("analyst");
  await button(analyst, "New workflow").click();
  const dialog = analyst.getByRole("dialog", { name: "New workflow" });
  await dialog
    .getByRole("radio", { name: "Supplier onboarding review", exact: true })
    .check();
  await dialog.getByLabel("Workflow name").fill("Synthetic audit navigation");
  await dialog.getByLabel("Workflow ID").fill("synthetic-audit-navigation");
  await button(dialog, "Create draft").click();
  await dialog.waitFor({ state: "hidden" });
  await analyst.waitForURL("**/#/workflows/synthetic-audit-navigation");
  await close(analyst);

  const populatedAuditor = await signIn("auditor");
  await button(nav(populatedAuditor), "Audit record").click();
  await seeAudit(populatedAuditor);
  await button(nav(populatedAuditor), "Builder").click();
  await populatedAuditor.waitForURL(
    "**/#/workflows/synthetic-audit-navigation",
  );
  await close(populatedAuditor);
  const populatedRequester = await signIn("requester");
  await nav(populatedRequester).waitFor();
  await checkDenial(populatedRequester);
  console.log("PASS populated navigation still opens Audit only for Auditor");
} finally {
  for (const context of browser.contexts()) closing.add(context);
  await browser.close();
}
