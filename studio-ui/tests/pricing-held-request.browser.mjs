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
        // Each synthetic code names its person; the second requester's names "second".
        const code = request.postDataJSON().access_code;
        state.subject = code.includes("second") ? "second-requester" : "requester";
        return { json: { csrf: `fixture-${state.subject}` } };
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

  /**
   * A page whose submission answers are held until released. Each release answers the held
   * submission with the given status and body.
   */
  const heldSubmissions = async () => {
    const desk = studio();
    const { page, errors: seen } = await newPage("requester", ["read", "submit"], desk.respond);
    errors.push(seen);
    const sent = [];
    let release;
    let arrived;
    const next = () => ({
      arrived: new Promise((resolve) => (arrived = resolve)),
      answer: new Promise((resolve) => (release = resolve)),
    });
    let held = next();
    // Registered on the page, so it answers submissions before the shared fixture does.
    await page.route("**/api/submissions", async (route) => {
      sent.push(route.request().postDataJSON());
      const current = held;
      arrived();
      const answer = await current.answer;
      held = next();
      await route.fulfill(answer).catch(() => undefined);
    });
    return {
      page,
      sent,
      arrived: () => held.arrived,
      release: (answer) => release(answer),
    };
  };
  /** Sends a request, holds its answer, and leaves the form for another view and back. */
  const sendAndReturn = async (desk) => {
    await desk.page.goto(`${origin}/#/workflows/${workflowId}`);
    const form = formOf(desk.page);
    await form.getByLabel("Requested price (USD)").fill("105.00");
    await form.getByLabel("OPA status").selectOption("in_flight");
    const arrived = desk.arrived();
    await form.getByRole("button", { name: "Submit pricing request" }).click();
    await arrived;
    await goTo(desk.page, "Run history");
    await formOf(desk.page).waitFor({ state: "detached" });
    await goTo(desk.page, "Builder");
    const back = formOf(desk.page);
    await back.getByText("Submitting the case for review…").waitFor();
    // While the request is in flight, nothing new can be sent and its values stay as sent.
    assert.equal(await back.getByRole("button", { name: "Submit pricing request" }).count(), 0);
    for (const button of await back.getByRole("button", { name: "Retry same request" }).all())
      assert.equal(await button.isDisabled(), true);
    assert.equal(await back.getByLabel("Requested price (USD)").inputValue(), "105.00");
    assert.equal(await back.getByLabel("Requested price (USD)").isDisabled(), true);
    return back;
  };

  await part("a request still in flight on return answers unknown, and only a retry is offered", async () => {
    const desk = await heldSubmissions();
    const form = await sendAndReturn(desk);
    desk.release({ status: 503, json: { code: "service_unavailable" } });
    await form.getByRole("alert").filter({ hasText: lost }).waitFor();
    const retry = form.getByRole("button", { name: "Retry same request" });
    assert.equal(await retry.isDisabled(), false);
    assert.equal(await form.getByRole("button", { name: "Submit pricing request" }).count(), 0);
    const arrived = desk.arrived();
    await retry.click();
    await arrived;
    desk.release({ status: 202, json: runFor(1) });
    await form.getByRole("heading", { name: "Awaiting review" }).waitFor();
    assert.equal(desk.sent.length, 2);
    assert.deepEqual(desk.sent[1], desk.sent[0]);
  });

  await part("a request still in flight on return that is accepted shows its status", async () => {
    const desk = await heldSubmissions();
    const form = await sendAndReturn(desk);
    desk.release({ status: 202, json: runFor(1) });
    await form.getByRole("heading", { name: "Awaiting review" }).waitFor();
    assert.equal(desk.sent.length, 1);
  });

  await part("a request still in flight on return that is refused shows the refusal", async () => {
    const desk = await heldSubmissions();
    const form = await sendAndReturn(desk);
    desk.release({ status: 409, json: { code: "release_inactive", message: "This release is not active." } });
    await form.getByRole("alert").filter({ hasText: "This release is not active." }).waitFor();
    await form.getByRole("button", { name: "Start a new request" }).waitFor();
    assert.equal(desk.sent.length, 1);
    // A refused request is not kept: a later visit starts a fresh form.
    await goTo(desk.page, "Run history");
    await goTo(desk.page, "Builder");
    await formOf(desk.page).getByRole("button", { name: "Submit pricing request" }).waitFor();
  });

  /** Switches the page's synthetic identity with a code naming the person. */
  const switchTo = async (page, code) => {
    await page.getByRole("button", { name: "Switch fixture identity" }).click();
    const dialog = page.getByRole("dialog", { name: "Switch synthetic identity" });
    await dialog.getByLabel("Fixture access code").fill(code);
    await dialog.getByRole("button", { name: "Use fixture identity" }).click();
    await dialog.waitFor({ state: "hidden" });
  };
  /** The pricing form as a person sees it when nothing of theirs is held. */
  const assertEmptyForm = async (page) => {
    await page.goto(`${origin}/#/workflows/${workflowId}`);
    const form = formOf(page);
    await form.getByRole("button", { name: "Submit pricing request", disabled: false }).waitFor();
    assert.equal(await form.getByLabel("Requested price (USD)").inputValue(), "120.00");
    assert.equal(await form.getByRole("button", { name: "Retry same request" }).count(), 0);
    assert.equal(await form.getByText(lost).count(), 0);
    assert.equal(await form.getByRole("heading", { name: "Awaiting review" }).count(), 0);
  };
  /**
   * A page whose next active-version lookup made after `arm` is held until released, and that
   * counts every request it sends.
   */
  const heldLookup = async () => {
    const desk = studio();
    desk.state.failNext = false;
    const { page, errors: seen } = await newPage("requester", ["read", "submit"], desk.respond);
    errors.push(seen);
    const posts = [];
    page.on("request", (request) => {
      if (request.method() !== "GET") posts.push(new URL(request.url()).pathname);
    });
    let hold = null;
    await page.route("**/api/releases", async (route) => {
      if (!hold) return route.fallback();
      const current = hold;
      hold = null;
      current.arrived();
      await current.released;
      return route.fallback().catch(() => undefined);
    });
    return {
      page,
      posts,
      arm: () => {
        let arrived;
        let release;
        hold = {
          arrived: () => arrived(),
          released: new Promise((resolve) => (release = resolve)),
        };
        const seenLookup = new Promise((resolve) => (arrived = resolve));
        return { seen: seenLookup, release: () => release() };
      },
    };
  };
  const sentHere = (desk) => desk.posts.filter((path) => path === "/api/submissions").length;

  await part("a pricing request whose version is being looked up is held: a return offers no second submit", async () => {
    const desk = await heldLookup();
    await desk.page.goto(`${origin}/#/workflows/${workflowId}`);
    const form = formOf(desk.page);
    await form.getByRole("button", { name: "Submit pricing request", disabled: false }).waitFor();
    await form.getByLabel("Requested price (USD)").fill("105.00");
    const lookup = desk.arm();
    await form.getByRole("button", { name: "Submit pricing request" }).click();
    await lookup.seen;
    await goTo(desk.page, "Run history");
    await formOf(desk.page).waitFor({ state: "detached" });
    await goTo(desk.page, "Builder");
    const back = formOf(desk.page);
    await back.getByText("Checking the active version…").waitFor();
    assert.equal(
      await back.getByRole("button", { name: "Submit pricing request", disabled: false }).count(),
      0,
    );
    assert.equal(await back.getByLabel("Requested price (USD)").inputValue(), "105.00");
    lookup.release();
    await back.getByRole("heading", { name: "Awaiting review" }).waitFor();
    await desk.page.waitForTimeout(1000);
    assert.equal(sentHere(desk), 1, "one request in all");
  });

  await part("a pricing request whose version is being looked up is never sent once its person has left", async () => {
    const desk = await heldLookup();
    await desk.page.goto(`${origin}/#/workflows/${workflowId}`);
    const form = formOf(desk.page);
    await form.getByRole("button", { name: "Submit pricing request", disabled: false }).waitFor();
    await form.getByLabel("Requested price (USD)").fill("105.00");
    const lookup = desk.arm();
    await form.getByRole("button", { name: "Submit pricing request" }).click();
    await lookup.seen;
    await switchTo(desk.page, "synthetic-second-requester");
    lookup.release();
    await desk.page.waitForTimeout(1500);
    assert.deepEqual(
      desk.posts.filter((path) => path !== "/api/session/identity"),
      [],
      "nothing was prepared, registered or sent",
    );
    await assertEmptyForm(desk.page);
    // The first person signs back in: nothing of theirs is held, and still nothing was sent.
    await switchTo(desk.page, "synthetic-first-requester");
    await assertEmptyForm(desk.page);
    assert.equal(sentHere(desk), 0);
  });

  for (const [ending, answer] of [
    ["accepted", { status: 202, json: runFor(1) }],
    ["lost", { status: 503, json: { code: "service_unavailable" } }],
  ])
    await part(`a sent pricing request answered (${ending}) after its person left shows nothing to the next`, async () => {
      const desk = await heldSubmissions();
      await desk.page.goto(`${origin}/#/workflows/${workflowId}`);
      const form = formOf(desk.page);
      await form.getByRole("button", { name: "Submit pricing request", disabled: false }).waitFor();
      const arrived = desk.arrived();
      await form.getByRole("button", { name: "Submit pricing request" }).click();
      await arrived;
      await switchTo(desk.page, "synthetic-second-requester");
      desk.release(answer);
      await desk.page.waitForTimeout(1500);
      await assertEmptyForm(desk.page);
      assert.equal(desk.sent.length, 1, "nothing more was sent for the first person");
    });

  assert.deepEqual(errors.flat(), [], "no page errors");
  if (failures.length) {
    console.error(failures.join("\n"));
    process.exit(1);
  }
  console.log("PASS a pricing request whose outcome is unknown is kept for its requester only");
});
