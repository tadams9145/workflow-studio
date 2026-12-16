// The page's one request gate: once an identity switch begins, nothing but the switch is sent.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: { contents: `export * from "./src/request-gate.ts";`, resolveDir: root, loader: "ts" },
  absWorkingDir: root,
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  logLevel: "silent",
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);

/** Whether a promise has settled within a few turns of the event loop. */
const settles = async (promise) => {
  let done = false;
  promise.then(
    () => (done = true),
    () => (done = true),
  );
  for (let turn = 0; turn < 5; turn += 1) await new Promise((resolve) => setTimeout(resolve, 0));
  return done;
};

test("before a switch begins, every request is sent", async () => {
  const gate = new ui.RequestGate();
  const sent = [];
  assert.equal(await gate.pass(async () => (sent.push("GET /runs"), "runs")), "runs");
  assert.deepEqual(sent, ["GET /runs"]);
  assert.equal(gate.closed, false);
});

test("two fresh tabs share the first completed session read before sending another", async () => {
  const firstStarted = Promise.withResolvers();
  const firstDelivery = Promise.withResolvers();
  let current;
  let reads = 0;
  const first = ui.readOpeningSession(async () => {
    reads++;
    firstStarted.resolve();
    await firstDelivery.promise;
    current = "first";
    return current;
  });
  await firstStarted.promise;
  const second = ui.readOpeningSession(async () => {
    reads++;
    return current;
  });
  try {
    assert.equal(await settles(second), false);
    assert.equal(reads, 1);
  } finally {
    firstDelivery.resolve();
  }
  assert.deepEqual(await Promise.all([first, second]), ["first", "first"]);
  assert.equal(reads, 2);
});

test("a tab closed during startup releases its place for a sibling", async () => {
  const closing = await import(
    `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}#closing`
  );
  const release = Promise.withResolvers();
  const first = ui.readOpeningSession(() => release.promise);
  let sent = false;
  const suppressed = closing.readOpeningSession(() =>
    closing.pageGate.pass(async () => { sent = true; }),
  );
  closing.pageGate.close();
  release.resolve("author");
  await first;
  assert.equal(await settles(suppressed), false);
  assert.equal(sent, false);
  const sibling = ui.readOpeningSession(async () => "author");
  assert.equal(await settles(sibling), true);
  assert.equal(await sibling, "author");
});

test("startup waits for a page identity change, never repeating other refusals", async () => {
  const expired = { statusCode: 401, code: "session_expired" };
  let reads = 0;
  const delays = [];
  const session = await ui.readOpeningSession(async () => {
    if (++reads === 1) throw expired;
    return { subject: "author" };
  }, async (ms) => delays.push(ms));
  assert.deepEqual(session, { subject: "author" });
  assert.equal(reads, 2);
  assert.deepEqual(delays, [50]);
  let elapsed = 0;
  const delayed = await ui.readOpeningSession(async () => {
    if (elapsed < 16_000) throw expired;
    return { subject: "author" };
  }, async (ms) => { elapsed += ms; });
  assert.deepEqual(delayed, { subject: "author" });
  assert.ok(elapsed >= 16_000 && elapsed <= 18_000);
  for (const [error, count] of [[expired, 35], [{ ...expired, statusCode: 403 }, 1],
    [{ ...expired, code: "other" }, 1]]) {
    reads = 0;
    await assert.rejects(
      ui.readOpeningSession(async () => { reads++; throw error; }, async () => {}),
      (failure) => failure === error,
    );
    assert.equal(reads, count);
  }
});

test("once a switch begins, nothing is sent, and no caller hears back", async () => {
  const gate = new ui.RequestGate();
  const sent = [];
  gate.close();
  for (const name of ["GET /runs/run_1", "POST /releases/rel_1/requests", "POST /logic/validate"]) {
    const answer = gate.pass(async () => sent.push(name));
    // The caller neither succeeds nor fails, so it writes nothing; the reload ends it.
    assert.equal(await settles(answer), false, name);
  }
  assert.deepEqual(sent, []);
  assert.equal(gate.closed, true);
});

test("the switch request itself passes the closed gate", async () => {
  const gate = new ui.RequestGate();
  gate.close();
  const sent = [];
  assert.equal(await gate.exempt(async () => (sent.push("POST /session/identity"), "switched")), "switched");
  assert.deepEqual(sent, ["POST /session/identity"]);
  // Closing again changes nothing.
  gate.close();
  assert.equal(gate.closed, true);
});

