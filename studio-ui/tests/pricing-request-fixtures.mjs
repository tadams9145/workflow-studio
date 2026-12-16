import { fileURLToPath } from "node:url";
import { chromium } from "playwright";
import { draft, responses } from "../../scripts/dx_ui_fixtures.mjs";

export const origin = "http://127.0.0.1:45917";
export const workflowId = "finance-acr-demo-v1";
export const releaseId = `rel_${"4".repeat(24)}`;
export const runId = (sequence) => `run_${String(sequence).repeat(24)}`;
export const reviewId = (sequence) => `rev_${String(sequence).repeat(24)}`;
export const receiptId = (sequence) => `rcp_${String(sequence).repeat(24)}`;
export const digest = "0".repeat(64);
export const time = "2026-12-03T12:00:00Z";
export const marker = "SYNTHETIC-REQUEST-MARKER";
export const returnReason = "Confirm the proposed unit price.";
export const spec = {
  ...draft.spec,
  id: workflowId,
  name: "Pricing change review",
  nodes: [
    {
      id: "opa",
      kind: "condition",
      label: "Is an OPA in flight?",
      binding: { source: "input", field: "dossier" },
    },
    { id: "opa-in-flight", kind: "operation", label: "Check in-flight OPA" },
    { id: "assess", kind: "operation", label: "Evaluate cited changes" },
    { id: "summary", kind: "operation", label: "Draft a request summary" },
    { id: "review", kind: "review", label: "Review the exact proposal" },
    { id: "publish", kind: "publish", label: "Publish the approved proposal" },
  ].map((node, index) => ({
    operation: null,
    bindings: {},
    equals: null,
    position: { x: 60 + index * 250, y: 120 },
    ...node,
  })),
  edges: [
    { source: "opa", target: "opa-in-flight", port: "yes" },
    { source: "opa", target: "assess", port: "no" },
    { source: "opa-in-flight", target: "assess", port: "next" },
    { source: "assess", target: "summary", port: "next" },
    { source: "summary", target: "review", port: "next" },
    { source: "review", target: "publish", port: "approved" },
  ],
};
export const release = {
  id: releaseId,
  workflow_id: workflowId,
  version: 1,
  digest,
  created_at: time,
};

export function packetFor(sequence, status = "pending") {
  const returned = status === "rejected";
  const fields = {
    acr_id: `ACR-830${sequence}`,
    recommendation: returned ? "return" : "continue",
    route: {
      action: returned ? "return" : "route",
      recipient_role: "specialist",
    },
    findings: [
      {
        id: "line-1",
        outcome: returned ? "below_reference" : "passes",
        rule_id: "rule-1",
      },
    ],
    ai_summary: `Review the synthetic request ${marker}.`,
  };
  return {
    packet: {
      schema_version: 1,
      id: reviewId(sequence),
      run_id: runId(sequence),
      workflow_id: workflowId,
      release_id: releaseId,
      release_digest: digest,
      node_id: "review",
      submitter: "requester",
      fields,
      origins: {
        ...Object.fromEntries(
          Object.keys(fields).map((key) => [key, "derived"]),
        ),
        ai_summary: "ai_draft",
      },
      receipt_digests: {},
      created_at: time,
      expires_at: "2099-01-01T00:00:00Z",
      evidence_max_age_seconds: 3600,
    },
    packet_digest: digest,
    status,
    decision:
      status === "pending"
        ? null
        : {
            id: `dec_${String(sequence).repeat(24)}`,
            reviewer: "reviewer",
            role: "reviewer",
            decided_at: time,
            decision: returned ? "reject" : "approve",
            reason: returned
              ? returnReason
              : "The proposal meets the references.",
            packet_digest: digest,
            idempotency_key: "synthetic-decision",
          },
  };
}

export function runFor(sequence, status = "pending") {
  const { packet } = packetFor(sequence, status);
  const { ai_summary: _draft, ...fields } = packet.fields;
  return {
    id: packet.run_id,
    release_id: releaseId,
    release_digest: digest,
    workflow_name: spec.name,
    version: 1,
    status:
      status === "pending"
        ? "awaiting_review"
        : status === "approved"
          ? "completed"
          : "rejected",
    inputs: {
      dossier: {
        acr_id: packet.fields.acr_id,
        revision: 3,
        source_as_of: time,
      },
      generation: 1,
    },
    steps: [],
    receipts: {},
    approval: { review_id: packet.id, packet_digest: digest, status },
    result:
      status === "approved"
        ? { fields, origins: {}, receipt_id: receiptId(5), review: "approved" }
        : null,
    reason: null,
    created_at: time,
    finished_at: status === "pending" ? null : time,
  };
}

export async function browserTest(run, { serverOrigin = origin, serveAssets = false } = {}) {
  const browser = await chromium.launch({
    executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
    args: [
      "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
      "--proxy-server=http://127.0.0.1:1",
      "--proxy-bypass-list=127.0.0.1",
      "--disable-quic",
    ],
  });
  try {
    await run(async (subject, permissions, read, contextOptions = {}) => {
      const context = await browser.newContext({
        viewport: { width: 1440, height: 1000 },
        ...contextOptions,
      });
      const page = await context.newPage();
      const errors = [];
      page.on("pageerror", (error) => errors.push(error.message));
      const fallback = new Map(responses);
      fallback.set("/api/session", {
        ...fallback.get("/api/session"),
        subject,
        permissions,
      });
      fallback.set("/api/workflows", [{ ...draft, spec }]);
      fallback.set(`/api/workflows/${workflowId}`, { ...draft, spec });
      fallback.set("/api/releases", [release]);
      fallback.set(`/api/releases/${releaseId}/governance`, {
        status: "active",
        authors: ["analyst"],
        publisher: "analyst",
        published_at: time,
        changed_by: "release-owner",
        changed_at: time,
      });
      fallback.set("/api/runs", []);
      await page.route("**/*", async (route) => {
        const request = route.request();
        const url = new URL(request.url());
        if (url.origin !== serverOrigin) return route.abort();
        if (!url.pathname.startsWith("/api/")) {
          if (serveAssets) return route.continue();
          const asset = url.pathname === "/" ? "/index.html" : url.pathname;
          return route.fulfill({
            path: fileURLToPath(new URL(`../dist${asset}`, import.meta.url)),
          });
        }
        const response = read(request, url.pathname);
        if (response) return route.fulfill(response);
        const json = fallback.get(url.pathname);
        return route.fulfill(
          json === undefined
            ? { status: 404, json: { code: "unavailable" } }
            : { json },
        );
      });
      return { page, errors };
    });
  } finally {
    await browser.close();
  }
}
