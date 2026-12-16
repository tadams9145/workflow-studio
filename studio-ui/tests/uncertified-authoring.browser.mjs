// An analyst builds certified workflow types only; a developer builds any workflow.
import assert from "node:assert/strict";
import { otherDraft } from "../../scripts/dx_ui_fixtures.mjs";
import {
  browserTest,
  digest,
  origin,
  packetFor,
  releaseId,
  runFor,
  time,
  workflowId as pricingId,
  spec as pricingSpec,
} from "./pricing-request-fixtures.mjs";

const why = "Your role can build certified workflow types only.";
const refusal =
  "This role can build certified workflow types only. Choose a certified type, or ask a developer.";
const notImported =
  "Your role can build certified workflow types only, so this workflow cannot be imported.";
const general = otherDraft.spec.id;
const analyst = ["read", "author", "publish"];
const developer = ["read", "author", "author_uncertified", "publish", "submit"];

/** One mocked Studio and every change sent to it. */
function studio() {
  const state = { writes: [], refuseSave: false };
  const respond = (request, path) => {
    if (request.method() !== "GET")
      state.writes.push(`${request.method()} ${path}`);
    if (path === `/api/workflows/${general}` && request.method() === "PUT") {
      if (state.refuseSave)
        return {
          status: 403,
          json: { code: "uncertified_workflow", message: refusal },
        };
      return { json: { ...request.postDataJSON(), saved_at: "now" } };
    }
    if (request.method() === "POST" && path.startsWith("/api/imports")) {
      const workflow = JSON.parse(request.postDataJSON().document);
      return path === "/api/imports/preview"
        ? {
            json: {
              workflow,
              operations: [],
              tests: [],
              valid: true,
              issues: [],
            },
          }
        : { json: { spec: workflow, revision: 1, saved_at: "now" } };
    }
    return undefined;
  };
  return { state, respond };
}

