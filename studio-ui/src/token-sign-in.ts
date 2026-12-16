/**
 * Sign-in in `entra-token` mode (`06-SPECS.md` section 3.2).
 *
 * The standard authorization code flow with proof key (PKCE, S256). The Studio's page carries
 * its sign-in settings in a meta tag; nothing secret is in them. Tokens live in this module's
 * memory only: never in localStorage, sessionStorage, IndexedDB or a cookie. The proof key and
 * state wait in sessionStorage across the one redirect, and are removed as soon as it returns.
 * The access token is renewed with the refresh token the flow gives a single-page application,
 * not with hidden frames. Sign-out clears the tokens and signs out at the identity provider.
 *
 * Every browser dependency is passed in, so the tests run the whole flow against a synthetic
 * issuer in-process.
 */

export type SignInSettings = {
  mode: "entra-token";
  authority: string; // e.g. https://login.microsoftonline.com/<tenant>
  clientId: string;
  scope: string; // the API's delegated scope, in full
};

export type Environment = {
  location: { href: string; origin: string; assign(url: string): void };
  history: { replaceState(data: unknown, unused: string, url: string): void };
  pending: Pick<Storage, "getItem" | "setItem" | "removeItem">; // sessionStorage
  fetch: typeof fetch;
  crypto: Pick<Crypto, "getRandomValues"> & { subtle: Pick<SubtleCrypto, "digest"> };
  now: () => number;
};

type Tokens = { access: string; refresh: string | null; expiresAt: number };

const PENDING = "studio.sign-in.pending";
const RENEW_BEFORE_MS = 120_000;

let tokens: Tokens | null = null;
let renewing: Promise<string | null> | null = null;
// Advanced whenever the tokens are dropped (sign-out, a refused token). A token answer that
// arrives after that belongs to the earlier session and is thrown away, never stored.
let epoch = 0;

function forget(): void {
  tokens = null;
  renewing = null;
  epoch += 1;
}

export function readSettings(doc: Pick<Document, "querySelector">): SignInSettings | null {
  const content = doc.querySelector('meta[name="studio-sign-in"]')?.getAttribute("content");
  if (!content) return null;
  try {
    const value = JSON.parse(content) as Partial<SignInSettings>;
    if (
      value.mode === "entra-token" &&
      typeof value.authority === "string" &&
      /^https:\/\/[^/?#]+\/[^?#]+$/.test(value.authority) &&
      typeof value.clientId === "string" &&
      typeof value.scope === "string"
    ) {
      return value as SignInSettings;
    }
  } catch {
    // A damaged tag is no sign-in setting.
  }
  return null;
}

function base64url(bytes: Uint8Array): string {
  let text = "";
  for (const byte of bytes) text += String.fromCharCode(byte);
  return btoa(text).replace(/\+/g, "-").replace(/\//g, "_").replace(/=+$/, "");
}

function random(env: Environment, size: number): string {
  return base64url(env.crypto.getRandomValues(new Uint8Array(size)));
}

export async function challengeFor(env: Environment, verifier: string): Promise<string> {
  const digest = await env.crypto.subtle.digest("SHA-256", new TextEncoder().encode(verifier));
  return base64url(new Uint8Array(digest));
}

function redirectUri(env: Environment): string {
  return `${env.location.origin}/`;
}

function scopes(settings: SignInSettings): string {
  return `${settings.scope} offline_access`;
}

/** Leave for the identity provider. Returns the address it went to. */
export async function beginSignIn(settings: SignInSettings, env: Environment): Promise<string> {
  const verifier = random(env, 48);
  const state = random(env, 24);
  env.pending.setItem(PENDING, JSON.stringify({ verifier, state, back: env.location.href }));
  const query = new URLSearchParams({
    client_id: settings.clientId,
    response_type: "code",
    redirect_uri: redirectUri(env),
    response_mode: "query",
    scope: scopes(settings),
    state,
    code_challenge: await challengeFor(env, verifier),
    code_challenge_method: "S256",
  });
  const target = `${settings.authority}/oauth2/v2.0/authorize?${query}`;
  env.location.assign(target);
  return target;
}

async function tokenRequest(
  settings: SignInSettings,
  env: Environment,
  form: Record<string, string>,
): Promise<boolean> {
  const started = epoch;
  const response = await env.fetch(`${settings.authority}/oauth2/v2.0/token`, {
    method: "POST",
    headers: { "Content-Type": "application/x-www-form-urlencoded" },
    body: new URLSearchParams({ client_id: settings.clientId, ...form }).toString(),
    credentials: "omit",
  });
  if (!response.ok) return false;
  const data = (await response.json().catch(() => null)) as {
    access_token?: unknown;
    refresh_token?: unknown;
    expires_in?: unknown;
  } | null;
  if (!data || typeof data.access_token !== "string" || typeof data.expires_in !== "number") {
    return false;
  }
  if (started !== epoch) return false;
  tokens = {
    access: data.access_token,
    refresh: typeof data.refresh_token === "string" ? data.refresh_token : tokens?.refresh ?? null,
    expiresAt: env.now() + data.expires_in * 1000,
  };
  return true;
}

/**
 * Finish a sign-in when the identity provider has sent the browser back with a code. Returns
 * "signed-in", "none" when this page load is not a return from sign-in, or "refused" when the
 * return does not match the sign-in this browser started. The code is removed from the address.
 */
export async function completeSignIn(
  settings: SignInSettings,
  env: Environment,
): Promise<"signed-in" | "none" | "refused"> {
  const url = new URL(env.location.href);
  const code = url.searchParams.get("code");
  const state = url.searchParams.get("state");
  const failed = url.searchParams.has("error");
  if (!code && !failed) return "none";
  const raw = env.pending.getItem(PENDING);
  env.pending.removeItem(PENDING);
  let pending: { verifier?: unknown; state?: unknown; back?: unknown } | null = null;
  try {
    pending = raw ? JSON.parse(raw) : null;
  } catch {
    pending = null;
  }
  const back =
    typeof pending?.back === "string" && pending.back.startsWith(`${env.location.origin}/`)
      ? pending.back
      : redirectUri(env);
  env.history.replaceState(null, "", back);
  if (
    failed ||
    !code ||
    !pending ||
    typeof pending.verifier !== "string" ||
    typeof pending.state !== "string" ||
    pending.state !== state
  ) {
    return "refused";
  }
  const ok = await tokenRequest(settings, env, {
    grant_type: "authorization_code",
    code,
    redirect_uri: redirectUri(env),
    code_verifier: pending.verifier,
    scope: scopes(settings),
  });
  return ok ? "signed-in" : "refused";
}

/** The current access token, renewed with the refresh token when close to expiry. */
export async function accessToken(settings: SignInSettings, env: Environment): Promise<string | null> {
  if (!tokens) return null;
  if (tokens.expiresAt - env.now() > RENEW_BEFORE_MS) return tokens.access;
  if (!tokens.refresh) return null;
  renewing ??= tokenRequest(settings, env, {
    grant_type: "refresh_token",
    refresh_token: tokens.refresh,
    scope: scopes(settings),
  })
    .then((ok) => {
      if (!ok) forget();
      return tokens?.access ?? null;
    })
    .finally(() => {
      renewing = null;
    });
  return renewing;
}

export function signedIn(): boolean {
  return tokens !== null;
}

/** Clear the tokens and sign out at the identity provider. */
export function signOut(settings: SignInSettings, env: Environment): string {
  forget();
  env.pending.removeItem(PENDING);
  const query = new URLSearchParams({ post_logout_redirect_uri: redirectUri(env) });
  const target = `${settings.authority}/oauth2/v2.0/logout?${query}`;
  env.location.assign(target);
  return target;
}

/**
 * The page's network once signed in. It carries only the Studio's own API calls, which the
 * page's gated request helper makes, and adds the bearer token to them. Anything else is
 * refused without being sent. A call refused for its token drops the tokens and signs the
 * person in again; nothing is read without a token.
 */
export function tokenFetch(settings: SignInSettings, env: Environment): typeof fetch {
  return async (input, init) => {
    const url = new URL(input instanceof Request ? input.url : String(input), env.location.href);
    if (url.origin !== env.location.origin || !url.pathname.startsWith("/api/")) {
      throw new TypeError("Only the Studio's own API is reachable from this page.");
    }
    const token = await accessToken(settings, env);
    if (!token) {
      await beginSignIn(settings, env);
      return new Response(
        JSON.stringify({ code: "token_invalid", message: "Signing in again." }),
        { status: 401, headers: { "Content-Type": "application/json" } },
      );
    }
    const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : {}));
    headers.set("Authorization", `Bearer ${token}`);
    headers.delete("x-studio-csrf");
    const response = await env.fetch(url.toString(), { ...init, headers, credentials: "omit" });
    if (response.status === 401) {
      forget();
      await beginSignIn(settings, env);
    }
    return response;
  };
}