test("how a switch ended is carried across the reload once, in the address only", () => {
  assert.deepEqual(ui.readSwitchOutcome("http://127.0.0.1:1/?identity=refused#/reviews"), {
    outcome: "refused",
    address: "http://127.0.0.1:1/#/reviews",
  });
  assert.deepEqual(ui.readSwitchOutcome("http://127.0.0.1:1/?identity=unconfirmed#/reviews"), {
    outcome: "unconfirmed",
    address: "http://127.0.0.1:1/#/reviews",
  });
  // A mark the page never writes is removed and means nothing.
  assert.deepEqual(ui.readSwitchOutcome("http://127.0.0.1:1/?identity=accepted&x=1#/runs"), {
    outcome: null,
    address: "http://127.0.0.1:1/?x=1#/runs",
  });
  assert.deepEqual(ui.readSwitchOutcome("http://127.0.0.1:1/?x=1#/runs"), {
    outcome: null,
    address: "http://127.0.0.1:1/?x=1#/runs",
  });
  assert.equal(
    ui.addressAfterSwitch("http://127.0.0.1:1/#/workflows/a", "refused"),
    "http://127.0.0.1:1/?identity=refused#/reviews",
  );
  assert.equal(
    ui.addressAfterSwitch("http://127.0.0.1:1/?identity=refused#/runs", "unconfirmed"),
    "http://127.0.0.1:1/?identity=unconfirmed#/reviews",
  );
  assert.equal(
    ui.addressAfterSwitch("http://127.0.0.1:1/?identity=refused#/runs", "accepted"),
    "http://127.0.0.1:1/#/reviews",
  );
});

test("a switch refused in words is refused; one with no answer, or a server failure, is unconfirmed", () => {
  assert.equal(ui.switchOutcome(null), "accepted");
  for (const status of [400, 401, 403, 404, 409, 422, 429])
    assert.equal(ui.switchOutcome({ statusCode: status }), "refused", String(status));
  for (const failure of [{ statusCode: 500 }, { statusCode: 502 }, { statusCode: 503 }, new Error("Studio is unavailable."), new Error("timed out"), "x"])
    assert.equal(ui.switchOutcome(failure), "unconfirmed", JSON.stringify(failure));
});

test("after the reload the dialog says how the switch ended, only where fixture sign-in is offered", () => {
  assert.equal(ui.switchNotice("refused", true), "Enter a current fixture access code.");
  assert.equal(
    ui.switchNotice("unconfirmed", true),
    "The switch could not be confirmed; the header shows who is signed in now.",
  );
  assert.equal(ui.switchNotice(null, true), "");
  // With hosted sign-in there is no fixture dialog to open, whatever the address says.
  assert.equal(ui.switchNotice("refused", false), "");
  assert.equal(ui.switchNotice("unconfirmed", false), "");
});

test("a chain begun before the switch sends nothing more once it has begun", async () => {
  const gate = new ui.RequestGate();
  const sent = [];
  let answerFirst;
  // The first request leaves before the switch begins; its answer arrives after.
  const first = gate.pass(() => (sent.push("GET /releases"), new Promise((resolve) => (answerFirst = resolve))));
  let next;
  const chain = first.then(() => {
    next = gate.pass(async () => sent.push("POST /releases/rel_1/requests"));
  });
  gate.close();
  answerFirst([]);
  await chain;
  assert.equal(await settles(next), false, "the chain's next request never settles");
  assert.deepEqual(sent, ["GET /releases"], "only the request sent before the switch left");
});

// Every way the page can reach the network, found in its source: each must pass the gate.
import { readdirSync, readFileSync } from "node:fs";
import { join } from "node:path";
const sources = (dir) =>
  readdirSync(dir, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory()
      ? sources(join(dir, entry.name))
      : /\.(ts|tsx)$/.test(entry.name)
        ? [join(dir, entry.name)]
        : [],
  );

