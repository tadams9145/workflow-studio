import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import test from "node:test";
import { canonicalJson } from "./dist/canonical.js";
import {
  Client,
  createApplicationTransport,
  createLoopbackTransport,
  StudioRequestError,
} from "./dist/index.js";

const at = "2026-11-10T00:00:00Z";
const id = (n) => n.toString(16).padStart(24, "0");
const history = (n) => ({
  id: "run_" + id(n),
  workflow_name: "Synthetic",
  version: 1,
  status: "completed",
  created_at: at,
  reason: null,
});
const workflows = (n) => ({
  spec: { id: "workflow-" + n },
  revision: 1,
  saved_at: at,
});
function reviews(n) {
  const packet = {
    schema_version: 1,
    id: "rev_" + id(n),
    run_id: history(n).id,
    workflow_id: workflows(n).spec.id,
    release_id: "rel_" + id(n),
    release_digest: "f".repeat(64),
    node_id: "review",
    submitter: "author",
    fields: { summary: "Synthetic draft" },
    origins: { summary: "ai_draft" },
    receipt_digests: {},
    created_at: at,
    expires_at: "2026-11-10T01:00:00Z",
    evidence_max_age_seconds: 86400,
  };
  return {
    packet,
    packet_digest: createHash("sha256")
      .update(canonicalJson(packet))
      .digest("hex"),
    status: "pending",
    decision: null,
  };
}
const page = (items, next_cursor = null) => ({ items, next_cursor });
const invalid = (error) =>
  error instanceof StudioRequestError &&
  error.code === "invalid_response" &&
  error.outcome === "read_only";

for (const [method, path, row] of [
  ["history", "runs", history],
  ["reviews", "reviews", reviews],
  ["workflows", "workflows", workflows],
]) {
  test(
    method + " materializes validated array pages across sparse results",
    async () => {
      const rows = Array.from({ length: 101 }, (_, i) => row(i));
      const cursor = "-_".repeat(256);
      const pages = [
        page(rows.slice(0, 50), "one"),
        page([], "two"),
        page(rows.slice(50, 100), cursor),
        page(rows.slice(100)),
      ];
      const seen = [];
      const client = new Client(
        createLoopbackTransport("http://127.0.0.1:8765", {
          fetch: async (url, options) => {
            assert.equal(options.method, "GET");
            seen.push(url);
            return Response.json(pages.shift());
          },
        }),
      );
      try {
        assert.deepEqual(await client[method](), rows);
        assert.deepEqual(
          seen,
          ["", "&cursor=one", "&cursor=two", "&cursor=" + cursor].map(
            (suffix) =>
              "http://127.0.0.1:8765/api/" + path + "?limit=50" + suffix,
          ),
        );
      } finally {
        client.close();
      }
    },
  );

  test(method + " preserves whole legacy arrays only on page one", async () => {
    const rows = Array.from({ length: 51 }, (_, i) => row(i));
    const client = new Client(async () => Response.json(rows));
    assert.deepEqual(await client[method](), rows);
    const pages = [page([], "one"), rows];
    await assert.rejects(
      new Client(async () => Response.json(pages.shift()))[method](),
      invalid,
    );
  });

  test(
    method + " never returns partial data when later pages fail validation",
    async () => {
      const malformed = row(2);
      if (method === "history") malformed.status = "bad";
      if (method === "reviews") malformed.packet.fields.summary += " changed";
      if (method === "workflows") malformed.revision = -1;
      const pages = [page([row(1)], "one"), page([malformed], "two"), page([])];
      await assert.rejects(
        new Client(async () => Response.json(pages.shift()))[method](),
        (error) =>
          error.outcome === "read_only" &&
          error.code ===
            (method === "reviews"
              ? "packet_digest_mismatch"
              : "invalid_response"),
      );
      assert.equal(pages.length, 1);
    },
  );

  test(method + " rejects cycles across nonadjacent pages", async () => {
    const pages = [page([], "A"), page([], "B"), page([], "A")];
    await assert.rejects(
      new Client(async () => Response.json(pages.shift()))[method](),
      invalid,
    );
    assert.equal(pages.length, 0);
  });
}

