import assert from "node:assert/strict";
import {
  browserTest,
  packetFor,
  runFor,
  workflowId,
} from "./pricing-request-fixtures.mjs";

const previewOrigin = process.env.STUDIO_PAGING_ORIGIN;
const origin = previewOrigin ?? "http://127.0.0.1:8807";
const id = (prefix, number) => prefix + number.toString(16).padStart(24, "0");
const runs = Array.from({ length: 56 }, (_, index) => ({
  id: id("run_", index + 1),
  workflow_name: `Synthetic run ${index + 1}`,
  version: 1,
  status: index < 4 ? "blocked" : "completed",
  created_at: "2026-12-03T12:00:00Z",
}));
const reviews = Array.from({ length: 56 }, (_, index) => {
  const fixture = packetFor(1, index < 4 ? "rejected" : "pending");
  return {
    ...fixture,
    packet: {
      ...fixture.packet,
      id: id("rev_", index + 1),
      run_id: runs[index].id,
      workflow_id: "synthetic-review",
    },
  };
});
const continuation = "opaque_/+==?&";
const reads = [];
const pageResponse = (request, kind, items) => {
  const query = new URL(request.url()).searchParams;
  const status = query.get("status");
  const cursor = query.get("cursor");
  reads.push({ kind, status, cursor, limit: query.get("limit") });
  const list = status ? items.filter((item) => item.status === status) : items;
  if (cursor) {
    assert.equal(cursor, continuation);
    // The overlapping item simulates an entry already loaded by the browser.
    return { json: { items: list.slice(49), next_cursor: null } };
  }
  return {
    json: {
      items: list.slice(0, 50),
      next_cursor: list.length > 50 ? continuation : null,
    },
  };
};
const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const last = (scope, value) => scope.getByText(value, { exact: true });

await browserTest(
  async (newPage) => {
    let legacy = false;
    const response = (request, path) => {
      if (path === "/api/runs")
        return legacy ? { json: runs } : pageResponse(request, "runs", runs);
      if (path === "/api/reviews")
        return pageResponse(request, "reviews", reviews);
      if (path === "/api/pricing-review/example-input") {
        return { json: { dossier: { acr_id: "ACR-8301" }, generation: 1 } };
      }
      if (path === "/api/finance/cases/ACR-8301" && request.method() === "PUT")
        return { json: { generation: 1 } };
    };
    const { page, errors } = await newPage(
      "requester",
      ["read", "submit"],
      response,
    );
    const nav = page.getByRole("navigation", { name: "Workspace views" });

    await page.goto(`${origin}/#/runs`);
    const history = page.getByRole("region", {
      name: "Run history",
      exact: true,
    });
    await last(history, "Synthetic run 50").waitFor();
    assert.equal(await last(history, "Synthetic run 56").count(), 0);
    await button(history, "Load more").click();
    await last(history, "Synthetic run 56").waitFor();
    assert.equal(await last(history, "Synthetic run 50").count(), 1);
    assert.equal(await button(history, "Load more").count(), 0);
    await history.getByRole("combobox", { name: "Run status" }).click();
    await page.getByRole("option", { name: "Blocked", exact: true }).click();
    await last(history, "Synthetic run 4").waitFor();
    assert.equal(await last(history, "Synthetic run 50").count(), 0);
    assert.deepEqual(
      reads.filter((r) => r.kind === "runs"),
      [
        { kind: "runs", status: null, cursor: null, limit: "50" },
        { kind: "runs", status: null, cursor: null, limit: "50" },
        { kind: "runs", status: null, cursor: continuation, limit: "50" },
        { kind: "runs", status: "blocked", cursor: null, limit: "50" },
      ],
    );

    await button(nav, "Review inbox").click();
    const inbox = page.getByRole("region", {
      name: "Review inbox",
      exact: true,
    });
    const packets = inbox.getByRole("navigation", { name: "Review packets" });
    await last(packets, reviews[49].packet.id).waitFor();
    await button(packets, "Load more").click();
    await last(packets, reviews[55].packet.id).waitFor();
    assert.equal(await last(packets, reviews[49].packet.id).count(), 1);
    await inbox.getByRole("combobox", { name: "Review status" }).click();
    await page.getByRole("option", { name: "Returned", exact: true }).click();
    await packets.getByText("Returned", { exact: true }).first().waitFor();
    assert.equal(await last(packets, reviews[55].packet.id).count(), 0);
    assert.deepEqual(
      reads.filter((r) => r.kind === "reviews"),
      [
        { kind: "reviews", status: null, cursor: null, limit: "50" },
        { kind: "reviews", status: null, cursor: continuation, limit: "50" },
        { kind: "reviews", status: "rejected", cursor: null, limit: "50" },
      ],
    );
    await button(nav, "Run history").click();
    // Entering history again drops its former filter and continuation.
    await last(history, "Synthetic run 50").waitFor();
    assert.equal(await last(history, "Synthetic run 56").count(), 0);
    legacy = true;
    await button(history, "Refresh").click();
    await last(history, "Synthetic run 56").waitFor();
    assert.equal(await button(history, "Load more").count(), 0);

    const submits = [];
    await page.route("**/api/submissions", (route) => {
      submits.push({ body: route.request().postData(), at: Date.now() });
      if (submits.length === 1)
        return route.fulfill({
          status: 503,
          json: { code: "not_writer", retry_after_seconds: 1 },
        });
      if (submits.length === 3) return route.abort("failed");
      return route.fulfill({ status: 202, json: runFor(1) });
    });
    await page.goto(`${origin}/#/workflows/${workflowId}`);
    const form = page.getByRole("region", {
      name: "Pricing request",
      exact: true,
    });
    await button(form, "Submit pricing request").click();
    await form.getByRole("heading", { name: "Awaiting review" }).waitFor();
    assert.equal(submits.length, 2);
    assert.equal(submits[1].body, submits[0].body);
    assert.ok(submits[1].at - submits[0].at >= 1000 - 20);
    assert.ok(JSON.parse(submits[0].body).idempotency_key);

    await button(form, "Start a new request").click();
    await button(form, "Submit pricing request").click();
    await form
      .getByRole("alert")
      .filter({ hasText: "acknowledgement" })
      .waitFor();
    assert.equal(submits.length, 3);
    await button(form, "Retry same request").click();
    await form.getByRole("heading", { name: "Awaiting review" }).waitFor();
    assert.equal(submits.length, 4);
    assert.equal(submits[3].body, submits[2].body);
    assert.deepEqual(errors, []);
    await page.context().close();
  },
  { serverOrigin: origin, serveAssets: !!previewOrigin },
);

console.log(
  "PASS workspace list paging, explicit standby retry, and keyed recovery after a transport failure",
);
