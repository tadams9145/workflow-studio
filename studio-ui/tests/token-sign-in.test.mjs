import assert from "node:assert/strict";
import { createHash, webcrypto } from "node:crypto";
import { beforeEach, test } from "node:test";
import * as signIn from "../src/token-sign-in.ts";

// A synthetic identity provider, in-process. No sign-in service is ever reached.
const AUTHORITY = "https://login.example.test/00000000-0000-4000-8000-00000000a11d";
const settings = {
  mode: "entra-token",
  authority: AUTHORITY,
  clientId: "11111111-2222-4333-8444-555555555555",
  scope: "api://11111111-2222-4333-8444-555555555555/Studio.Use",
};
const ORIGIN = "https://studio.example.test";

function issuer() {
  const codes = new Map();
  const calls = [];
  let counter = 0;
  return {
    calls,
    codes,
    authorize(url) {
      const query = new URL(url).searchParams;
      const code = `synthetic-code-${++counter}`;
      codes.set(code, {
        challenge: query.get("code_challenge"),
        redirect: query.get("redirect_uri"),
      });
      return { code, state: query.get("state"), query };
    },
    async fetch(input, init = {}) {
      const url = String(input);
      calls.push({ url, init });
      if (url.startsWith(`${ORIGIN}/api/`)) {
        const auth = new Headers(init.headers).get("authorization");
        return new Response(JSON.stringify({ auth }), { status: auth ? 200 : 401 });
      }
      if (url !== `${AUTHORITY}/oauth2/v2.0/token`) return new Response("{}", { status: 404 });
      const form = new URLSearchParams(init.body);
      if (form.get("grant_type") === "authorization_code") {
        const held = codes.get(form.get("code"));
        codes.delete(form.get("code"));
        const challenge = createHash("sha256")
          .update(form.get("code_verifier") ?? "")
          .digest("base64url");
        if (!held || held.challenge !== challenge || held.redirect !== form.get("redirect_uri")) {
          return new Response(JSON.stringify({ error: "invalid_grant" }), { status: 400 });
        }
        return Response.json({
          access_token: `access-${counter}`,
          refresh_token: `refresh-${counter}`,
          expires_in: 3600,
        });
      }
      if (form.get("grant_type") === "refresh_token") {
        return Response.json({ access_token: `renewed-${form.get("refresh_token")}`, expires_in: 3600 });
      }
      return new Response("{}", { status: 400 });
    },
  };
}

function environment(idp, href = `${ORIGIN}/#/runs`) {
  const store = new Map();
  const env = {
    location: {
      href,
      origin: ORIGIN,
      assigned: [],
      assign(url) {
        this.assigned.push(url);
      },
    },
    history: { replaced: [], replaceState(_d, _u, url) { this.replaced.push(url); } },
    pending: {
      getItem: (k) => (store.has(k) ? store.get(k) : null),
      setItem: (k, v) => store.set(k, String(v)),
      removeItem: (k) => store.delete(k),
    },
    store,
    fetch: (input, init) => idp.fetch(input, init),
    crypto: webcrypto,
    clock: 1_000_000,
    now: () => env.clock,
  };
  return env;
}

beforeEach(() => signIn.resetForTests());

test("the page's settings come from its meta tag, and a damaged tag is none", () => {
  const doc = (content) => ({
    querySelector: () => (content === null ? null : { getAttribute: () => content }),
  });
  assert.deepEqual(signIn.readSettings(doc(JSON.stringify(settings))), settings);
  assert.equal(signIn.readSettings(doc(null)), null);
  assert.equal(signIn.readSettings(doc("{not json")), null);
  assert.equal(signIn.readSettings(doc(JSON.stringify({ ...settings, mode: "entra" }))), null);
  assert.equal(
    signIn.readSettings(doc(JSON.stringify({ ...settings, authority: "http://plain.example.test/x" }))),
    null,
  );
});

test("the code flow with proof key signs in, keeps tokens in memory and clears the address", async () => {
  const idp = issuer();
  const env = environment(idp);
  const target = await signIn.beginSignIn(settings, env);
  assert.equal(env.location.assigned[0], target);
  const query = new URL(target).searchParams;
  assert.equal(query.get("response_type"), "code");
  assert.equal(query.get("code_challenge_method"), "S256");
  assert.equal(query.get("redirect_uri"), `${ORIGIN}/`);
  assert.equal(query.get("scope"), `${settings.scope} offline_access`);
  assert.equal(query.get("client_id"), settings.clientId);
  assert.ok(!target.includes("verifier") && !query.has("nonce"));
  // The verifier never leaves the browser; only its S256 challenge does.
  const pending = JSON.parse(env.store.get("studio.sign-in.pending"));
  assert.ok(pending.verifier.length >= 43 && !target.includes(pending.verifier));

  const { code, state } = idp.authorize(target);
  env.location.href = `${ORIGIN}/?code=${code}&state=${state}`;
  assert.equal(await signIn.completeSignIn(settings, env), "signed-in");
  assert.deepEqual(env.history.replaced, [`${ORIGIN}/#/runs`]);
  assert.equal(env.store.size, 0, "nothing is left in browser storage");
  assert.equal(await signIn.accessToken(settings, env), "access-1");
  assert.ok(signIn.signedIn());
});