test("every request the page makes passes the gate; only the switch is exempt", () => {
  const found = [];
  for (const file of sources(join(root, "src"))) {
    const text = readFileSync(file, "utf8");
    const name = file.slice(root.length);
    for (const pattern of [/\bXMLHttpRequest\b/g, /\bEventSource\b/g, /\bsendBeacon\b/g, /\bWebSocket\b/g, /\bimport\(/g])
      for (const match of text.matchAll(pattern)) found.push(`${name}: ${match[0]}`);
    // The body of the page's one request helper, reached only through the places checked below.
    const helperBody = (() => {
      if (name !== "src/useStudioWorkspace.tsx") return null;
      const start = text.indexOf("const ungatedRequest = useCallback(");
      if (start < 0) return null;
      const open = text.indexOf("=> {", start) + 3;
      let depth = 0;
      for (let at = open; at < text.length; at += 1) {
        if (text[at] === "{") depth += 1;
        else if (text[at] === "}" && --depth === 0) return [open, at];
      }
      return null;
    })();
    // Token sign-in (lane 7C) is the transport beneath the gate, not a page request: it talks
    // to the identity provider before the page starts, and afterwards only adds the token to
    // what the gated helper sends. Its own network use is held to its one environment.
    if (name === "src/token-sign-in.ts") {
      // Token sign-in (lane 7C) sends only two things: the identity protocol's token exchange,
      // to the configured issuer, and the Studio's own API calls that the gated helper above
      // makes, with the token added. Every line that names the network is listed exactly.
      const permitted = new Set([
        "fetch: typeof fetch;",
        "const response = await env.fetch(`${settings.authority}/oauth2/v2.0/token`, {",
        "export function tokenFetch(settings: SignInSettings, env: Environment): typeof fetch {",
        'const response = await env.fetch(url.toString(), { ...init, headers, credentials: "omit" });',
        "fetch: window.fetch.bind(window),",
        "window.fetch = studioFetch;",
        "install: (studioFetch: typeof fetch) => void,",
      ]);
      for (const line of text.split("\n")) {
        const code = line.trim();
        if (code.startsWith("*") || code.startsWith("//") || code.startsWith("/*")) continue;
        if (/\bfetch\b/.test(code) && !permitted.has(code)) found.push(`${name}: ${code}`);
      }
      // The API send is reached only after the same-origin /api/ check, which refuses the rest.
      const wrapper = text.slice(text.indexOf("export function tokenFetch("));
      const guard = wrapper.indexOf('url.origin !== env.location.origin || !url.pathname.startsWith("/api/")');
      const refusal = wrapper.indexOf("throw new TypeError(", guard);
      const send = wrapper.indexOf("await env.fetch(url.toString()");
      if (!(guard > 0 && refusal > guard && send > refusal)) found.push(`${name}: the API send is not behind its check`);
      continue;
    }
    // Any use of the name counts, called or not, so an alias or a spaced call is caught too.
    for (const match of text.matchAll(/\bfetch\b/g)) {
      const before = text.slice(Math.max(0, match.index - 40), match.index);
      const helper = !!helperBody && match.index > helperBody[0] && match.index < helperBody[1];
      if (!helper && !/pageGate\.pass\(\(\) => $/.test(before)) found.push(`${name}: ungated fetch`);
    }
    // The ungated helper may be named in these places only: where it is made, the gated
    // wrapper every other request goes through (with the wrapper's dependency list), and the
    // exempt switch. Any other use of the name, an alias included, could send without the gate.
    const uses = [...text.matchAll(/\bungatedRequest\b/g)];
    if (name !== "src/useStudioWorkspace.tsx") {
      for (const _use of uses) found.push(`${name}: ungated helper used`);
      continue;
    }
    const allowed = (index) => {
      const before = text.slice(Math.max(0, index - 60), index);
      const after = text.slice(index);
      return (
        (/const $/.test(before) && after.startsWith("ungatedRequest = useCallback(")) ||
        (/pageGate\.pass\(\(\) => $/.test(before) && after.startsWith("ungatedRequest<T>(path, method, body, decode)")) ||
        (/ungatedRequest<T>\(path, method, body, decode\)\),\n\s*\[$/.test(before) && after.startsWith("ungatedRequest],")) ||
        (/pageGate\.exempt\(\(\) =>\s*$/.test(before) && after.startsWith('ungatedRequest("/session/identity"'))
      );
    };
    const kinds = uses.map((use) => (allowed(use.index) ? "allowed" : "other"));
    if (kinds.filter((kind) => kind === "allowed").length !== 4) found.push(`${name}: the helper's places changed`);
    for (const kind of kinds) if (kind === "other") found.push(`${name}: ungated helper used outside its permitted places`);
  }
  assert.deepEqual(found, []);
});

test("the page counts as covered while any dialog App can open is open", () => {
  const text = readFileSync(join(root, "src/useStudioWorkspace.tsx"), "utf8");
  const start = text.indexOf("const covered =");
  assert.ok(start >= 0, "App names what covers the page");
  const covered = text.slice(start, text.indexOf(";\n", start));
  // The components that are dialogs: those whose source opens one.
  const dialogs = new Set(["Dialog"]);
  for (const file of sources(join(root, "src")))
    if (/<Dialog\b/.test(readFileSync(file, "utf8")))
      for (const match of readFileSync(file, "utf8").matchAll(/export function (\w+)/g)) dialogs.add(match[1]);
  // The shell and API view contain the dialogs Studio opens directly.
  const dialogSource = [
    join(root, "src/App.tsx"),
    join(root, "src/StudioShell.tsx"),
    ...sources(join(root, "src/shell")),
    ...sources(join(root, "src/views")),
  ].map((file) => readFileSync(file, "utf8")).join("\n");
  // The state each one is opened by: its `open` value, or the condition it is rendered under.
  const openers = [];
  for (const match of dialogSource.matchAll(/<(\w+)\b[^>]*?\bopen=\{([^}]*)\}/g))
    if (dialogs.has(match[1])) openers.push(match[2]);
  for (const match of dialogSource.matchAll(/\{([^{}]*?) && \(\s*<(\w+)\b/g))
    if (dialogs.has(match[2])) openers.push(match[1]);
  const missing = openers
    .map((expression) => /[A-Za-z_]\w*/.exec(expression.trim())?.[0])
    .filter((name) => !new RegExp(`\\b${name}\\b`).test(covered));
  assert.ok(openers.length >= 8, `every dialog was found: ${openers.join(" | ")}`);
  assert.deepEqual(missing, []);
});
