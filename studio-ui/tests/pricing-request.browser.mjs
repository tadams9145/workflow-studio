import assert from "node:assert/strict";
import {
  browserTest,
  origin,
  workflowId,
  releaseId,
  runId,
  reviewId,
  packetFor,
  runFor,
  returnReason,
} from "./pricing-request-fixtures.mjs";

await browserTest(async (newPage) => {
  const decisions = new Map();
  const submissions = [];
  const registrations = [];
  let sequence = 0;
  let sourceFresh = false;
  const respond = (request, path) => {
    if (path === "/api/pricing-review/example-input") {
      const fixture = packetFor(++sequence);
      const requestBody = request.postDataJSON();
      assert.equal(requestBody.requested, sequence === 1 ? "120.00" : "105.00");
      assert.equal(
        requestBody.opa_status,
        sequence === 1 ? "none" : "in_flight",
      );
      return {
        json: {
          dossier: { acr_id: fixture.packet.fields.acr_id },
          generation: 1,
        },
      };
    }
    if (path.startsWith("/api/finance/cases/") && request.method() === "PUT") {
      const body = request.postDataJSON();
      registrations.push(body);
      assert.equal(path, `/api/finance/cases/${body.dossier.acr_id}`);
      assert.equal(body.expected_generation, 0);
      return { json: { generation: 1 } };
    }
    if (path === "/api/submissions") {
      const body = request.postDataJSON();
      submissions.push(body);
      assert.equal(body.release_id, releaseId);
      assert.equal(body.inputs.generation, 1);
      if (submissions.length === 1)
        return { status: 503, json: { code: "service_unavailable" } };
      return { status: 202, json: runFor(sequence) };
    }
    if (path === "/api/reviews") {
      return {
        json: Array.from({ length: sequence }, (_, index) =>
          packetFor(index + 1, decisions.get(index + 1)),
        ),
      };
    }
    for (const n of [1, 2]) {
      if (path === `/api/finance/cases/ACR-830${n}` && request.method() === "GET") {
        return { json: { acr_id: `ACR-830${n}`, generation: 1, source_fresh: sourceFresh,
          current_run: {run_id: runId(n), generation: 1}, current_disposition: null, history: [] } };
      }
      if (path === `/api/runs/${runId(n)}`)
        return { json: runFor(n, decisions.get(n)) };
      if (path === `/api/reviews/${reviewId(n)}`)
        return { json: packetFor(n, decisions.get(n)) };
      if (path === `/api/reviews/${reviewId(n)}/decisions`) {
        const body = request.postDataJSON();
        assert.equal(body.decision, n === 1 ? "approve" : "reject");
        const status = body.decision === "approve" ? "approved" : "rejected";
        decisions.set(n, status);
        return { json: packetFor(n, status) };
      }
    }
    return undefined;
  };

  const requester = await newPage("requester", ["read", "submit"], respond);
  await requester.page.goto(`${origin}/#/workflows/${workflowId}`);
  const form = requester.page.getByRole("region", {
    name: "Pricing request",
    exact: true,
  });
  await form.getByRole("button", { name: "Submit pricing request" }).click();
  await form
    .getByRole("alert")
    .filter({ hasText: "acknowledgement" })
    .waitFor();
  // BU-13: the pricing form follows the typed forms' rules. The request with no answer is kept
  // with its keys across a reload, comes back with only the same request offered, and its
  // retry registers no second case.
  requester.page.once("dialog", (dialog) => void dialog.accept());
  await requester.page.reload();
  await form
    .getByText(
      "This request was sent before the page was reloaded, and its answer was not seen. Retry the same request to recover its status, or check Run history.",
    )
    .waitFor();
  assert.equal(await form.getByLabel("Requested price (USD)").isDisabled(), true);
  assert.equal(
    await form.getByRole("button", { name: "Submit pricing request" }).count(),
    0,
  );
  await form.getByRole("button", { name: "Stop waiting for this request" }).waitFor();
  await form.getByRole("button", { name: "Retry same request" }).click();
  await form.getByRole("heading", { name: "Awaiting review" }).waitFor();
  assert.deepEqual(submissions[0], submissions[1]);
  assert.equal(registrations.length, 1);
  assert.equal(
    await requester.page.evaluate(() =>
      sessionStorage.getItem("workflow-studio.unanswered-requests.v1"),
    ),
    null,
  );

  const readonly = await newPage("requester", ["read", "submit"], respond);
  await readonly.page.goto(`${origin}/#/reviews/${reviewId(1)}`);
  const readPacket = readonly.page.getByRole("article", {
    name: "Selected review packet",
  });
  await readPacket.getByText("AI draft", { exact: true }).waitFor();
  assert.equal(
    await readPacket
      .getByRole("button", { name: "Return", exact: true })
      .count(),
    0,
  );
  assert.equal(
    await readPacket.getByRole("button", { name: "Approve packet" }).count(),
    0,
  );

  const reviewer = await newPage("reviewer", ["read", "review"], respond);
  await reviewer.page.goto(`${origin}/#/reviews/${reviewId(1)}`);
  const active = reviewer.page.getByRole("article", {
    name: "Selected review packet",
  });
  await active.getByText("The case source is stale or incomplete.", { exact: false }).waitFor({timeout: 4000});
  assert.equal(await active.getByRole("button", { name: "Approve packet" }).isDisabled(), true);
  sourceFresh = true;
  await reviewer.page.reload();
  await active.getByText("Meets both references", { exact: false }).waitFor();
  await active.getByText("AI draft", { exact: true }).waitFor();
  await active
    .getByLabel("Decision reason")
    .fill("The proposal meets the references.");
  await active.getByRole("button", { name: "Approve packet" }).click();
  await active.getByRole("heading", { name: "Approval recorded" }).waitFor();
  await form.getByRole("button", { name: "Refresh status" }).click();
  await form.getByRole("heading", { name: "Approved", exact: true }).waitFor();

  await form.getByRole("button", { name: "Start a new request" }).click();
  await form.getByLabel("Requested price (USD)").fill("105.00");
  await form.getByLabel("OPA status").selectOption("in_flight");
  await form.getByRole("button", { name: "Submit pricing request" }).click();
  await form.getByRole("heading", { name: "Awaiting review" }).waitFor();
  assert.notEqual(
    registrations[0].dossier.acr_id,
    registrations[1].dossier.acr_id,
  );
  assert.notEqual(registrations[0].request_key, registrations[1].request_key);
  assert.notEqual(
    submissions[1].idempotency_key,
    submissions[2].idempotency_key,
  );

  await reviewer.page.goto(`${origin}/#/reviews/${reviewId(2)}`);
  await active.getByLabel("Decision reason").fill(returnReason);
  await active.getByRole("button", { name: "Return", exact: true }).click();
  await active.getByRole("heading", { name: "Return recorded" }).waitFor();
  await form.getByRole("button", { name: "Refresh status" }).click();
  await form.getByRole("heading", { name: "Returned", exact: true }).waitFor();
  await form.getByText(returnReason, { exact: false }).waitFor();
  assert.deepEqual(
    [...requester.errors, ...reviewer.errors, ...readonly.errors],
    [],
  );
});
