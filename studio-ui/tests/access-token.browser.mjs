// Token sign-in and the Access view in the browser (lane 7C, 06-SPECS 3.2, 3.3, 3.6).
// The identity provider is synthetic and answered in-process; every request outside the
// Studio's origin and that provider is aborted, and no name resolves.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { chromium } from "playwright";

const origin = "http://127.0.0.1:45921";
const authority = "https://login.example.test/00000000-0000-4000-8000-00000000a11d";
const settings = {
  mode: "entra-token",
  authority,
  clientId: "11111111-2222-4333-8444-555555555555",
  scope: "api://11111111-2222-4333-8444-555555555555/Studio.Use",
};
const OWNER = "7a2b3c4d-5e6f-4a1b-8c2d-3e4f5a6b7c8d";
const REQUESTER = "3f9e8d7c-6b5a-4c3d-9e2f-1a0b9c8d7e6f";
const index = readFileSync(new URL("../dist/index.html", import.meta.url), "utf8").replace(
  "</head>",
  `<meta name="studio-sign-in" content="${JSON.stringify(settings).replace(/"/g, "&quot;")}"></head>`,
);
const cors = { "Access-Control-Allow-Origin": origin };

async function scenario(browser, { roles, permissions }) {
  const page = await browser.newPage();
  const errors = [];
  page.on("pageerror", (error) => errors.push(String(error)));
  const sent = { authorize: [], token: [], api: [], logout: 0 };
  const grants = [];
  const challenges = new Map();
  await page.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    if (url.origin === new URL(authority).origin) {
      if (url.pathname.endsWith("/oauth2/v2.0/authorize")) {
        sent.authorize.push(url.searchParams);
        const code = `synthetic-code-${sent.authorize.length}`;
        challenges.set(code, url.searchParams.get("code_challenge"));
        const back = new URL(origin);
        back.searchParams.set("code", code);
        back.searchParams.set("state", url.searchParams.get("state") ?? "");
        // Playwright routes the first URL in a redirect chain. The synthetic provider
        // starts a separate navigation so the callback is also served by this fixture.
        return route.fulfill({
          contentType: "text/html",
          body: `<!doctype html><script>location.replace(${JSON.stringify(back.href)})</script>`,
        });
      }
      if (url.pathname.endsWith("/oauth2/v2.0/token")) {
        if (request.method() === "OPTIONS") {
          return route.fulfill({
            status: 204,
            headers: { ...cors, "Access-Control-Allow-Headers": "content-type", "Access-Control-Allow-Methods": "POST" },
          });
        }
        const form = new URLSearchParams(request.postData() ?? "");
        sent.token.push(form);
        const verified =
          createHash("sha256").update(form.get("code_verifier") ?? "").digest("base64url") ===
          challenges.get(form.get("code"));
        if (!verified) return route.fulfill({ status: 400, headers: cors, json: { error: "invalid_grant" } });
        return route.fulfill({
          headers: cors,
          json: { access_token: "synthetic-access", refresh_token: "synthetic-refresh", expires_in: 3600 },
        });
      }
      if (url.pathname.endsWith("/oauth2/v2.0/logout")) {
        sent.logout += 1;
        return route.fulfill({ contentType: "text/html", body: "<!doctype html><title>Signed out</title>" });
      }
      return route.abort();
    }
    if (url.origin !== origin) return route.abort();
    if (url.pathname.startsWith("/api/")) {
      const auth = request.headers()["authorization"];
      sent.api.push({ method: request.method(), path: url.pathname, auth, csrf: request.headers()["x-studio-csrf"] });
      if (auth !== "Bearer synthetic-access") {
        return route.fulfill({ status: 401, json: { code: "token_invalid", message: "Sign in again." } });
      }
      if (url.pathname === "/api/session") {
        return route.fulfill({
          json: {
            csrf: "", team: "lab", name: "Synthetic workspace", mode: "offline",
            sign_in_mode: "entra-token", subject: OWNER, roles, permissions, fixture_sign_in: false,
          },
        });
      }
      if (url.pathname === "/api/workflow-types") {
        return route.fulfill({
          json: [{ id: "pricing-review", label: "Pricing change review", version: 1, workflow_id: null, pin: "x" }],
        });
      }
      if (url.pathname === "/api/access/scope-types") {
        return route.fulfill({
          json: [{ id: "pricing-review", label: "Pricing change review", scope: "division", values: ["DEMO"] }],
        });
      }
      if (url.pathname === "/api/access/scope-grants") return route.fulfill({ json: grants });
      if (url.pathname.startsWith("/api/access/scope-grants/") && request.method() === "PUT") {
        const [, , , , type, subject] = url.pathname.split("/");
        const record = {
          subject, type_id: type, scope: "division", values: JSON.parse(request.postData()).values,
          changed_by: OWNER, changed_at: "2026-12-11T00:00:00Z",
        };
        grants.push(record);
        return route.fulfill({ json: record });
      }
      return route.fulfill({ json: [] });
    }
    if (url.pathname === "/" || url.pathname === "/index.html") {
      return route.fulfill({ contentType: "text/html", body: index });
    }
    return route.fulfill({ path: fileURLToPath(new URL(`../dist${url.pathname}`, import.meta.url)) });
  });

  await page.goto(`${origin}/#/access`);
  await page.getByText("Entra · synthetic", { exact: true }).waitFor({ timeout: 10000 });

  // The code flow with proof key: one authorize, one token request with the verifier.
  assert.equal(sent.authorize.length, 1);
  const query = sent.authorize[0];
  assert.equal(query.get("response_type"), "code");
  assert.equal(query.get("code_challenge_method"), "S256");
  assert.equal(query.get("redirect_uri"), `${origin}/`);
  assert.equal(sent.token.length, 1);
  assert.equal(sent.token[0].get("grant_type"), "authorization_code");
  // The code is gone from the address, and the page is back where it started.
  assert.equal(new URL(page.url()).search, "");
  assert.equal(new URL(page.url()).hash, "#/access");
  // Every API call carried the token, and no session cookie or CSRF token was used.
  assert.ok(sent.api.length > 0);
  assert.ok(sent.api.every((call) => call.auth === "Bearer synthetic-access"), JSON.stringify(sent.api));
  assert.ok(sent.api.every((call) => !call.csrf));
  assert.deepEqual(await page.context().cookies(), []);
  const stored = await page.evaluate(() => [JSON.stringify(localStorage), JSON.stringify(sessionStorage)]);
  assert.ok(!stored.join("").includes("synthetic-access") && !stored.join("").includes("synthetic-refresh"));

  if (permissions.includes("manage_releases")) {
    await page.getByRole("heading", { name: "Access" }).waitFor();
    await page.getByText("No scope has been granted here yet.").waitFor();
    // A mistyped object ID is named before anything is sent.
    await page.getByLabel("Object ID").first().fill("Not an ID");
    await page.getByRole("button", { name: "Grant scope" }).click();
    await page.getByText("Enter the object ID of the person or application.").waitFor();
    assert.ok(!sent.api.some((call) => call.method === "PUT"));
    await page.getByLabel("Object ID").first().fill(REQUESTER);
    await page.getByRole("button", { name: "Grant scope" }).click();
    await page.getByText("Scope granted.").waitFor();
    await page.getByRole("cell", { name: REQUESTER, exact: true }).waitFor();
    await page.getByRole("button", { name: `Remove pricing-review scope from ${REQUESTER}` }).waitFor();
    const put = sent.api.find((call) => call.method === "PUT");
    assert.equal(put.path, `/api/access/scope-grants/pricing-review/${REQUESTER}`);
  } else {
    await page.getByText("Only a release owner manages scopes, calling applications and blocks.").waitFor();
    assert.ok(!sent.api.some((call) => call.path.startsWith("/api/access/")));
  }

  // Sign-out forgets the tokens and signs out at the identity provider.
  await page.getByRole("button", { name: "Sign out" }).click();
  await page.waitForURL(`${authority}/oauth2/v2.0/logout**`);
  assert.equal(sent.logout, 1);
  assert.deepEqual(errors, []);
  await page.close();
}

const browser = await chromium.launch({
  headless: true,
  executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
  args: ["--host-resolver-rules=MAP * ~NOTFOUND", "--disable-quic"],
});
try {
  await scenario(browser, {
    roles: ["Release owner"],
    permissions: ["activate", "approve_tool", "manage_releases", "read", "read_audit"],
  });
  await scenario(browser, { roles: ["Auditor"], permissions: ["read", "read_audit", "read_evidence"] });
  console.log("PASS token sign-in, Access for a release owner, none for an auditor, sign-out");
} finally {
  await browser.close();
}
