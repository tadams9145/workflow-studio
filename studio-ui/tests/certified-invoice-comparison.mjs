// Extra journeys in the certified-type suite. Use its real API and isolated
// browser contexts. No answers are replaced, including decisions or evidence.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { join } from "node:path";

function checked(response, status, action) {
  assert.equal(
    response.status,
    status,
    `${action} returned ${response.status} (${response.body?.code})`,
  );
  return response.body;
}

async function fixture(
  { signIn, studio, origin, answers, answered, shots },
  run,
) {
  const pages = [];
  async function open(role, path) {
    const page = await signIn(role);
    pages.push(page);
    await page.goto(`${origin}/#/${path}`);
    return page;
  }
  const api = async (role, method, path, body, status = 200) =>
    checked(
      await studio(role, method, path, JSON.stringify(body)),
      status,
      path,
    );
  async function act(control, path, status = 200, method = "POST") {
    // A keyboard press has no built-in wait for a disabled button to be ready.
    await control.click({ trial: true });
    const from = answers.length;
    await control.press("Enter");
    try {
      const response = await answered(
        (item) => item.path === path && item.method === method,
        from,
        path.endsWith("/compare") ? 120000 : 60000,
      );
      return checked(response, status, path);
    } catch (error) {
      throw new Error(`${method} ${path}: ${error.message}`, { cause: error });
    }
  }
  async function capture(scope, label) {
    if (process.env.STUDIO_SHOTS)
      await scope.screenshot({
        path: join(shots, `${label}.png`),
        animations: "disabled",
      });
  }
  try {
    await run({ open, api, act, capture });
  } finally {
    await Promise.all(pages.map((page) => page.context().close()));
  }
}

const invoice = "invoice-browser";
const invoiceLabel = "Synthetic invoice discrepancy review";
const expected = {
  exact: "exact_match",
  "upper-limit": "within_tolerance",
  "lower-limit": "within_tolerance",
  "above-limit": "price_variance",
  "below-limit": "price_variance",
  "over-order": "excess_quantity",
  "over-receipt": "excess_quantity",
  "missing-receipt": "missing_receipt",
  "second-department": "exact_match",
  "inside-limit": "within_tolerance",
};
function verifyExamples(results) {
  assert.equal(results.length, Object.keys(expected).length);
  assert.deepEqual(
    Object.fromEntries(results.map((row) => [row.name, row.observed.finding])),
    expected,
  );
  for (const row of results) {
    const approved = ["exact_match", "within_tolerance"].includes(
      expected[row.name],
    );
    assert.equal(row.passed, true);
    assert.equal(row.actual_outcome, approved ? "approved" : "returned");
    assert.equal(
      row.observed.route,
      approved ? "standard_review" : "return_to_preparer",
    );
  }
}

