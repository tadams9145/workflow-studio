import assert from "node:assert/strict";
import { createRequire } from "node:module";
import test from "node:test";
import { act, createElement } from "react";
import { createRoot } from "react-dom/client";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export { PricingV2Inbox } from "./src/PricingV2Inbox";
      export { PricingV2Packet } from "./src/PricingV2Packet";
      export { PricingV2Requests, PricingRequestForm } from "./src/PricingV2Requests";
      export { ReviewInbox } from "./src/ReviewInbox";
      export { default as RunHistoryView } from "./src/views/RunHistoryView";
      export { BuilderRunPanel } from "./src/views/builder/BuilderRunPanel";
      export { useStudioWorkspace } from "./src/useStudioWorkspace";
      export { WorkspaceStatus } from "./src/shell/WorkspaceStatus";
      export { Button } from "./src/components/ui/button";
      export { LoadMore } from "./src/common/LoadMore";
      export { RunInspector } from "./src/common/RunInspector";
      export { ContentReads } from "./src/ContentReads";
    `,
    resolveDir: root,
    loader: "tsx",
  },
  absWorkingDir: root,
  loader: { ".svg": "text", ".css": "empty" },
  tsconfig: "tsconfig.json",
  packages: "external",
  bundle: true,
  platform: "node",
  format: "cjs",
  write: false,
});
const scope = {};
new Function("module", "require", bundle.text)(
  scope,
  createRequire(import.meta.url),
);
const {
  PricingV2Inbox,
  PricingV2Packet,
  PricingV2Requests,
  PricingRequestForm,
  ReviewInbox,
  RunHistoryView,
  BuilderRunPanel,
  useStudioWorkspace,
  WorkspaceStatus,
  LoadMore,
  RunInspector,
  ContentReads,
  Button,
} = scope.exports;

// Exercise real React state, effects and cleanup without mounting any child widgets.
async function exercise(read, check, { hash = "", fetch } = {}) {
  const originalFetch = globalThis.fetch;
  globalThis.fetch =
    fetch ??
    (() => {
      throw new Error("Unexpected request");
    });
  globalThis.IS_REACT_ACT_ENVIRONMENT = true;
  const document = { addEventListener() {}, removeEventListener() {} };
  globalThis.document = document;
  globalThis.window = {
    document,
    HTMLIFrameElement: class {},
    addEventListener() {},
    removeEventListener() {},
    scrollTo() {},
    location: new URL("http://127.0.0.1/" + hash),
  };
  const tree = createRoot({
    nodeType: 1,
    tagName: "DIV",
    ownerDocument: document,
    addEventListener() {},
  });
  let current;
  function Probe() {
    current = read();
    return null;
  }
  const render = () => act(async () => tree.render(createElement(Probe)));
  try {
    await render();
    await check(() => current, render);
  } finally {
    await act(async () => tree.unmount());
    globalThis.fetch = originalFetch;
    delete globalThis.IS_REACT_ACT_ENVIRONMENT;
    delete globalThis.window;
    delete globalThis.document;
  }
}

function all(element, type) {
  if (Array.isArray(element))
    return element.flatMap((entry) => all(entry, type));
  if (!element?.props) return [];
  return [
    ...(element.type === type ? [element.props] : []),
    ...all(element.props.children, type),
  ];
}
const more = (element) => all(element, LoadMore)[0]?.load;
const page = (items, next_cursor = null) => ({ items, next_cursor });
const at = "2026-11-10T00:00:00Z";
const run = {
  id: "run_" + "a".repeat(24),
  workflow_name: "Private",
  inputs: {},
  execution: { attempt: 1, max_attempts: 3, events: [] },
  status: "completed",
  created_at: at,
  version: 1,
  steps: [{ node_id: "read", receipt_id: "evidence" }],
};
const receipt = { id: "evidence", run_id: run.id };
const draft = (id) => ({
  spec: { id, name: id, nodes: [], edges: [], inputs: [], example_input: {} },
  saved_at: at,
  revision: 1,
  authoring_surface: "canvas",
});
const denied = (status = 422) =>
  Response.json(
    { code: "invalid_cursor", message: "Restart the list." },
    { status },
  );

function workspace(overrides) {
  return {
    hash: "#/runs/" + run.id + "?step=read",
    fetch: async (path) => {
      const specific = overrides(path);
      if (specific !== undefined) return specific;
      if (path === "/api/session")
        return Response.json({
          team: "lab",
          subject: "reviewer",
          permissions: [
            "read",
            "author",
            "author_uncertified",
            "read_evidence",
          ],
          csrf: "test",
        });
      if (path === "/api/workflows?limit=50")
        return Response.json(
          page([draft("service-brief"), draft("private")], "older"),
        );
      if (path.startsWith("/api/workflows/")) return denied(404);
      if (path === "/api/runs?limit=50")
        return Response.json(page([run], "older"));
      if (path === "/api/runs/" + run.id) return Response.json(run);
      if (path.endsWith("/evidence/evidence")) return Response.json(receipt);
      return Response.json([]);
    },
  };
}

test("workspace loads after the sibling page finishes opening", async () => {
  const ready = Promise.withResolvers();
  let sessions = 0;
  await exercise(
    useStudioWorkspace,
    async (read) => {
      await act(async () => {
        const timer = setTimeout(() => ready.reject(new Error("No session retry")), 3000);
        try {
          await ready.promise;
        } finally {
          clearTimeout(timer);
        }
      });
      assert.equal(sessions, 2);
      assert.equal(read().contract.workflows.length, 2);
    },
    workspace((path) => {
      if (path === "/api/session" && ++sessions === 1)
        return Response.json({ code: "session_expired" }, { status: 401 });
      if (path === "/api/workflows?limit=50") ready.resolve();
    }),
  );
});

test("an exhausted opening session offers a full reload from any workspace route", async () => {
  let waits = 0;
  let reloads = 0;
  let reads = 0;
  // Advance just the startup backoff. Keep the request deadlines on real timers.
  const timer = globalThis.setTimeout;
  globalThis.setTimeout = (callback, ms, ...args) => {
    if ([50, 150, 300, 500, 1000, 2000].includes(ms)) {
      waits += ms;
      queueMicrotask(callback);
      return;
    }
    return timer(callback, ms, ...args);
  };
  try {
    await exercise(
      useStudioWorkspace,
      async (read) => {
        window.location.reload = () => {
          reloads++;
        };
        const { status } = read();
        assert.equal(waits, 60_000);
        assert.equal(reads, 35);
        for (const standalonePage of [undefined, "Audit"]) {
          const view = WorkspaceStatus({ ...status, standalonePage });
          const [retry] = all(view, Button);
          assert.equal(retry.children.at(-1).trim(), "Reload workspace");
          await act(async () => retry.onClick());
        }
        assert.equal(reloads, 2);
        assert.equal(reads, 35);
      },
      workspace((path) => {
        assert.equal(path, "/api/session");
        reads++;
        return Response.json({ code: "session_expired" }, { status: 401 });
      }),
    );
  } finally {
    globalThis.setTimeout = timer;
  }
});

test("a normal workspace outage retries the read without a document reload", async () => {
  let reads = 0;
  await exercise(
    useStudioWorkspace,
    async (read) => {
      const [retry] = all(WorkspaceStatus(read().status), Button);
      assert.equal(retry.children.at(-1).trim(), "Try again");
      await act(async () => retry.onClick());
      assert.equal(reads, 2);
      assert.equal(read().status.workspaceReady, true);
    },
    workspace((path) => {
      if (path === "/api/session" && ++reads === 1) return denied(503);
    }),
  );
});

test("a rejected draft continuation hides old options without deleting local edits", async () => {
  let retry = false;
  await exercise(
    useStudioWorkspace,
    async (read) => {
      assert.equal(read().contract.workflows.length, 2);
      await act(async () =>
        read().contract.edit((spec) => {
          spec.name = "Unsaved";
        }),
      );
      await act(async () => read().contract.moreSavedWorkflows());
      assert.equal(read().contract.savedWorkflowError, true);
      assert.equal(read().contract.moreSavedWorkflows, undefined);
      assert.deepEqual(read().contract.workflows, []);
      assert.equal(read().contract.draft.spec.name, "Unsaved");
      retry = true;
      await act(async () => read().contract.refreshSavedWorkflows());
      assert.deepEqual(
        read().contract.workflows.map((item) => item.spec.id),
        ["fresh"],
      );
      assert.equal(read().contract.savedWorkflowError, false);
      assert.equal(read().contract.draft.spec.name, "Unsaved");
      // A newer local write supersedes the picker snapshot, never the authorization failure.
      await act(async () => read().contract.openWorkflow(draft("fresh")));
      assert.deepEqual(
        read().contract.workflows.map((item) => item.spec.id),
        ["fresh"],
      );
    },
    workspace((path) => {
      if (path.includes("/workflows?limit=50&cursor")) return denied();
      if (retry && path === "/api/workflows?limit=50")
        return Response.json(page([draft("fresh")]));
    }),
  );
});

function history() {
  const { history } = useStudioWorkspace();
  return { history, view: RunHistoryView(history) };
}
for (const status of [403, 422, 503]) {
  test(
    "history failure " + status + " removes the selected run and receipt",
    async () => {
      await exercise(
        history,
        async (read) => {
          assert.deepEqual(read().history.receipt, receipt);
          assert.equal(all(read().view, RunInspector).length, 1);
          assert.equal(all(read().view, ContentReads).length, 1);
          await act(async () => more(read().view)());
          assert.equal(read().history.run, null);
          assert.equal(read().history.receipt, null);
          assert.deepEqual(read().history.initialHistory, []);
          assert.equal(more(read().view), undefined);
          assert.equal(all(read().view, RunInspector).length, 0);
          assert.equal(all(read().view, ContentReads).length, 0);
          assert.equal(all(read().view, "button").length, 0);
          await act(async () => all(read().view, Button)[0].onClick());
          assert.deepEqual(read().history.run, run);
          assert.deepEqual(read().history.receipt, receipt);
          assert.equal(all(read().view, RunInspector).length, 1);
        },
        workspace((path) =>
          path.startsWith("/api/runs?limit=50&") ? denied(status) : undefined,
        ),
      );
    },
  );
}

test("a late routed read cannot restore content after a history refusal", async () => {
  const pending = Promise.withResolvers();
  await exercise(
    history,
    async (read) => {
      await act(async () => more(read().view)());
      await act(async () => pending.resolve(Response.json(run)));
      assert.equal(read().history.run, null);
      assert.equal(read().history.receipt, null);
    },
    workspace((path) => {
      if (path === "/api/runs/" + run.id) return pending.promise;
      if (path.startsWith("/api/runs?limit=50&")) return denied();
    }),
  );
});

const packet = (id, name = id) => ({
  status: "pending",
  packet: {
    id,
    workflow_id: name,
    submitter: "author",
    fields: {},
    origins: {},
    receipt_digests: {},
    created_at: at,
    expires_at: "2030-01-01T00:00:00Z",
  },
});
const inboxRows = (view) =>
  all(all(view, "nav")[0]?.children, "button").map(
    (button) => all(button.children, "code")[0].children,
  );
function inbox(overrides) {
  return {
    activeView: true,
    subject: "reviewer",
    canReview: true,
    busy: "",
    work: async (_label, fn) => fn(),
    api: async (path) => {
      const response = overrides(path);
      if (response !== undefined) return response;
      switch (path) {
        case "/reviews?limit=50":
          return page([packet("one")], "A");
        case "/reviews?limit=50&cursor=A":
          return page([packet("two")], "B");
        case "/reviews?limit=50&cursor=B":
          return page([packet("three")]);
        case "/review-status?limit=50":
          return page([], "C");
        case "/review-status?limit=50&cursor=C":
          return page([], "D");
        case "/review-status?limit=50&cursor=D":
          return page([]);
        case "/reviews/two":
          return packet("two", "verified");
        default:
          return null;
      }
    },
  };
}

test("selecting an older packet rereads it without losing loaded rows or either cursor", async () => {
  const seen = [];
  const props = inbox((path) => {
    seen.push(path);
  });
  await exercise(
    () => ReviewInbox(props),
    async (read, render) => {
      await act(async () => more(read())());
      assert.deepEqual(inboxRows(read()), ["one", "two"]);
      props.reviewId = "two";
      await render();
      assert.deepEqual(inboxRows(read()), ["one", "two"]);
      assert.equal(
        all(all(read(), "article")[0].children, "h3")[0].children,
        "verified",
      );
      assert.ok(seen.includes("/reviews/two"));
      assert.ok(seen.includes("/review-status/two"));
      assert.equal(
        seen.filter((path) => path === "/reviews?limit=50").length,
        1,
      );
      await act(async () => more(read())());
      assert.ok(seen.includes("/review-status?limit=50&cursor=D"));
      assert.deepEqual(inboxRows(read()), ["one", "two", "three"]);
    },
  );
});

test("a revoked detail or status continuation cannot leave cached packets on screen", async () => {
  for (const revoked of ["/reviews/two", "/review-status?limit=50&cursor=C"]) {
    const props = inbox((path) => {
      if (path === revoked) throw { statusCode: 403 };
    });
    await exercise(
      () => ReviewInbox(props),
      async (read, render) => {
        await act(async () => more(read())().catch(() => {}));
        if (revoked === "/reviews/two") {
          props.reviewId = "two";
          await render();
        }
        assert.deepEqual(inboxRows(read()), []);
        assert.equal(all(read(), "article").length, 0);
        assert.equal(more(read()), undefined);
      },
    );
  }
});

test("a late receipt read cannot restore evidence after losing access", async () => {
  const pending = Promise.withResolvers();
  await exercise(
    history,
    async (read) => {
      assert.deepEqual(read().history.run, run);
      await act(async () => more(read().view)());
      await act(async () => pending.resolve(Response.json(receipt)));
      assert.equal(read().history.run, null);
      assert.equal(read().history.receipt, null);
    },
    workspace((path) => {
      if (path.endsWith("/evidence/evidence")) return pending.promise;
      if (path.startsWith("/api/runs?limit=50&")) return denied();
    }),
  );
});

test("an empty draft page can restart after a refused continuation", async () => {
  let reads = 0;
  await exercise(
    useStudioWorkspace,
    async (read) => {
      await act(async () => read().status.moreWorkflows());
      assert.equal(read().status.savedWorkflowError, true);
      await act(async () => read().status.moreWorkflows());
      assert.equal(read().status.savedWorkflowError, false);
      assert.equal(read().contract.draft.spec.id, "fresh");
      assert.equal(reads, 2);
    },
    workspace((path) => {
      if (path === "/api/workflows?limit=50")
        return Response.json(
          ++reads === 1 ? page([], "older") : page([draft("fresh")]),
        );
      if (path.startsWith("/api/workflows?limit=50&")) return denied();
    }),
  );
});

test("a draft cursor cycle resets to an empty picker", async () => {
  await exercise(
    useStudioWorkspace,
    async (read) => {
      await act(async () => read().contract.moreSavedWorkflows());
      assert.equal(read().contract.workflows.length, 3);
      await act(async () => read().contract.moreSavedWorkflows());
      assert.deepEqual(read().contract.workflows, []);
      assert.equal(read().contract.moreSavedWorkflows, undefined);
      assert.equal(read().contract.savedWorkflowError, true);
    },
    workspace((path) => {
      if (path.endsWith("&cursor=older"))
        return Response.json(page([draft("older")], "repeat"));
      if (path.endsWith("&cursor=repeat"))
        return Response.json(page([], "older"));
    }),
  );
});

test("pending direct authorization keeps the selected detail hidden", async () => {
  const pending = Promise.withResolvers();
  const props = inbox((path) =>
    path === "/reviews/two" ? pending.promise : undefined,
  );
  await exercise(
    () => ReviewInbox(props),
    async (read, render) => {
      await act(async () => more(read())());
      props.reviewId = "two";
      await render();
      assert.deepEqual(inboxRows(read()), ["one", "two"]);
      assert.equal(all(read(), "article").length, 0);
      await act(async () => pending.resolve(packet("wrong")));
      assert.equal(all(read(), "article").length, 0);
      assert.deepEqual(inboxRows(read()), []);
    },
  );
});

const refusedRun = (status = 403) =>
  Response.json(
    {
      code: status === 404 ? "unavailable" : "content_not_permitted",
      message: "This run is unavailable.",
    },
    { status },
  );

function builder() {
  const { history, runPanel, spec } = useStudioWorkspace();
  return { history, view: spec && BuilderRunPanel({ ...runPanel, spec }) };
}

for (const screen of [history, builder]) {
  test(
    screen.name +
      " drops the run and receipt when Refresh run status is refused",
    async () => {
      let reads = 0;
      await exercise(
        screen,
        async (read) => {
          assert.deepEqual(read().history.receipt, receipt);
          await act(async () => all(read().view, RunInspector)[0].refresh());
          assert.equal(read().history.run, null);
          assert.equal(read().history.receipt, null);
          assert.equal(all(read().view, RunInspector).length, 0);
          assert.equal(all(read().view, ContentReads).length, 0);
          assert.equal(reads, 2);
          if (screen === history) {
            assert.equal(read().history.unavailableRun, run.id);
            await act(async () => all(read().view, Button)[0].onClick());
            assert.deepEqual(read().history.run, run);
            assert.deepEqual(read().history.receipt, receipt);
          }
        },
        workspace((path) => {
          if (path === "/api/runs/" + run.id && ++reads === 2)
            return refusedRun();
        }),
      );
    },
  );
}

test("a refused refresh invalidates earlier status and receipt reads", async () => {
  const lateRun = Promise.withResolvers();
  const lateReceipt = Promise.withResolvers();
  let reads = 0;
  await exercise(
    history,
    async (read) => {
      let first;
      await act(async () => {
        first = read().history.refreshRun(run.id);
      });
      await act(async () => all(read().view, RunInspector)[0].refresh());
      await act(async () => {
        lateRun.resolve(Response.json(run));
        lateReceipt.resolve(Response.json(receipt));
        await first;
      });
      assert.equal(read().history.run, null);
      assert.equal(read().history.receipt, null);
    },
    workspace((path) => {
      if (path.endsWith("/evidence/evidence")) return lateReceipt.promise;
      if (path !== "/api/runs/" + run.id) return;
      if (++reads === 2) return lateRun.promise;
      if (reads === 3) return refusedRun(404);
    }),
  );
});

test("an older refusal does not clear the most recent refresh of the same run", async () => {
  let reads = 0;
  const late = Promise.withResolvers();
  const latest = { ...run, workflow_name: "Reauthorized" };
  await exercise(
    history,
    async (read) => {
      let first;
      await act(async () => {
        first = read().history.refreshRun(run.id);
      });
      await act(async () => read().history.refreshRun(run.id));
      await act(async () => {
        late.resolve(refusedRun());
        await first;
      });
      assert.deepEqual(read().history.run, latest);
      assert.deepEqual(read().history.receipt, receipt);
    },
    workspace((path) => {
      if (path !== "/api/runs/" + run.id) return;
      if (++reads === 2) return late.promise;
      if (reads === 3) return Response.json(latest);
    }),
  );
});

test("an earlier refusal cannot clear a different run and receipt", async () => {
  let reads = 0;
  const late = Promise.withResolvers();
  const newer = { ...run, id: "run_" + "b".repeat(24) };
  const freshReceipt = { ...receipt, run_id: newer.id };
  await exercise(
    history,
    async (read) => {
      let first;
      await act(async () => {
        first = read().history.refreshRun(run.id);
      });
      await act(async () =>
        read().history.navigate({
          view: "history",
          runId: newer.id,
          stepId: "read",
        }),
      );
      await act(async () => {
        late.resolve(refusedRun());
        await first;
      });
      assert.deepEqual(read().history.run, newer);
      assert.deepEqual(read().history.receipt, freshReceipt);
    },
    workspace((path) => {
      if (path === "/api/runs/" + run.id && ++reads === 2) return late.promise;
      if (path === "/api/runs/" + newer.id) return Response.json(newer);
      if (path === "/api/runs/" + newer.id + "/evidence/evidence")
        return Response.json(freshReceipt);
    }),
  );
});

test("automatic run status polling clears evidence when access is revoked", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let reads = 0;
  await exercise(
    history,
    async (read) => {
      assert.deepEqual(read().history.receipt, receipt);
      await act(async () => t.mock.timers.tick(750));
      assert.equal(reads, 2);
      assert.equal(read().history.run, null);
      assert.equal(read().history.receipt, null);
    },
    workspace((path) => {
      if (path !== "/api/runs/" + run.id) return;
      return ++reads === 1
        ? Response.json({ ...run, status: "running" })
        : refusedRun();
    }),
  );
});

for (const outlineOnly of [true, false]) {
  test(
    "reopening a run after content access changes clears the full cached record (" +
      (outlineOnly ? "outline" : "unavailable") +
      ")",
    async () => {
      let reads = 0;
      const outline = {
        id: run.id,
        steps: [],
        content: { visible: false, who: "Reviewer" },
      };
      await exercise(
        history,
        async (read) => {
          assert.deepEqual(read().history.receipt, receipt);
          await act(async () => read().history.navigate({ view: "build" }));
          await act(async () =>
            read().history.navigate({
              view: "history",
              runId: run.id,
              stepId: "read",
            }),
          );
          assert.equal(read().history.run, null);
          assert.equal(read().history.receipt, null);
          assert.equal(all(read().view, RunInspector).length, 0);
          if (outlineOnly)
            assert.deepEqual(read().history.withheldRun, outline);
          else assert.equal(read().history.unavailableRun, run.id);
        },
        workspace((path) => {
          if (path === "/api/runs/" + run.id && ++reads > 1)
            return refusedRun(outlineOnly ? 403 : 404);
          if (path.endsWith("/outline")) return Response.json(outline);
        }),
      );
    },
  );
}

test("opening an older workflow keeps loaded drafts and the cursor while establishing the edit baseline", async () => {
  const saved = new Map();
  globalThis.sessionStorage = {
    getItem: (key) => saved.get(key) ?? null,
    setItem: (key, value) => saved.set(key, value),
    removeItem: (key) => saved.delete(key),
  };
  try {
    await exercise(
      useStudioWorkspace,
      async (read) => {
        const names = () => read().contract.workflows.map((row) => row.spec.id);
        await act(async () => read().contract.moreSavedWorkflows());
        await act(async () =>
          read().contract.openWorkflow(read().contract.workflows[2]),
        );
        assert.deepEqual(names(), [
          "service-brief",
          "private",
          "older",
          "neighbor",
        ]);
        assert.equal(read().contract.extendedSavedWorkflows, true);
        await act(async () => read().contract.moreSavedWorkflows());
        assert.deepEqual(names(), [
          "service-brief",
          "private",
          "older",
          "neighbor",
          "oldest",
        ]);
        await act(async () =>
          read().contract.openWorkflow(read().contract.workflows[3]),
        );
        await act(async () =>
          read().contract.edit((spec) => {
            spec.name = "Edited";
          }),
        );
        const { edits } = JSON.parse(
          saved.get("workflow-studio.draft-edits.v1"),
        );
        assert.equal(edits.id, "neighbor");
        assert.deepEqual(edits.changes.changed, { name: "Edited" });
        await act(async () => read().header.save());
        assert.deepEqual(names(), ["neighbor"]);
        assert.equal(read().contract.moreSavedWorkflows, undefined);
      },
      workspace((path) => {
        if (path.endsWith("&cursor=older"))
          return Response.json(
            page([draft("older"), draft("neighbor")], "last"),
          );
        if (path.endsWith("&cursor=last"))
          return Response.json(page([draft("oldest")], "remaining"));
        if (path === "/api/workflows/neighbor")
          return Response.json({ ...draft("neighbor"), revision: 2 });
      }),
    );
  } finally {
    delete globalThis.sessionStorage;
  }
});

const pricingRoot = "/pricing-review/v2";

test("refreshing the pricing inbox waits for the open packet and removes settled decisions", async () => {
  const pending = Promise.withResolvers();
  const runId = "pr2-" + "c".repeat(32);
  const row = {
    id: runId,
    request_id: "SYN-1",
    resubmission: 0,
    route: { label: "Review" },
  };
  const waiting = {
    type: { id: "pricing-review", version: 3 },
    run: { id: runId, status: "in_review" },
    request: row,
    decision_eligibility: "eligible",
    digest: "a".repeat(64),
    freshness: { state: "current", changes: [] },
    evidence: { synthetic: true },
    route: row.route,
    checks: [],
    notes: [],
    attachments: [],
  };
  let packetReads = 0;
  let listReads = 0;
  const props = {
    runId,
    canReview: true,
    busy: "",
    api: async (path) => {
      if (path === pricingRoot + "/inbox?limit=50")
        return page(++listReads === 1 ? [row] : []);
      assert.equal(path, pricingRoot + "/runs/" + runId + "/packet");
      return ++packetReads === 1 ? waiting : pending.promise;
    },
  };
  await exercise(
    () => {
      const view = PricingV2Inbox(props);
      const packet = PricingV2Packet(all(view, PricingV2Packet)[0]);
      return { view, packet };
    },
    async (read) => {
      const actions = () => all(read().packet, Button);
      await act(async () =>
        all(read().packet, "textarea")[0].onChange({
          target: { value: "Check this" },
        }),
      );
      assert.deepEqual(
        actions().map((item) => item.disabled),
        [false, false],
      );
      await act(async () => all(read().view, Button)[0].onClick());
      assert.equal(listReads, 2);
      assert.equal(packetReads, 2);
      assert.deepEqual(
        actions().map((item) => item.disabled),
        [true, true],
      );
      await act(async () =>
        pending.resolve({ ...waiting, run: { id: runId, status: "approved" } }),
      );
      assert.equal(actions().length, 0);
    },
  );
});

test("refresh and acknowledgement reverify an older pricing choice even when its release changes", async () => {
  const pending = Promise.withResolvers();
  const newer = {
    workflow_id: "newer",
    name: "Newer",
    release_id: "rel_" + "a".repeat(24),
  };
  const older = {
    workflow_id: "older",
    name: "Older",
    release_id: "rel_" + "b".repeat(24),
  };
  const changed = { ...older, release_id: "rel_" + "c".repeat(24) };
  const type = {
    pin: {
      id: "pricing-review",
      version: 2,
      digest:
        "d0da76ee6b9b9cf08e1457ceaeb9f22d62a14731ad6df15c2c49983a930649d5",
    },
    definition: {
      id: "pricing-review",
      version: 2,
      capabilities: {
        schema_version: 1,
        admission_mode: "pricing",
        result_projection: "pricing-approved-v1",
        result_digest:
          "22a732a90e32f2d507e53aae7e3fc9b898c69670c72c5bb1b60958dfc1f30f92",
      },
    },
    cases: Array.from({ length: 6 }, (_, index) => ({
      name: "case-" + index,
      form: { request_id: "SYN-" + index },
    })),
  };
  let filtered = 0;
  let latest = null;
  const api = async (path) => {
    if (path === pricingRoot + "/requests?limit=50") return page([]);
    if (path === pricingRoot + "/workflows?limit=50")
      return page([newer], "older");
    if (path === pricingRoot + "/workflows?limit=50&cursor=older")
      return page([older]);
    if (path === pricingRoot + "/workflows?workflow_id=older&limit=50") {
      if (++filtered === 1) return pending.promise;
      return page(filtered === 2 ? [changed] : []);
    }
    const row = [newer, older, changed].find(
      (item) => path === "/releases/" + item.release_id + "/contract",
    );
    assert.ok(row, path);
    return {
      release: {
        id: row.release_id,
        workflow_id: row.workflow_id,
        digest: "e".repeat(64),
        material: {
          spec: { certified_type: type.pin },
          certified_type: type.definition,
        },
      },
    };
  };
  api.pricingRequests = {
    snapshot: () => latest,
    subscribe: () => () => {},
    check: async () => ({ warning: "No status available." }),
  };
  await exercise(
    () => {
      const [panel] = PricingV2Requests({
        api,
        type,
        canSubmit: true,
        busy: "",
      }).props.children;
      return panel.type(panel.props);
    },
    async (read, render) => {
      const form = () => all(read(), PricingRequestForm)[0];
      const refresh = () => act(async () => all(read(), Button)[0].onClick());
      await act(async () => more(read())());
      await act(async () => form().select("older"));
      assert.equal(form().selected.release_id, older.release_id);
      await refresh();
      assert.equal(filtered, 1);
      assert.equal(form().selected, null);
      await act(async () => pending.resolve(page([changed])));
      assert.equal(form().selected.release_id, changed.release_id);
      assert.deepEqual(form().choices, [newer, changed]);
      latest = { reference: "adm-" + "d".repeat(32) };
      await render();
      assert.equal(filtered, 2);
      assert.equal(form().selected.release_id, changed.release_id);
      await refresh();
      assert.equal(form().selected, null);
      assert.deepEqual(form().choices, [newer]);
      assert.match(
        all(read(), "p").find((item) => item.role === "alert").children,
        /no longer active/,
      );
    },
  );
});

for (const version of [2, 3]) {
  test(`a refreshed legacy v2 packet can become v3 only on a frozen v3 run (v${version})`, async () => {
    const runId = "pr2-" + "d".repeat(32);
    let refreshes = 0;
    const requests = [];
    const api = async (path) => {
      const root = pricingRoot + "/runs/" + runId;
      requests.push(path);
      if (path === root)
        return { id: runId, type_id: "pricing-review", version, resubmission: 0 };
      assert.equal(path, root + "/packet");
      return {
        type: { id: "pricing-review", version: refreshes ? 3 : 2 },
        run: { id: runId, status: "in_review" },
        request: { request_id: "SYN-1", resubmission: 0 },
        decision_eligibility: "eligible",
        digest: (refreshes ? "b" : "a").repeat(64),
        freshness: { state: refreshes ? "current" : "reading_again", changes: [] },
        evidence: { synthetic: true },
        route: { label: "Review" },
        checks: [],
        notes: [],
        attachments: [],
      };
    };
    await exercise(
      () => PricingV2Packet({ api, runId, refreshes, canReview: true, busy: "" }),
      async (read, render) => {
        assert.equal(requests.length, 1);
        refreshes++;
        await render();
        assert.equal(requests.length, 3);
        assert.equal(all(read(), "textarea").length, version === 3 ? 1 : 0);
      },
    );
  });
}
