// A pricing request whose acknowledgement was lost is kept while the requester visits another
// view, and is retried exactly; a second person signing in on the same page does not see it.
// Every answer is hand-written, as in the other pricing request checks.
import assert from "node:assert/strict";
import {
  browserTest,
  origin,
  workflowId,
  packetFor,
  runFor,
  runId,
  reviewId,
} from "./pricing-request-fixtures.mjs";

const lost =
  "The request acknowledgement is unavailable. Retry the same request to recover its status.";

await browserTest(async (newPage) => {
  const submissions = [];
  const registrations = [];
  let sequence = 0;
  // Each page has its own synthetic identity, which the identity switch changes.
  const studio = () => {
    const state = { subject: "requester", failNext: true };
    const respond = (request, path) => {
      if (path === "/api/session")
        return {
          json: {
            csrf: "fixture",
            subject: state.subject,
            team: "lab",
            permissions: ["read", "submit"],
            fixture_sign_in: true,
          },
        };
      if (path === "/api/session/identity") {
        state.subject = "second-requester";
        return { json: { csrf: "fixture-second" } };
      }
      if (path === "/api/pricing-review/example-input") {
        const fixture = packetFor(++sequence);
        return {
          json: { dossier: { acr_id: fixture.packet.fields.acr_id }, generation: 1 },
        };
      }
      if (path.startsWith("/api/finance/cases/") && request.method() === "PUT") {
        registrations.push(request.postDataJSON());
        return { json: { generation: 1 } };
      }
      if (path === "/api/submissions") {
        submissions.push(request.postDataJSON());
        if (state.failNext) {
          state.failNext = false;
          return { status: 503, json: { code: "service_unavailable" } };
        }
        return { status: 202, json: runFor(1) };
      }
      if (path === `/api/runs/${runId(1)}`) return { json: runFor(1) };
      if (path === `/api/reviews/${reviewId(1)}`) return { json: packetFor(1) };
      return undefined;
    };
    return { state, respond };
  };
  const failures = [];
  const part = async (name, run) => {
    try {
      await run();
      console.log(`ok ${name}`);
    } catch (error) {
      failures.push(`${name}: ${error.message.split("\n").slice(0, 4).join(" ")}`);
      console.log(`FAIL ${name}`);
    }
  };
  const goTo = (page, name) =>
    page
      .getByRole("navigation", { name: "Workspace views" })
      .getByRole("button", { name, exact: true })
      .click();
  const formOf = (page) =>
    page.getByRole("region", { name: "Pricing request", exact: true });
  /** Sends one request whose acknowledgement is lost. */
  const loseOne = async (page) => {
    await page.goto(`${origin}/#/workflows/${workflowId}`);
    const form = formOf(page);
    await form.getByLabel("Requested price (USD)").fill("105.00");
    await form.getByLabel("OPA status").selectOption("in_flight");
    await form.getByRole("button", { name: "Submit pricing request" }).click();
    await form.getByRole("alert").filter({ hasText: lost }).waitFor();
    return form;
  };
  const errors = [];

  await part("a lost acknowledgement survives leaving the form and is retried exactly", async () => {
    const desk = studio();
    const { page, errors: seen } = await newPage("requester", ["read", "submit"], desk.respond);
    errors.push(seen);
    await loseOne(page);
    await goTo(page, "Run history");
    await formOf(page).waitFor({ state: "detached" });
    await goTo(page, "Builder");
    const form = formOf(page);
    const retry = form.getByRole("button", { name: "Retry same request" });
    await retry.waitFor();
    assert.equal(await form.getByLabel("Requested price (USD)").inputValue(), "105.00");
    assert.equal(await form.getByLabel("Requested price (USD)").isDisabled(), true);
    assert.equal(await form.getByLabel("OPA status").inputValue(), "in_flight");
    assert.equal(await form.getByLabel("OPA status").isDisabled(), true);
    assert.equal(await form.getByRole("button", { name: "Submit pricing request" }).count(), 0);
    await form.getByRole("alert").filter({ hasText: lost }).waitFor();
    await retry.click();
    await form.getByRole("heading", { name: "Awaiting review" }).waitFor();
    assert.equal(submissions.length, 2);
    assert.deepEqual(submissions[1], submissions[0]);
    assert.equal(submissions[1].idempotency_key, submissions[0].idempotency_key);
    // The case was registered once, and one run was started.
    assert.equal(registrations.length, 1);
  });

  await part("a second person signing in on the same page does not see the held request", async () => {
    const desk = studio();
    const { page, errors: seen } = await newPage("requester", ["read", "submit"], desk.respond);
    errors.push(seen);
    await loseOne(page);
    await page.getByRole("button", { name: "Switch fixture identity" }).click();
    const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
    await dialog.getByLabel("Fixture access code").fill("synthetic-second-requester");
    await dialog.getByRole("button", { name: "Use fixture identity" }).click();
    await dialog.waitFor({ state: "hidden" });
    await page.getByText("second-requester").first().waitFor();
    await page.goto(`${origin}/#/workflows/${workflowId}`);
    const form = formOf(page);
    await form.getByRole("button", { name: "Submit pricing request" }).waitFor();
    assert.equal(await form.getByRole("button", { name: "Retry same request" }).count(), 0);
    assert.equal(await form.getByLabel("Requested price (USD)").inputValue(), "120.00");
    assert.equal(await form.getByLabel("Requested price (USD)").isDisabled(), false);
    assert.equal(await form.getByText(lost).count(), 0);
  });

  assert.deepEqual(errors.flat(), [], "no page errors");
  if (failures.length) {
    console.error(failures.join("\n"));
    process.exit(1);
  }
  console.log("PASS a pricing request whose outcome is unknown is kept for its requester only");
});