test("a return that does not match this browser's sign-in is refused", async () => {
  for (const tamper of ["state", "verifier", "error", "replay"]) {
    signIn.resetForTests();
    const idp = issuer();
    const env = environment(idp);
    const target = await signIn.beginSignIn(settings, env);
    const { code, state } = idp.authorize(target);
    if (tamper === "verifier") {
      const pending = JSON.parse(env.store.get("studio.sign-in.pending"));
      env.store.set("studio.sign-in.pending", JSON.stringify({ ...pending, verifier: "x".repeat(64) }));
    }
    env.location.href =
      tamper === "state"
        ? `${ORIGIN}/?code=${code}&state=forged`
        : tamper === "error"
          ? `${ORIGIN}/?error=access_denied&state=${state}`
          : `${ORIGIN}/?code=${code}&state=${state}`;
    if (tamper === "replay") {
      assert.equal(await signIn.completeSignIn(settings, env), "signed-in");
      signIn.resetForTests();
    }
    assert.equal(await signIn.completeSignIn(settings, env), "refused", tamper);
    assert.equal(await signIn.accessToken(settings, env), null, tamper);
    assert.equal(env.store.size, 0);
  }
});

test("an ordinary page load is not a sign-in return", async () => {
  const env = environment(issuer(), `${ORIGIN}/#/reviews`);
  assert.equal(await signIn.completeSignIn(settings, env), "none");
  assert.deepEqual(env.history.replaced, []);
});

test("the token goes on the Studio's own API calls only, and renews before it expires", async () => {
  const idp = issuer();
  const env = environment(idp);
  const target = await signIn.beginSignIn(settings, env);
  const { code, state } = idp.authorize(target);
  env.location.href = `${ORIGIN}/?code=${code}&state=${state}`;
  await signIn.completeSignIn(settings, env);
  const studioFetch = signIn.tokenFetch(settings, env);

  const own = await studioFetch("/api/session", { headers: { "x-studio-csrf": "unused" } });
  assert.deepEqual(await own.json(), { auth: "Bearer access-1" });
  const sent = idp.calls.at(-1);
  assert.equal(sent.init.credentials, "omit");
  assert.equal(new Headers(sent.init.headers).get("x-studio-csrf"), null);

  // Nothing but the Studio's own API is sent, with or without the token.
  const before = idp.calls.length;
  for (const elsewhere of ["https://elsewhere.example.test/api/session", `${ORIGIN}/assets/app.js`, `${AUTHORITY}/oauth2/v2.0/token`]) {
    await assert.rejects(studioFetch(elsewhere), TypeError);
  }
  assert.equal(idp.calls.length, before);

  env.clock += 3600 * 1000 - 60_000; // within two minutes of expiry
  const renewed = await studioFetch("/api/runs");
  assert.deepEqual(await renewed.json(), { auth: "Bearer renewed-refresh-1" });
  const refresh = new URLSearchParams(idp.calls.at(-2).init.body);
  assert.equal(refresh.get("grant_type"), "refresh_token");
});

test("a refused token or no token at all starts a new sign-in", async () => {
  const idp = issuer();
  const env = environment(idp);
  const studioFetch = signIn.tokenFetch(settings, env);
  const none = await studioFetch("/api/session");
  assert.equal(none.status, 401);
  assert.ok(env.location.assigned[0].startsWith(`${AUTHORITY}/oauth2/v2.0/authorize?`));
});

test("sign-out forgets the tokens and signs out at the identity provider", async () => {
  const idp = issuer();
  const env = environment(idp);
  const target = await signIn.beginSignIn(settings, env);
  const { code, state } = idp.authorize(target);
  env.location.href = `${ORIGIN}/?code=${code}&state=${state}`;
  await signIn.completeSignIn(settings, env);
  const away = signIn.signOut(settings, env);
  assert.equal(
    away,
    `${AUTHORITY}/oauth2/v2.0/logout?post_logout_redirect_uri=${encodeURIComponent(`${ORIGIN}/`)}`,
  );
  assert.ok(!signIn.signedIn());
  assert.equal(await signIn.accessToken(settings, env), null);
});

test("the module writes no token to long-lived storage", async () => {
  const source = await import("node:fs").then((fs) =>
    fs.readFileSync(new URL("../src/token-sign-in.ts", import.meta.url), "utf8"),
  );
  const code = source.replace(/\/\*[\s\S]*?\*\//g, "").replace(/\/\/.*$/gm, "");
  assert.doesNotMatch(code, /localStorage|indexedDB|document\.cookie/);
  assert.match(code, /credentials: "omit"/);
  assert.doesNotMatch(code, /iframe|prompt=none/);
});

test("a token answer that arrives after sign-out is never stored", async () => {
  const idp = issuer();
  const env = environment(idp);
  const target = await signIn.beginSignIn(settings, env);
  const { code, state } = idp.authorize(target);
  env.location.href = `${ORIGIN}/?code=${code}&state=${state}`;
  await signIn.completeSignIn(settings, env);
  // Hold the renewal's answer until after the person has signed out.
  let release;
  const held = new Promise((resolve) => (release = resolve));
  env.fetch = async (input, init) => {
    await held;
    return idp.fetch(input, init);
  };
  env.clock += 3600 * 1000;
  const renewal = signIn.accessToken(settings, env);
  signIn.signOut(settings, env);
  release();
  assert.equal(await renewal, null);
  assert.ok(!signIn.signedIn());
  assert.equal(await signIn.accessToken(settings, env), null);
});

test("a refused token drops the tokens and nothing is read without one", async () => {
  const idp = issuer();
  const env = environment(idp);
  const target = await signIn.beginSignIn(settings, env);
  const { code, state } = idp.authorize(target);
  env.location.href = `${ORIGIN}/?code=${code}&state=${state}`;
  await signIn.completeSignIn(settings, env);
  const refused = signIn.tokenFetch(settings, { ...env, fetch: async () => new Response("{}", { status: 401 }) });
  assert.equal((await refused("/api/runs")).status, 401);
  assert.ok(!signIn.signedIn());
  const sent = idp.calls.length;
  const again = await signIn.tokenFetch(settings, env)("/api/runs");
  assert.equal(again.status, 401);
  assert.equal(idp.calls.length, sent, "no request leaves without a token");
});