await browserTest(async (newPage) => {
  const errors = [];
  const failures = [];
  // Every part runs against its own mocked Studio, so one failing part does not hide the rest.
  const part = async (name, run) => {
    try {
      await run();
    } catch (error) {
      failures.push(`${name}: ${error.message}`);
    }
  };
  const button = (scope, name) =>
    scope.getByRole("button", { name, exact: true });
  const opened = async (subject, permissions, workflow = general) => {
    const desk = studio();
    const { page, errors: seen } = await newPage(
      subject,
      permissions,
      desk.respond,
    );
    errors.push(seen);
    await page.goto(`${origin}/#/workflows/${workflow}`);
    await page
      .getByRole("heading", {
        name: workflow === general ? otherDraft.spec.name : pricingSpec.name,
        exact: true,
        level: 1,
      })
      .waitFor();
    return { page, desk };
  };
  const dialogFor = async (page) => {
    await button(page, "New workflow").click();
    const dialog = page.getByRole("dialog", { name: "New workflow" });
    await dialog.waitFor();
    return dialog;
  };
  const apiAndSdk = (page) =>
    page
      .getByRole("navigation", { name: "Workspace views" })
      .getByRole("button", { name: "API & SDK", exact: true })
      .click();
  // Opens Import, pastes one workflow and checks it.
  const checkImport = async (page, workflow) => {
    const dialog = page.getByRole("dialog", { name: "Import a workflow" });
    if (!(await dialog.isVisible()))
      await button(page, "Import workflow").click();
    await dialog
      .getByRole("textbox", { name: "Workflow or bundle JSON" })
      .fill(JSON.stringify(workflow));
    await button(dialog, "Check import").click();
    await dialog.getByText(workflow.name, { exact: true }).waitFor();
    return dialog;
  };

  await part("an analyst reads a workflow that is not certified", async () => {
    const { page, desk } = await opened("analyst", analyst);
    await page.getByText(why, { exact: false }).waitFor();
    assert.equal(await page.getByText(why, { exact: false }).count(), 1);
    for (const name of ["Duplicate workflow", "Save draft", "Publish version"])
      assert.equal(await button(page, name).isDisabled(), true, name);
    const library = page.getByRole("complementary", { name: "Step library" });
    const adds = library.locator(".catalog-item > button, .utility-step");
    assert.ok((await adds.count()) > 3);
    for (const add of await adds.all())
      assert.equal(await add.isDisabled(), true, await add.innerText());
    for (const name of ["Edit workflow inputs", "Check workflow"])
      assert.equal(await button(page, name).isDisabled(), true, name);
    assert.equal(
      await page.getByRole("button", { name: "Undo last edit" }).isDisabled(),
      true,
    );
    const stepName = page.getByRole("textbox", {
      name: "Step name",
      exact: true,
    });
    assert.equal(await stepName.isDisabled(), true);
    const node = page.locator(".react-flow__node").first();
    const before = await node.getAttribute("style");
    const box = await node.boundingBox();
    await page.mouse.move(box.x + box.width / 2, box.y + 12);
    await page.mouse.down();
    await page.mouse.move(box.x + box.width / 2 + 120, box.y + 80, {
      steps: 8,
    });
    await page.mouse.up();
    assert.equal(await node.getAttribute("style"), before, "steps do not move");
    await page.getByText("Unsaved draft").waitFor({ state: "detached" });
    await apiAndSdk(page);
    // On API & SDK the workflow's title and version open the page, once; the title is not a
    // heading, and the top bar holds no workflow context.
    const context = page.locator("main#studio-main > .product-context");
    await context
      .locator(".title-line > .product-workflow-title")
      .getByText(otherDraft.spec.name, { exact: true })
      .waitFor();
    assert.equal(await context.locator("h1, h2, h3, [role=heading]").count(), 0);
    assert.equal(await page.locator(".title-line").count(), 1, "one version line");
    assert.equal(await page.locator("[data-draft-state]").count(), 1, "one badge");
    assert.equal(
      await page
        .locator("header.product-bar")
        .locator(".product-context, .title-line")
        .count(),
      0,
      "the top bar holds no workflow context",
    );
    assert.deepEqual(
      await page.getByRole("heading", { level: 1 }).allInnerTexts(),
      ["API & SDK"],
    );
    assert.equal(
      await page.getByRole("textbox", { name: "Workflow name" }).isEditable(),
      false,
    );
    assert.equal(await button(page, "Export workflow JSON").isEnabled(), true);
    await page.getByText(why, { exact: false }).waitFor();

    // The analyst can still start the certified type, and is offered nothing else.
    const dialog = await dialogFor(page);
    assert.equal(
      await dialog.getByRole("radio", { name: "Blank workflow" }).count(),
      0,
    );
    assert.equal(await dialog.getByText("Blank workflow").count(), 0);
    assert.equal(
      await dialog
        .getByRole("radio", { name: "Pricing change review" })
        .isChecked(),
      true,
    );
    assert.equal(await dialog.getByLabel("Workflow name").count(), 0);
    assert.equal(await dialog.getByLabel("Workflow ID").count(), 0);
    await button(dialog, "Open pricing canvas").waitFor();
    await dialog.getByText(why, { exact: false }).waitFor();
    await button(dialog, "Cancel").click();
    await dialog.waitFor({ state: "hidden" });
    assert.deepEqual(desk.state.writes, []);

    // On the certified type the analyst builds as before, with no read-only line.
    await page.goto(`${origin}/#/workflows/${pricingId}`);
    await page.getByRole("region", { name: "Pricing review canvas" }).waitFor();
    assert.equal(await page.getByText(why, { exact: false }).count(), 0);
  });

  await part("an import is judged by the workflow imported", async () => {
    // With the certified type open, an analyst still cannot import any other workflow.
    const { page, desk } = await opened("analyst", analyst, pricingId);
    await apiAndSdk(page);
    let dialog = await checkImport(page, otherDraft.spec);
    await dialog.getByRole("alert").filter({ hasText: notImported }).waitFor({
      timeout: 5000,
    });
    assert.equal(
      await button(dialog, "Import as new workflow").isDisabled(),
      true,
      "a workflow that is not a certified type cannot be imported",
    );
    assert.deepEqual(desk.state.writes, ["POST /api/imports/preview"]);
    // The certified type can be imported.
    dialog = await checkImport(page, {
      ...pricingSpec,
      name: "Imported review",
    });
    assert.equal(await dialog.getByText(notImported).count(), 0);
    await button(dialog, "Import as new workflow").click();
    await page.getByText(/^Workflow imported\./).waitFor();
    assert.deepEqual(desk.state.writes, [
      "POST /api/imports/preview",
      "POST /api/imports/preview",
      "POST /api/imports",
    ]);
  });

  await part(
    "the workflow that is open does not decide an import",
    async () => {
      // An analyst reading a workflow that is not certified can still import the certified type.
      const { page, desk } = await opened("analyst", analyst);
      await apiAndSdk(page);
      assert.equal(
        await button(page, "Import workflow").isEnabled(),
        true,
        "Import is offered to an author whatever workflow is open",
      );
      let dialog = await checkImport(page, otherDraft.spec);
      await dialog
        .getByRole("alert")
        .filter({ hasText: notImported })
        .waitFor();
      assert.equal(
        await button(dialog, "Import as new workflow").isDisabled(),
        true,
      );
      dialog = await checkImport(page, {
        ...pricingSpec,
        name: "Imported review",
      });
      assert.equal(
        await button(dialog, "Import as new workflow").isEnabled(),
        true,
      );
      assert.deepEqual(desk.state.writes, [
        "POST /api/imports/preview",
        "POST /api/imports/preview",
      ]);
      // A person who cannot author is not offered Import at all.
      const observer = await opened("observer", ["read", "publish"]);
      await apiAndSdk(observer.page);
      assert.equal(
        await button(observer.page, "Import workflow").isDisabled(),
        true,
      );
    },
  );

  await part("a developer builds any workflow", async () => {
    const { page, desk } = await opened("developer", developer);
    assert.equal(await page.getByText(why, { exact: false }).count(), 0);
    for (const name of ["Duplicate workflow", "Save draft", "Publish version"])
      assert.equal(await button(page, name).isEnabled(), true, name);
    // The workflow actions sit on the Builder's heading row in the page, not in the top bar.
    const actions = page
      .locator("main#studio-main .builder-page-heading")
      .getByRole("group", { name: "Workflow actions", exact: true });
    for (const name of [
      "Duplicate workflow",
      "Save draft",
      "Publish version",
      "Run workflow",
    ])
      assert.equal(await button(actions, name).count(), 1, name);
    assert.equal(
      await page
        .locator("header.product-bar")
        .getByRole("group", { name: "Workflow actions" })
        .count(),
      0,
    );
    const dialog = await dialogFor(page);
    assert.equal(
      await dialog.getByRole("radio", { name: "Blank workflow" }).isChecked(),
      true,
    );
    await dialog
      .getByRole("radio", { name: "Pricing change review" })
      .waitFor();
    await dialog.getByLabel("Workflow name").waitFor();
    assert.equal(await dialog.getByText(why, { exact: false }).count(), 0);
    await button(dialog, "Cancel").click();
    await dialog.waitFor({ state: "hidden" });

    // If the server still refuses, its own message is shown and the edit is kept.
    desk.state.refuseSave = true;
    const name = page.getByRole("textbox", { name: "Step name", exact: true });
    await name.fill("Renamed by a developer");
    await button(page, "Save draft").click();
    await page.getByRole("alert").filter({ hasText: refusal }).waitFor();
    assert.equal(await name.inputValue(), "Renamed by a developer");
    assert.deepEqual(desk.state.writes, [`PUT /api/workflows/${general}`]);

    // A developer may import a workflow that is not a certified type.
    desk.state.refuseSave = false;
    await button(page, "Save draft").click();
    await page.getByText("Draft saved in Studio.").waitFor();
    await apiAndSdk(page);
    const importing = await checkImport(page, {
      ...otherDraft.spec,
      id: "imported.general-v1",
      name: "Imported general workflow",
    });
    assert.equal(await importing.getByText(notImported).count(), 0);
    assert.equal(
      await button(importing, "Import as new workflow").isEnabled(),
      true,
    );
  });

  await part("publishing a workflow that is not certified", async () => {
    // Publish alone is not enough: it also needs the right to build any workflow.
    const reader = await opened("publisher", ["read", "publish"]);
    assert.equal(
      await button(reader.page, "Publish version").isDisabled(),
      true,
      "publish without the wider right does not publish a workflow that is not certified",
    );
    assert.equal(await button(reader.page, "Save draft").isDisabled(), true);
    const wider = await opened("publisher", [
      "read",
      "publish",
      "author_uncertified",
    ]);
    assert.equal(await button(wider.page, "Publish version").isEnabled(), true);
    assert.equal(await button(wider.page, "Save draft").isDisabled(), true);
  });

  await part("starting a workflow", async () => {
    // The wider right without the right to author offers nothing: its draft could not be edited.
    const widerOnly = await opened("observer", ["read", "author_uncertified"]);
    await widerOnly.page.getByText(/Your current permissions allow read-only access\./).waitFor();
    assert.equal(
      await button(widerOnly.page, "New workflow").count(),
      0,
      "a blank workflow needs both authoring rights",
    );
    // A person with neither right keeps the earlier read-only note and cannot start a workflow.
    const observer = await opened("observer", ["read"]);
    await observer.page.getByText(/Your current permissions allow read-only access\./).waitFor();
    assert.equal(
      await observer.page.getByText(why, { exact: false }).count(),
      0,
    );
    assert.equal(await button(observer.page, "New workflow").count(), 0);
  });

  await part("the sidebar", async () => {
    // One labelled sidebar at the window's left holds the brand, the ways to start, the views
    // and the identity, in that order; nothing sits above the page.
    const { page } = await opened("developer", developer);
    const bar = page.locator("header.product-bar");
    const main = page.locator("main#studio-main");
    const nav = bar.getByRole("navigation", {
      name: "Workspace views",
      exact: true,
    });
    await nav.waitFor();
    assert.equal(
      await page.getByRole("navigation", { name: "Workspace views" }).count(),
      1,
    );
    assert.equal(await page.locator("main").count(), 1);
    assert.equal(await bar.locator("h1").count(), 0, "no h1 in the sidebar");
    assert.equal(
      await page.evaluate(() => localStorage.getItem("workflow-studio.sidebar")),
      null,
      "nothing is stored by default",
    );
    const box = async (locator) => locator.boundingBox();
    const sidebar = await box(bar);
    const content = await box(main);
    assert.ok(
      sidebar.x === 0 && sidebar.x + sidebar.width <= content.x + 0.5,
      `the sidebar is at the left of the page: ${JSON.stringify({ sidebar, content })}`,
    );
    assert.ok(content.y < 1, `nothing sits above the page (${content.y})`);
    assert.ok(
      Math.abs(sidebar.height - 1000) < 1,
      `the sidebar is as tall as the window (${sidebar.height})`,
    );
    assert.ok(
      sidebar.width >= 200 && sidebar.width <= 216,
      `expanded by default (${sidebar.width})`,
    );
    // DOM order is visual order: brand, toggle, New workflow, views, then the identity.
    const order = await bar.evaluate((node) => {
      const first = (selector) => node.querySelector(selector);
      const parts = [
        first('a[aria-label="Workflow Studio home"]'),
        first('button[aria-label="Collapse sidebar"]'),
        [...node.querySelectorAll("button")].find(
          (item) => item.innerText.trim() === "New workflow",
        ),
        first('nav[aria-label="Workspace views"]'),
        first(".workspace-mode"),
        first(".identity-label"),
        first(".theme-switch"),
      ];
      if (parts.some((part) => !part)) return parts.map((part) => !!part);
      const tops = parts.map((part) => part.getBoundingClientRect().top);
      return parts.every(
        (part, index) =>
          index === 0 ||
          parts[index - 1].compareDocumentPosition(part) &
            Node.DOCUMENT_POSITION_FOLLOWING,
      ) && tops.every((top, index) => index < 2 || top >= tops[index - 1])
        ? "in order"
        : tops;
    });
    assert.equal(order, "in order");
    const toggle = button(bar, "Collapse sidebar");
    assert.equal(await nav.getByRole("button", { name: /sidebar/ }).count(), 0);
    assert.equal(await toggle.getAttribute("aria-expanded"), "true");
    // Every view shows its name beside its icon, exactly as it is called.
    const shown = () =>
      nav.getByRole("button").evaluateAll((items) =>
        items
          .filter((item) => !item.hasAttribute("data-panel-toggle"))
          .map((item) => [item.getAttribute("aria-label"), item.innerText.trim()]),
      );
    const views = await shown();
    assert.ok(views.length >= 4, JSON.stringify(views));
    for (const [name, text] of views) assert.equal(text, name);
    for (const item of await nav.getByRole("button").all()) {
      const { height } = await item.boundingBox();
      assert.ok(height >= 30 && height <= 40, `a nav row is about 32px (${height})`);
    }
    assert.equal(
      (await button(bar, "New workflow").innerText()).trim(),
      "New workflow",
      "New workflow shows its caption",
    );

    // Collapsing leaves icons with their names, narrows the sidebar and is remembered.
    await toggle.click();
    const expand = button(bar, "Expand sidebar");
    assert.equal(await expand.getAttribute("aria-expanded"), "false");
    await page.waitForFunction(
      () =>
        document.querySelector("header.product-bar").getBoundingClientRect()
          .width <= 60,
    );
    assert.equal(
      await page.evaluate(() => localStorage.getItem("workflow-studio.sidebar")),
      "collapsed",
    );
    for (const [name, text] of await shown())
      assert.equal(text, "", `${name} shows only its icon`);
    assert.equal(await button(nav, "Builder").count(), 1);
    assert.equal(await button(bar, "New workflow").count(), 1);
    assert.ok((await box(main)).x <= 60.5, "the page takes the room");
    await page.reload();
    await nav.waitFor();
    assert.ok((await box(bar)).width <= 60, "the choice is kept on reload");
    await expand.click();
    await page.waitForFunction(
      () =>
        document.querySelector("header.product-bar").getBoundingClientRect()
          .width >= 200,
    );
    assert.equal(
      await page.evaluate(() => localStorage.getItem("workflow-studio.sidebar")),
      null,
      "expanding stores nothing",
    );

    // At 1020px and below it shows collapsed; at 760px and below it is a strip above the page.
    await page.setViewportSize({ width: 1020, height: 900 });
    await page.waitForFunction(
      () =>
        document.querySelector("header.product-bar").getBoundingClientRect()
          .width <= 60,
    );
    assert.equal(
      await page.evaluate(() => localStorage.getItem("workflow-studio.sidebar")),
      null,
    );
    await page.setViewportSize({ width: 760, height: 900 });
    await page.waitForTimeout(300);
    const strip = await box(bar);
    const below = await box(main);
    assert.ok(
      strip.width >= 759 && strip.y + strip.height <= below.y + 0.5,
      `the sidebar is a strip above the page: ${JSON.stringify({ strip, below })}`,
    );
    for (const [name, text] of await shown())
      assert.equal(text, name, `${name} is labelled at 760px`);
    assert.equal(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= window.innerWidth,
      ),
      true,
    );
  });

  await part("the sidebar on the sign-in page", async () => {
    // Signed out, it shows the brand and the identity but no views, and no heading of its own.
    const { page, errors: seen } = await newPage(
      "anonymous",
      [],
      (request, path) =>
        path === "/api/session"
          ? {
              json: {
                csrf: "fixture",
                team: "lab",
                subject: "anonymous",
                permissions: [],
                sign_in_mode: "local",
                fixture_sign_in: true,
              },
            }
          : undefined,
    );
    errors.push(seen);
    await page.goto(origin);
    await page
      .getByRole("heading", { name: "Sign in to Workflow Studio", level: 1 })
      .waitFor();
    const bar = page.locator("header.product-bar");
    await bar.getByRole("link", { name: "Workflow Studio home" }).waitFor();
    await bar.locator(".workspace-mode").waitFor();
    await button(bar, "Switch fixture identity").waitFor();
    assert.equal(await page.getByRole("navigation").count(), 0);
    assert.equal(await bar.locator("h1").count(), 0);
    const sidebar = await bar.boundingBox();
    const content = await page.locator("main").boundingBox();
    assert.ok(
      sidebar.x === 0 && sidebar.x + sidebar.width <= content.x + 0.5,
      `the sidebar is at the left: ${JSON.stringify({ sidebar, content })}`,
    );
  });

  await part("a hosted Studio's export", async () => {
    // It says that the downloaded project cannot reach it; a local Studio says nothing new.
    const hostedNotice =
      "The downloaded project calls a Studio on the same machine. It cannot reach this hosted Studio. Calling a hosted Studio from code is not available yet.";
    const desk = studio();
    const integrationFor = async (mode) => {
      const shown = await newPage("developer", developer, (request, path) =>
        path === "/api/session" && mode
          ? {
              json: {
                csrf: "fixture",
                team: "lab",
                subject: "10000000-0000-4000-8000-000000000001",
                roles: ["Developer"],
                permissions: developer,
                sign_in_mode: mode,
                fixture_sign_in: false,
              },
            }
          : desk.respond(request, path),
      );
      errors.push(shown.errors);
      await shown.page.goto(`${origin}/#/api`);
      const integration = shown.page.getByRole("region", {
        name: "Integrate this workflow",
        exact: true,
      });
      await integration.waitFor();
      return { ...shown, integration };
    };
    const hosted = await integrationFor("entra");
    await hosted.page.getByText("Entra · synthetic", { exact: true }).waitFor();
    await hosted.integration.getByText(hostedNotice, { exact: true }).waitFor();
    // The line above the panel agrees with the notice inside it.
    const page = (opened) =>
      opened.page.getByRole("region", { name: "API & SDK", exact: true });
    assert.equal(
      await page(hosted)
        .getByText(/your local Studio/)
        .count(),
      0,
      "a hosted Studio is not called a local one",
    );
    await page(hosted)
      .getByText(
        "The editor and SDK use the same workflow definition. The exported project runs against a Studio on the same machine, not this hosted Studio.",
        { exact: true },
      )
      .waitFor();
    for (const mode of ["local", undefined]) {
      const local = await integrationFor(mode);
      await local.page
        .getByText("Local · synthetic", { exact: true })
        .waitFor();
      await page(local)
        .getByText(
          "The editor and SDK use the same workflow definition. Run the exported project against your local Studio.",
          { exact: true },
        )
        .waitFor();
      assert.equal(
        await local.page.getByText(/hosted Studio/).count(),
        0,
        `sign-in mode ${mode}`,
      );
    }
  });

  // The list pages: a release owner who can open every view, over a mocked Studio with runs,
  // review packets, audit records and a scope grant.
  const owner = [
    "read",
    "review",
    "submit",
    "publish",
    "activate",
    "manage_releases",
    "read_audit",
  ];
  const record = (sequence, action) => ({
    sequence,
    time,
    actor: "release-owner",
    actor_kind: "fixture_identity",
    action,
    kind: "release",
    target: releaseId,
    digest,
    previous_hash: digest,
    hash: digest,
  });
  const desk = async (
    runs = [runFor(1, "approved"), runFor(2, "pending"), runFor(3, "rejected")],
    reviews = [packetFor(4), packetFor(5, "approved")],
  ) => {
    const listed = new Map([
      ["/api/runs", runs],
      ["/api/reviews", reviews],
      ...reviews.map((item) => [`/api/reviews/${item.packet.id}`, item]),
      ["/api/audit", [record(2, "activate_release"), record(1, "register_operation")]],
      [
        "/api/access/scope-grants",
        [
          {
            subject: "analyst",
            type_id: "pricing-review",
            scope: "division",
            values: ["DEMO", "OLD"],
            changed_by: "release-owner",
            changed_at: time,
          },
        ],
      ],
      ["/api/access/applications", []],
      ["/api/access/blocks", []],
      [
        "/api/access/scope-types",
        [{ id: "pricing-review", label: "Pricing change review", scope: "division", values: ["DEMO"] }],
      ],
      [
        "/api/workflow-types",
        [{ id: "pricing-review", label: "Pricing change review" }],
      ],
    ]);
    const shown = await newPage("release-owner", owner, (request, path) =>
      request.method() === "GET" && listed.has(path)
        ? { json: listed.get(path) }
        : undefined,
    );
    errors.push(shown.errors);
    return shown.page;
  };
  /** Colours as the page resolves them, from tokens or system colours. */
  const colours = (page, names) =>
    page.evaluate((names) => {
      const probe = document.createElement("span");
      document.body.append(probe);
      const found = Object.fromEntries(
        names.map((name) => {
          probe.style.color = name.startsWith("--") ? `var(${name})` : name;
          return [name, getComputedStyle(probe).color];
        }),
      );
      probe.remove();
      return found;
    }, names);
  const visit = async (page, hash, name) => {
    await page.goto(`${origin}/${hash}`);
    await page.getByRole("heading", { level: 1, name, exact: true }).waitFor();
  };
  const listPages = [
    ["#/runs", "Run history"],
    ["#/reviews", "Review inbox"],
    ["#/releases", "Releases"],
    ["#/audit", "Audit record"],
    ["#/access", "Access"],
    ["#/api", "API & SDK"],
  ];

  await part("the list pages share one header and one gutter", async () => {
    // Each page opens with its only h1, at most one muted line, and its own actions at the
    // row's end, all inside one gutter: 2rem, and 1rem at narrow widths.
    const page = await desk();
    const header = () =>
      page.evaluate(() => {
        const main = document.getElementById("studio-main");
        const frame = main.getBoundingClientRect();
        const shown = [...main.querySelectorAll("h1")].filter(
          (node) => node.getClientRects().length > 0,
        );
        const [title] = shown;
        const header = title.closest(".page-header");
        const line = header?.querySelector(".page-header-description");
        const actions = header?.querySelector(".page-header-actions");
        const probe = document.createElement("span");
        probe.style.color = "var(--muted)";
        main.append(probe);
        const muted = getComputedStyle(probe).color;
        probe.remove();
        return {
          titles: shown.length,
          header: !!header,
          gutter: Math.round(title.getBoundingClientRect().left - frame.left),
          lines: header ? header.querySelectorAll("p").length : 0,
          muted: line ? getComputedStyle(line).color === muted : null,
          actionsEnd: actions
            ? Math.round(frame.right - actions.getBoundingClientRect().right)
            : null,
          overflow: document.documentElement.scrollWidth > window.innerWidth,
        };
      });
    for (const [width, gutter] of [
      [1440, 32],
      [390, 16],
    ]) {
      await page.setViewportSize({ width, height: width === 390 ? 844 : 1000 });
      for (const [hash, name] of listPages) {
        await visit(page, hash, name);
        const read = await header();
        const shown = `${name} at ${width}: ${JSON.stringify(read)}`;
        assert.deepEqual(
          [read.titles, read.header, read.gutter, read.overflow],
          [1, true, gutter, false],
          shown,
        );
        assert.ok(read.lines <= 1, shown);
        if (read.lines) assert.equal(read.muted, true, shown);
        if (read.actionsEnd !== null && width === 1440)
          assert.equal(read.actionsEnd, gutter, shown);
      }
    }
    // What sits above the header keeps the same gutter: the version 2 history on Run history
    // and the workflow's row on API & SDK.
    await page.setViewportSize({ width: 1440, height: 1000 });
    const inset = (selector) =>
      page.evaluate(
        (selector) =>
          Math.round(
            document.querySelector(selector).getBoundingClientRect().left -
              document.getElementById("studio-main").getBoundingClientRect().left,
          ),
        selector,
      );
    await visit(page, "#/runs", "Run history");
    await button(page, "Show pricing run history").waitFor();
    assert.equal(
      await button(page, "Show pricing run history").evaluate(
        (node) =>
          Math.round(
            node.getBoundingClientRect().left -
              document.getElementById("studio-main").getBoundingClientRect().left,
          ),
      ),
      32,
    );
    await visit(page, "#/api", "API & SDK");
    assert.equal(await inset(".contract-page-context .title-line"), 32);
  });

  await part("the list pages' toolbars", async () => {
    // Filters sit on one row under the header at a fixed width; Refresh ends that row.
    const page = await desk();
    for (const [hash, name, choice, refresh] of [
      ["#/runs", "Run history", "Run status", "Refresh"],
      ["#/reviews", "Review inbox", "Review status", "Refresh reviews"],
    ]) {
      await visit(page, hash, name);
      const read = await page.evaluate(
        ([choice, refresh]) => {
          const main = document
            .getElementById("studio-main")
            .getBoundingClientRect();
          const title = [...document.querySelectorAll("#studio-main h1")]
            .find((node) => node.getClientRects().length)
            .getBoundingClientRect();
          const filter = document
            .querySelector(`[role="combobox"][aria-label="${choice}"]`)
            .getBoundingClientRect();
          const end = [...document.querySelectorAll("#studio-main button")]
            .find((node) => node.innerText.trim() === refresh)
            .getBoundingClientRect();
          return {
            width: Math.round(filter.width),
            below: filter.top >= title.bottom,
            row:
              Math.abs(
                filter.top + filter.height / 2 - (end.top + end.height / 2),
              ) <= 4,
            end: Math.round(main.right - end.right),
          };
        },
        [choice, refresh],
      );
      const shown = `${name}: ${JSON.stringify(read)}`;
      assert.ok(read.width >= 224 && read.width <= 256, shown);
      assert.deepEqual([read.below, read.row, read.end], [true, true, 32], shown);
    }
    // The Audit record's filters and Filter share one row on a wide window, each control
    // inside its own label and none over another.
    await visit(page, "#/audit", "Audit record");
    const filters = await page.evaluate(() => {
      const form = document.querySelector(".audit-filters");
      const labels = [...form.querySelectorAll(":scope > label")].map((label) => [
        label.getBoundingClientRect(),
        label.querySelector("input").getBoundingClientRect(),
      ]);
      const filter = form.querySelector(":scope > button").getBoundingClientRect();
      return {
        count: labels.length,
        inside: labels.every(
          ([label, input]) =>
            input.left >= label.left - 0.5 && input.right <= label.right + 0.5,
        ),
        apart: labels.every(
          ([label], index) =>
            index === 0 || label.left >= labels[index - 1][0].right,
        ),
        row:
          labels.every(([label]) => Math.abs(label.top - labels[0][0].top) <= 1) &&
          Math.abs(filter.bottom - labels[0][1].bottom) <= 1,
      };
    });
    assert.deepEqual(filters, { count: 5, inside: true, apart: true, row: true });
  });

  await part("status reads as a dot and its word", async () => {
    // A neutral pill around the word, with a dot drawn before it by the stylesheet: the word
    // stays the element's only content, keeps its case rule, and the dot takes the state's tone.
    const page = await desk();
    await visit(page, "#/runs", "Run history");
    const rows = page.locator(".history-row");
    await rows.nth(2).waitFor();
    const tone = await colours(page, [
      "--success",
      "--warning",
      "--danger",
      "CanvasText",
    ]);
    const pill = (items) =>
      items.map((item) => {
        const dot = getComputedStyle(item, "::before");
        const chip = getComputedStyle(item);
        const height = item.getBoundingClientRect().height;
        return {
          dot:
            dot.content === '""' &&
            dot.width === dot.height &&
            parseFloat(dot.width) >= 6 &&
            parseFloat(dot.width) <= 8 &&
            dot.borderTopLeftRadius === "50%",
          tone: dot.backgroundColor,
          chip:
            parseFloat(chip.borderTopLeftRadius) >= height / 2 &&
            chip.borderTopStyle === "solid",
          shown: [...item.children].filter(
            (child) => getComputedStyle(child).display !== "none",
          ).length,
          children: item.childElementCount,
          transform: chip.textTransform,
        };
      });
    const words = await page
      .locator(".history-row .status-word")
      .evaluateAll(pill);
    assert.deepEqual(
      words,
      [tone["--success"], tone["--warning"], tone["--danger"]].map((ink) => ({
        dot: true,
        tone: ink,
        chip: true,
        shown: 0,
        children: 0,
        transform: "capitalize",
      })),
    );
    // Forced colours draw the dot in the text colour.
    await page.emulateMedia({ forcedColors: "active" });
    assert.equal(
      await page
        .locator(".history-row .status-word")
        .first()
        .evaluate((item) => getComputedStyle(item, "::before").backgroundColor),
      (await colours(page, ["CanvasText"])).CanvasText,
    );
    await page.emulateMedia({ forcedColors: "none" });

    await visit(page, "#/reviews", "Review inbox");
    const packets = page
      .getByRole("navigation", { name: "Review packets" })
      .locator(".review-status");
    await packets.nth(1).waitFor();
    const reviews = (await packets.evaluateAll(pill)).map(
      ({ dot, tone, chip, shown }) => ({ dot, tone, chip, shown }),
    );
    assert.deepEqual(reviews, [
      { dot: true, tone: tone["--warning"], chip: true, shown: 0 },
      { dot: true, tone: tone["--success"], chip: true, shown: 0 },
    ]);
  });

  await part("rows and tables on the list pages", async () => {
    // Runs and workflows are low-contrast row cards; Access and Audit read as tables with a
    // raised header, hairline rules and room in each cell.
    const page = await desk();
    await visit(page, "#/runs", "Run history");
    const tone = await colours(page, ["--surface-raised", "--hover", "--subtle"]);
    const rows = page.locator(".history-row");
    await rows.nth(2).waitFor();
    const cards = await rows.evaluateAll((items) => {
      const [first, second] = items;
      const style = getComputedStyle(first);
      // The row's whole text is still exactly its cells, in order.
      const cells = (row) =>
        [
          ":scope > .history-entry",
          ":scope > .history-entry + *",
          ":scope > .status-word",
          ":scope > time",
        ]
          .map((cell) =>
            row.querySelector(cell).innerText.replace(/\s+/g, " ").trim(),
          )
          .join(" ");
      return {
        radius: style.borderTopLeftRadius,
        border: `${style.borderTopWidth} ${style.borderTopStyle}`,
        fill: style.backgroundColor,
        apart: Math.round(
          second.getBoundingClientRect().top -
            first.getBoundingClientRect().bottom,
        ),
        whole: items.every(
          (row) => row.innerText.replace(/\s+/g, " ").trim() === cells(row),
        ),
      };
    });
    assert.deepEqual(
      { ...cards, apart: cards.apart >= 4 },
      {
        radius: "8px",
        border: "1px solid",
        fill: tone["--surface-raised"],
        apart: true,
        whole: true,
      },
    );
    await rows.nth(1).hover();
    await page.waitForTimeout(300);
    assert.equal(
      await rows.nth(1).evaluate((row) => getComputedStyle(row).backgroundColor),
      tone["--hover"],
      "a row's hover fill is one step up",
    );

    await visit(page, "#/releases", "Releases");
    const workflow = page
      .getByRole("navigation", { name: "Workflows" })
      .getByRole("button")
      .first();
    await workflow.waitFor();
    assert.deepEqual(
      await workflow.evaluate((node) => {
        const style = getComputedStyle(node);
        return [
          style.borderTopLeftRadius,
          `${style.borderTopWidth} ${style.borderTopStyle}`,
          style.backgroundColor,
        ];
      }),
      ["8px", "1px solid", tone["--surface-raised"]],
    );

    await visit(page, "#/access", "Access");
    const grants = page.getByRole("table", { name: "Stored scope grants" });
    const grant = grants.getByRole("row").nth(1);
    await grant.getByRole("cell", { name: "division: DEMO, OLD (unavailable)" }).waitFor();
    assert.equal(await grant.getByRole("button", { name: /Remove/ }).isEnabled(), true);
    const table = await grants.evaluate((node) => {
      const head = getComputedStyle(node.querySelector("thead th"));
      const cell = getComputedStyle(node.querySelector("tbody td"));
      return {
        radius: getComputedStyle(node).borderTopLeftRadius,
        head: head.backgroundColor,
        rule: `${head.borderBottomWidth} ${head.borderBottomStyle}`,
        room: parseFloat(cell.paddingLeft) >= 12 && parseFloat(cell.paddingTop) >= 8,
      };
    });
    assert.deepEqual(table, {
      radius: "8px",
      head: tone["--subtle"],
      rule: "1px solid",
      room: true,
    });

    await visit(page, "#/audit", "Audit record");
    await page.locator(".audit-entries > li").nth(1).waitFor();
    const audit = await page.evaluate(() => {
      const head = document.querySelector(".audit-results");
      const list = document.querySelector(".audit-entries");
      const [first, second] = list.querySelectorAll(":scope > li");
      const rule = getComputedStyle(second);
      return {
        head: getComputedStyle(head).backgroundColor,
        joined:
          Math.round(head.getBoundingClientRect().bottom) ===
          Math.round(list.getBoundingClientRect().top),
        apart: Math.round(
          second.getBoundingClientRect().top -
            first.getBoundingClientRect().bottom,
        ),
        rule: `${rule.borderTopWidth} ${rule.borderTopStyle}`,
        room: parseFloat(getComputedStyle(first).paddingLeft) >= 12,
        radius: getComputedStyle(list).borderBottomLeftRadius,
      };
    });
    assert.deepEqual(audit, {
      head: tone["--subtle"],
      joined: true,
      apart: 0,
      rule: "1px solid",
      room: true,
      radius: "8px",
    });
  });

  await part("page tabs draw an underline", async () => {
    const page = await desk();
    await visit(page, "#/api", "API & SDK");
    const tone = await colours(page, ["--action", "--muted"]);
    const languages = page.getByRole("tablist", { name: "SDK language" });
    await languages.waitFor();
    const tabs = await languages.getByRole("tab").evaluateAll((items) =>
      items.map((tab) => {
        const style = getComputedStyle(tab);
        return {
          active: tab.dataset.state === "active",
          line: `${style.borderBottomWidth} ${style.borderBottomStyle}`,
          edge: style.borderBottomColor,
          ink: style.color,
        };
      }),
    );
    const active = tabs.find((tab) => tab.active);
    const idle = tabs.find((tab) => !tab.active);
    assert.deepEqual(
      [active.line, active.edge, idle.ink],
      ["2px solid", tone["--action"], tone["--muted"]],
      JSON.stringify(tabs),
    );
  });

  await part("select lists and dialogs open from their control", async () => {
    // They fade in while growing from the control that opened them, and leave the same way;
    // reduced motion shows them at once.
    const page = await desk();
    const growing = (node) => {
      const animations = node.getAnimations();
      const frames = animations.flatMap((item) => item.effect.getKeyframes());
      return Promise.all(animations.map((item) => item.finished)).then(() => {
        const [x, y] = getComputedStyle(node)
          .transformOrigin.split(" ")
          .map(parseFloat);
        const box = node.getBoundingClientRect();
        return {
          scales: frames.some((frame) => /scale/.test(frame.transform ?? "")),
          fades: frames.some((frame) => frame.opacity !== undefined),
          x: box.left + x,
          y: box.top + y,
          top: box.top,
          height: box.height,
        };
      });
    };
    await visit(page, "#/runs", "Run history");
    const choice = page.getByRole("combobox", { name: "Run status" });
    await choice.click();
    const popup = page.locator(".studio-select-popup");
    await popup.waitFor();
    const list = await popup.evaluate(growing);
    assert.ok(
      list.scales && list.fades && list.y - list.top <= 1 && list.height > 40,
      `the list grows from the edge beside its control: ${JSON.stringify(list)}`,
    );
    await page.keyboard.press("Escape");
    await page.getByRole("listbox").waitFor({ state: "hidden" });

    await visit(page, "#/access", "Access");
    const change = page.getByRole("button", {
      name: "Change pricing-review scope for analyst",
    });
    await change.scrollIntoViewIfNeeded();
    const from = await change.boundingBox();
    await change.click();
    const dialog = page.getByRole("dialog", { name: "Change scope grant" });
    await dialog.waitFor();
    const opened = await dialog.evaluate(growing);
    const centre = { x: from.x + from.width / 2, y: from.y + from.height / 2 };
    assert.ok(
      opened.scales &&
        opened.fades &&
        Math.abs(opened.x - centre.x) <= 2 &&
        Math.abs(opened.y - centre.y) <= 2,
      `the dialog grows from its button: ${JSON.stringify({ opened, centre })}`,
    );
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });

    await page.emulateMedia({ reducedMotion: "reduce" });
    await change.click();
    await dialog.waitFor();
    assert.equal(
      await dialog.evaluate((node) => getComputedStyle(node).animationName),
      "none",
    );
    await page.keyboard.press("Escape");
    await dialog.waitFor({ state: "detached" });
    await page.emulateMedia({ reducedMotion: null });
  });

  await part("preference modes keep each choice visible and the press still", async () => {
    // Forced colours remove fills, so the chosen theme takes the system's highlight and a
    // filled button keeps an edge. Reduced motion removes the press's give.
    const { page } = await opened("analyst", analyst, pricingId);
    const themes = page.locator(".theme-switch label");
    const theme = themes.filter({ has: page.locator("input:checked") });
    const otherTheme = themes
      .filter({ has: page.locator("input:not(:checked)") })
      .first();
    const dialog = await dialogFor(page);
    const filled = dialog.locator(".studio-button-primary").first();
    await filled.waitFor();
    const look = (locator) =>
      locator.evaluate((node) => {
        // The colour change eases; read where it settles.
        for (const easing of document.getAnimations()) easing.finish();
        const style = getComputedStyle(node);
        return {
          fill: style.backgroundColor,
          ink: style.color,
          edge: `${style.outlineStyle} ${style.outlineColor}`,
          disabled: node.disabled === true,
        };
      });
    await page.mouse.move(0, 999);
    await page.emulateMedia({ forcedColors: "active" });
    const system = await colours(page, [
      "Highlight",
      "HighlightText",
      "ButtonText",
      "GrayText",
    ]);
    const shown = {
      theme: await look(theme),
      otherTheme: await look(otherTheme),
      filled: await look(filled),
    };
    await page.emulateMedia({ forcedColors: "none" });
    await button(dialog, "Cancel").click();
    await dialog.waitFor({ state: "hidden" });
    const picked = ({ fill, ink }) =>
      fill === system.Highlight && ink === system.HighlightText;
    assert.ok(
      picked(shown.theme) && !picked(shown.otherTheme),
      `the chosen theme takes the highlight: ${JSON.stringify({ system, shown })}`,
    );
    assert.equal(
      shown.filled.edge,
      `solid ${shown.filled.disabled ? system.GrayText : system.ButtonText}`,
      "a filled button keeps an edge",
    );

    const start = button(page, "New workflow");
    const pressed = async () => {
      const box = await start.boundingBox();
      await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2);
      await page.mouse.down();
      await page.waitForTimeout(200);
      const transform = await start.evaluate(
        (node) => getComputedStyle(node).transform,
      );
      // Released away from the button, so the press opens nothing.
      await page.mouse.move(0, 999);
      await page.mouse.up();
      return transform;
    };
    assert.notEqual(await pressed(), "none", "a press gives a little");
    await page.emulateMedia({ reducedMotion: "reduce" });
    assert.equal(await pressed(), "none", "reduced motion removes the give");
    await page.emulateMedia({ reducedMotion: null });
    assert.equal(
      await page.getByRole("dialog", { name: "New workflow" }).count(),
      0,
      "the press opened nothing",
    );
  });

  await part("empty lists", async () => {
    // A centred icon above the words the page already says.
    const page = await desk([], []);
    const stack = (node) => {
      const frame = node.getBoundingClientRect();
      const middle = frame.left + frame.width / 2;
      const parts = [...node.children].filter(
        (child) => child.getClientRects().length > 0,
      );
      const boxes = parts.map((child) => child.getBoundingClientRect());
      return {
        parts: parts.map((child) => child.tagName.toLowerCase()),
        centred: boxes.every(
          (box) => Math.abs(box.left + box.width / 2 - middle) <= 1,
        ),
        stacked: boxes.every(
          (box, index) => index === 0 || box.top >= boxes[index - 1].bottom - 0.5,
        ),
      };
    };
    await visit(page, "#/runs", "Run history");
    const runs = page
      .locator(".history-page > [role=status]")
      .filter({ hasText: "No runs in this list" });
    await runs.waitFor();
    assert.deepEqual(await runs.evaluate(stack), {
      parts: ["svg", "span"],
      centred: true,
      stacked: true,
    });
    await visit(page, "#/reviews", "Review inbox");
    const reviews = page
      .locator(".review-empty")
      .filter({ hasText: "No review packets in this list" });
    await reviews.waitFor();
    assert.deepEqual(await reviews.evaluate(stack), {
      parts: ["svg", "h3"],
      centred: true,
      stacked: true,
    });
  });

  assert.deepEqual(failures, []);
  assert.deepEqual(errors.flat(), []);
  console.log(
    "PASS analyst reads and cannot import workflows that are not a certified type; a developer builds them; a hosted Studio labels its export; the list pages share one header, gutter, toolbar and status pill",
  );
});