test("bad cursor or envelope stops before sending a continuation", async () => {
  for (const value of [
    ...["", "a\n", "?next=other", "/bad", "x".repeat(513), 5, true, {}].map(
      (cursor) => page([], cursor),
    ),
    { items: [] },
    { next_cursor: null },
    { ...page([]), extra: true },
    page({}),
    page(Array.from({ length: 51 }, (_, i) => history(i))),
  ]) {
    let calls = 0;
    const client = new Client(async () =>
      Response.json(++calls === 1 ? value : page([])),
    );
    await assert.rejects(client.history(), invalid);
    assert.equal(calls, 1);
  }
});

test("lossless workflow page reads retain the extended response budget", async () => {
  const row = workflows(1);
  row.spec.payload = Array.from({ length: 30 }).reduce(
    (child) => [child],
    "ok",
  );
  assert.deepEqual(
    await new Client(async () => Response.json(page([row]))).workflows(),
    [row],
  );
});

test("a session exchange invalidates an in-flight list, even on its last page", async () => {
  const client = new Client(async (path) => {
    if (path === "/api/session/identity") return Response.json({ csrf: "new" });
    await client.signInFixture("new-identity");
    return Response.json(page([history(1)]));
  });
  await assert.rejects(
    client.history(),
    (error) => error.outcome === "read_only",
  );
});

test("only bounded loopback GET collection queries can be sent", async () => {
  let calls = 0;
  const fetch = async () => {
    calls++;
    return Response.json(page([]));
  };
  const app = createApplicationTransport("https://studio.invalid", {
    token: () => "fixture",
    fetch,
  });
  const loopback = createLoopbackTransport("http://127.0.0.1:8765", { fetch });
  const get = { method: "GET", headers: {}, redirect: "error" };
  const path = "/api/runs?limit=50";
  const denied = (error) => error.outcome === "not_sent";
  try {
    await assert.rejects(app(path, get), denied);
    for (const suffix of [
      "\n",
      "&status=queued",
      "&cursor=",
      "&cursor=a&more=b",
      "&cursor=a/",
      "&cursor=" + "a".repeat(513),
    ])
      await assert.rejects(loopback(path + suffix, get), denied);
    await assert.rejects(loopback(path, { ...get, method: "POST" }), denied);
    await assert.rejects(loopback(path, { ...get, body: "{}" }), denied);
    await assert.rejects(loopback("/api/catalog?limit=50", get), denied);
    assert.equal(calls, 0);
  } finally {
    loopback.close();
    app.close();
  }
});

test("all 25,001 historical runs arrive once despite a newer insert", async () => {
  const ids = Array.from({ length: 25_001 }, (_, i) => 25_001 - i);
  let calls = 0;
  const client = new Client(async (path) => {
    const url = new URL(path, "http://127.0.0.1");
    assert.equal(url.searchParams.get("limit"), "50");
    const after = url.searchParams.get("cursor");
    const start = after ? ids.indexOf(Number(after)) + 1 : 0;
    const found = ids.slice(start, start + 50);
    const next =
      start + found.length < ids.length ? String(found.at(-1)) : null;
    if (++calls === 1) ids.unshift(25_002);
    return Response.json(page(found.map(history), next));
  });
  const runs = await client.history();
  assert.equal(calls, 501);
  assert.deepEqual(
    runs.map((run) => run.id),
    ids.slice(1).map((n) => history(n).id),
  );
});

test("a refused continuation fails the entire read", async () => {
  const responses = [
    Response.json(page([history(1)], "older")),
    Response.json({ code: "invalid_cursor" }, { status: 422 }),
  ];
  const client = new Client(async () => responses.shift());
  await assert.rejects(
    client.history(),
    (error) => error.statusCode === 422 && error.outcome === "read_only",
  );
  assert.equal(responses.length, 0);
});