/** For tests only: forget every token. */
export function resetForTests(): void {
  forget();
  active = null;
}

let active: { settings: SignInSettings; env: Environment } | null = null;

/** The browser's own environment. */
export function browserEnvironment(): Environment {
  return {
    location: window.location,
    history: window.history,
    pending: window.sessionStorage,
    fetch: window.fetch.bind(window),
    crypto: window.crypto,
    now: () => Date.now(),
  };
}

/**
 * Start the page in token mode in this browser. Once signed in, the page's own request helper
 * reaches the network through the token wrapper, still inside the page's request gate.
 */
export function startBrowserTokenSession(): ReturnType<typeof startTokenSession> {
  return startTokenSession(document, browserEnvironment(), (studioFetch) => {
    window.fetch = studioFetch;
  });
}

/**
 * Start the page in token mode. Returns "local" when the page has no sign-in settings (local
 * and header sign-in), "ready" when signed in and every API call now carries the token,
 * "redirecting" while the browser leaves for the identity provider, or "refused" when a return
 * from sign-in did not match this browser's own request.
 */
export async function startTokenSession(
  doc: Pick<Document, "querySelector">,
  env: Environment,
  install: (studioFetch: typeof fetch) => void,
): Promise<"local" | "ready" | "redirecting" | "refused"> {
  const settings = readSettings(doc);
  if (!settings) return "local";
  active = { settings, env };
  const outcome = await completeSignIn(settings, env);
  if (outcome === "refused") return "refused";
  if (!signedIn()) {
    await beginSignIn(settings, env);
    return "redirecting";
  }
  install(tokenFetch(settings, env));
  return "ready";
}

/** Sign out of the session this page started, if it started one. */
export function signOutOfStudio(): boolean {
  if (!active) return false;
  signOut(active.settings, active.env);
  return true;
}

/** Try again after a refused return: a fresh sign-in. */
export async function retrySignIn(): Promise<void> {
  if (active) await beginSignIn(active.settings, active.env);
}