export async function checkInvoiceReview(harness) {
  const { button } = harness;
  return fixture(harness, async ({ open, api, act, capture }) => {
    const analyst = await open("analyst", "workflows/ticket-broken");
    await button(analyst, "New workflow").click();
    const dialog = analyst.getByRole("dialog", { name: "New workflow" });
    await dialog.getByRole("radio", { name: invoiceLabel }).check();
    const name = "Synthetic invoice desk";
    await dialog.getByRole("textbox", { name: "Workflow name" }).fill(name);
    await dialog.getByRole("textbox", { name: "Workflow ID" }).fill(invoice);
    const draft = await act(
      button(dialog, "Create draft"),
      "/api/workflow-types/invoice-discrepancy/workflows",
      201,
    );
    assert.equal(draft.authoring_surface, "canvas");
    const source = new URL(
      "../../packages/workflow-studio-sdk/src/workflow_studio_sdk/templates/invoice-discrepancy/workflow.bundle.json",
      import.meta.url,
    );
    const starter = JSON.parse(await readFile(source, "utf8")).content.workflow;
    assert.deepEqual(draft.spec, { ...starter, id: invoice, name });
    await analyst.waitForURL(/#\/workflows\/invoice-browser$/);
    const list = analyst.getByRole("list", { name: `${invoiceLabel} blocks` });
    await list.waitFor();
    assert.deepEqual(
      await list.getByRole("heading", { level: 4 }).allInnerTexts(),
      starter.nodes.map((node) => node.label),
    );

    const workflow = `/api/workflows/${invoice}`;
    const cases = analyst.getByRole("region", { name: "Example cases" });
    const tested = await act(
      button(cases, "Run cases"),
      `${workflow}/cases/test`,
    );
    verifyExamples(tested.run.results);
    const results = cases.getByRole("region", { name: "Case results" });
    await results
      .getByRole("row", { name: /missing-receipt/ })
      .getByText("Passed")
      .waitFor();
    assert.equal(
      await results.getByText("Passed", { exact: true }).count(),
      10,
    );
    await capture(results, "invoice-cases");
    await button(cases, "Trace missing-receipt").press("Enter");
    await analyst.getByText("Simulated case · missing-receipt").waitFor();
    const match = analyst.locator('[aria-controls="type-row-match"]');
    await match.press("Enter");
    await list.locator('[data-role="match"][data-highlighted=true]').waitFor();
    await analyst.locator('.trace-selected [data-block-id="match"]').waitFor();
    await button(analyst, "Clear trace").press("Enter");
    const submit = button(cases, "Submit for activation");
    assert.ok(await submit.isDisabled());
    const confirmed = await act(
      button(cases, "I have read the summary and it does what I meant"),
      `${workflow}/cases/confirm`,
    );
    assert.equal(
      confirmed.confirmation.results_digest,
      tested.run.results_digest,
    );
    assert.equal(confirmed.confirmation.summary_digest, tested.summary.digest);
    await cases.getByText("Ready to submit for activation.").waitFor();
    const release = await act(submit, `${workflow}/publish`);
    assert.equal(release.workflow_id, invoice);
    assert.equal(release.version, 1);
    const base = `/api/releases/${release.id}`;
    const frozen = await api("release-owner", "GET", `${base}/evidence`);
    assert.equal(frozen.release_digest, release.digest);
    assert.deepEqual(frozen.run, tested.run);
    assert.deepEqual(frozen.confirmation, confirmed.confirmation);
    const owner = await open("release-owner", `workflows/${invoice}`);
    const panel = owner.locator("#pricing-release-title").locator("..");
    await panel
      .getByText(
        /^Evidence recorded at .* for draft revision 1\. Summary confirmed by analyst at /,
      )
      .waitFor();
    assert.equal(
      await panel
        .getByRole("region", { name: "Case results" })
        .getByText("Passed", { exact: true })
        .count(),
      10,
    );
    await act(button(panel, "Activate"), `${base}/activate`);
    await panel.getByText("Active", { exact: true }).first().waitFor();
    const history = await act(
      button(panel, "Show activation replays"),
      `${base}/activation-replays`,
      200,
      "GET",
    );
    assert.equal(history.release_digest, release.digest);
    assert.equal(history.receipts.length, 1);
    const replay = history.receipts[0];
    assert.equal(replay.ran_by, "release-owner");
    assert.equal(replay.cases_digest, frozen.run.cases_digest);
    verifyExamples(replay.results);
    const replays = panel.getByRole("region", {
      name: "Synthetic activation replays",
    });
    await replays
      .getByText(/^Replay 1 · 10 of 10 passed · release-owner/)
      .press("Enter");
    await replays.getByText("missing-receipt", { exact: true }).waitFor();
    await capture(replays, "invoice-activation");
    assert.deepEqual(
      await api("release-owner", "GET", `${base}/evidence`),
      frozen,
    );

    for (const role of ["requester", "reviewer"]) {
      const grant = await api(
        "release-owner",
        "PUT",
        `/api/access/scope-grants/invoice-discrepancy/${role}`,
        { values: ["OPS"] },
      );
      assert.equal(grant.scope, "department");
    }
    const requestPath = `${base}/requests`;
    const submitRecord = (id, key, status) =>
      api(
        "requester",
        "POST",
        requestPath,
        { form: { invoice_id: id }, idempotency_key: key },
        status,
      );
    const hidden = await submitRecord(
      "INV-108",
      "browser-other-department",
      404,
    );
    assert.deepEqual(
      await submitRecord("INV-404", "browser-record-missing", 404),
      hidden,
    );
    for (const [id, approve, finding] of [
      ["INV-101", true, "within_tolerance"],
      ["INV-107", false, "missing_receipt"],
    ]) {
      const requester = await open("requester", `workflows/${invoice}`);
      const form = requester.getByRole("region", {
        name: `${invoiceLabel} request`,
      });
      await form
        .getByRole("textbox", { name: "Synthetic invoice ID" })
        .fill(id);
      const admitted = await act(
        button(form, "Submit invoice discrepancy review request"),
        requestPath,
        202,
      );
      const runPath = `/api/runs/${admitted.id}`;
      const waiting = await api("requester", "GET", runPath);
      assert.equal(waiting.status, "awaiting_review");
      assert.equal(waiting.result, null);
      const review = waiting.approval.review_id;
      const reviewer = await open("reviewer", `reviews/${review}`);
      const packet = reviewer.getByRole("article", {
        name: "Selected review packet",
      });
      await packet.getByText(id, { exact: true }).first().waitFor();
      await packet.getByText(finding, { exact: true }).first().waitFor();
      const reason = "Checked the synthetic invoice, order and receipt.";
      await packet.getByLabel("Decision reason").fill(reason);
      const decided = await act(
        button(packet, approve ? "Approve packet" : "Return packet"),
        `/api/reviews/${review}/decisions`,
      );
      assert.equal(decided.decision.reviewer, "reviewer");
      assert.equal(decided.packet.submitter, "requester");
      await reviewer
        .getByText(approve ? "Approval recorded" : "Return recorded")
        .first()
        .waitFor();
      const final = await api("requester", "GET", runPath);
      assert.equal(final.status, approve ? "completed" : "rejected");
      await requester.goto(`${harness.origin}/#/runs/${admitted.id}`);
      const details = requester.getByRole("region", {
        name: `${invoiceLabel} step history`,
      });
      await details.getByText(reason).waitFor();
      if (approve) {
        assert.deepEqual(final.result.fields, {
          invoice_id: "INV-101",
          department: "OPS",
          po_id: "PO-21",
          receipt_id: "RC-71",
          invoice_units: 10,
          ordered_units: 10,
          received_units: 10,
          receipt_present: true,
          invoice_unit_cents: 1005,
          po_unit_cents: 1000,
          finding,
          route: "standard_review",
        });
        const saved = details.getByRole("region", { name: "Saved result" });
        await saved.getByText(finding, { exact: true }).waitFor();
        await capture(saved, "invoice-approved");
      } else {
        assert.equal(final.result, null);
        assert.equal(
          await details.getByRole("region", { name: "Saved result" }).count(),
          0,
        );
        await capture(details, "invoice-returned");
      }
      const refused = await submitRecord(id, `browser-duplicate-${id}`, 409);
      assert.equal(refused.code, "idempotency_conflict");
    }
    console.log(
      "Invoice review verified 10 cases at submission and activation, OPS isolation, duplicate refusals, 12 approved fields and no result on return.",
    );
  });
}

export async function checkPricingComparison(harness) {
  const { button } = harness;
  return fixture(harness, async ({ open, api, act, capture }) => {
    // Establish the prior release with the same synthetic case API as Builder.
    const id = "browser-pricing-compare";
    const path = `/api/workflows/${id}`;
    const create = {
      id,
      name: "Synthetic pricing comparison",
      optional: ["extract"],
    };
    await api(
      "analyst",
      "POST",
      "/api/workflow-types/pricing-review/workflows?version=2",
      create,
      201,
    );
    const examples = await api("analyst", "GET", `${path}/cases?revision=1`);
    const tested = await api("analyst", "POST", `${path}/cases/test`, {
      revision: 1,
      cases: examples.cases.slice(0, 3),
    });
    assert.ok(tested.can_confirm);
    await api("analyst", "POST", `${path}/cases/confirm`, {
      revision: 1,
      results_digest: tested.run.results_digest,
      summary_digest: tested.summary.digest,
    });
    const release = await api("analyst", "POST", `${path}/publish`, {
      revision: 1,
    });
    const base = `/api/releases/${release.id}`;
    await api("release-owner", "POST", `${base}/activate`, {});
    const frozen = await api("release-owner", "GET", `${base}/evidence`);
    const history = await api(
      "release-owner",
      "GET",
      `${base}/activation-replays`,
    );
    const page = await open("analyst", `workflows/${id}`);
    const summary = page.locator("#type-row-summarise");
    await summary
      .getByRole("button", { name: /^Add Summarise the findings/ })
      .press("Enter");
    const draft = await act(
      button(page, "Save draft"),
      `/api/logic/workflows/${id}`,
      200,
      "PUT",
    );
    assert.equal(draft.revision, 2);
    const cases = page.getByRole("region", { name: "Example cases" });
    const view = cases.getByRole("region", { name: "Compare draft examples" });
    const compare = () =>
      act(button(view, "Compare with active"), `${path}/cases/compare`);
    const report = await compare();
    assert.equal(report.active_release_id, release.id);
    assert.equal(report.active_digest, release.digest);
    assert.equal(report.revision, 2);
    assert.equal(report.mode, "synthetic/offline");
    assert.equal(report.cases.length, 3);
    for (const row of report.cases) {
      assert.equal(row.comparable, true);
      assert.equal(row.first_difference, "summarise");
      assert.deepEqual(row.changes, ["steps"]);
      assert.deepEqual(row.active.business, row.draft.business);
      assert.match(row.active.source_digest, /^[a-f0-9]{64}$/);
      assert.equal(row.active.source_digest, row.draft.source_digest);
    }
    await view
      .getByRole("heading", { name: "Active version 1 and draft revision 2" })
      .waitFor();
    await view
      .getByRole("button", { name: /below-minimum-senior/ })
      .press("Enter");
    await page
      .getByText("Simulated comparison · below-minimum-senior")
      .waitFor();
    await view.getByText(/First differing step · summarise/).waitFor();
    await button(view, "Go to the first differing block").press("Enter");
    await page
      .locator("#type-row-summarise:focus[data-first-difference=true]")
      .waitFor();
    await page
      .locator('.trace-selected.trace-difference [data-block-id="summarise"]')
      .waitFor();
    await capture(page.locator(".type-picture"), "comparison-summary");
    const submit = button(cases, "Submit for activation");
    assert.ok(await submit.isDisabled());
    const first = cases.getByRole("group", { name: "Case 1", exact: true });
    const expectedRoute = first.getByRole("combobox", {
      name: "Expected recommended route",
    });
    await expectedRoute.press("Enter");
    await page
      .getByRole("option", { name: "Senior review", exact: true })
      .press("Enter");
    await view
      .getByRole("heading", { name: "Active version 1 and draft revision 2" })
      .waitFor({ state: "detached" });
    const changed = await compare();
    const row = changed.cases.find((item) => item.name === "eligible-standard");
    assert.ok(
      row.expectation_changed &&
        row.draft.passed_submitted &&
        !row.draft.passed_draft,
    );
    await view
      .getByRole("button", {
        name: /eligible-standard.*Expectations changed.*Fails draft expectations/,
      })
      .waitFor();
    await capture(view, "comparison-expectation");
    assert.ok(await submit.isDisabled());
    const untouched = await api("analyst", "GET", `${path}/cases?revision=2`);
    assert.equal(untouched.run, null);
    assert.equal(untouched.confirmation, null);
    assert.deepEqual(
      await api("release-owner", "GET", `${base}/evidence`),
      frozen,
    );
    assert.deepEqual(
      await api("release-owner", "GET", `${base}/activation-replays`),
      history,
    );
    console.log(
      "Three pricing cases identified the summary step, keyboard focus reached the highlighted row, edited expectations were separate, and submission and activation evidence were unchanged.",
    );
  });
}
