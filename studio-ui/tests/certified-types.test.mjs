// Which drafts are certified, read from the offered types rather than a list of IDs.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/authoring-rights.ts";
      export * from "./src/workflow-types.ts";
    `,
    resolveDir: root,
    loader: "ts",
  },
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

const pin = { id: "ticket-review", version: 1, digest: "a".repeat(64) };
const pricingPin = { id: "pricing-review", version: 1, digest: "b".repeat(64) };
const definition = (id, workflowId, label) => ({
  schema_version: 1,
  id,
  version: 1,
  label,
  noun: label.toLowerCase(),
  description: "",
  workflow_id: workflowId,
  code_prefix: "type",
  roles: [],
  variants: [],
});
const ticket = {
  definition: definition("ticket-review", null, "Ticket review"),
  pin,
  form: [],
  observed: [],
  cases: [],
  access: [],
};
const pricing = {
  definition: definition("pricing-review", "finance-acr-demo-v1", "Pricing change review"),
  pin: pricingPin,
  form: [],
  observed: [],
  cases: [],
  access: [],
};
const catalog = { offered: [ticket.definition, pricing.definition], types: [ticket, pricing] };

test("a draft carrying a pin is certified", () => {
  assert.equal(ui.isCertifiedDraft({ id: "ticket-desk", certified_type: pin }, catalog), true);
  // A pinned draft stays certified while the offered types cannot be read; the server decides.
  assert.equal(ui.isCertifiedDraft({ id: "ticket-desk", certified_type: pin }, null), true);
});

test("a draft whose ID an offered type reserves is certified", () => {
  assert.equal(ui.isCertifiedDraft({ id: "finance-acr-demo-v1" }, catalog), true);
  assert.equal(ui.isCertifiedDraft({ id: "service-brief" }, catalog), false);
  // Reservation comes from the types: a catalog that no longer reserves the ID does not.
  const withoutPricing = { offered: [ticket.definition], types: [ticket] };
  assert.equal(ui.isCertifiedDraft({ id: "finance-acr-demo-v1" }, withoutPricing), false);
});

test("an offered type whose record cannot be read keeps the built-in reservation", () => {
  // The pricing review is offered, but this person may not read its full record.
  const unread = { offered: [ticket.definition, pricing.definition], types: [ticket] };
  assert.equal(ui.isCertifiedDraft({ id: "finance-acr-demo-v1" }, unread), true);
  assert.equal(ui.isCertifiedDraft({ id: "service-brief" }, unread), false);
});

test("until the offered types are read, only the built-in reservation counts", () => {
  assert.equal(ui.isCertifiedDraft({ id: "finance-acr-demo-v1" }, null), true);
  assert.equal(ui.isCertifiedDraft({ id: "ticket-desk" }, null), false);
  for (const spec of [null, undefined, { id: "" }, { id: 7 }])
    assert.equal(ui.isCertifiedDraft(spec, catalog), false, String(spec?.id));
});

test("a pin that is not an object does not make a draft certified", () => {
  for (const certified_type of [null, "ticket-review", 1, []])
    assert.equal(
      ui.isCertifiedDraft({ id: "ticket-desk", certified_type }, catalog),
      false,
      JSON.stringify(certified_type),
    );
});

test("an analyst may edit and submit a typed draft but not an uncertified one", () => {
  const analyst = ["read", "author", "publish"];
  const typed = ui.authoringRights(analyst, {
    certified: ui.isCertifiedDraft({ id: "ticket-desk", certified_type: pin }, catalog),
  });
  assert.equal(typed.canAuthor, true);
  assert.equal(typed.canPublish, true);
  const other = ui.authoringRights(analyst, {
    certified: ui.isCertifiedDraft({ id: "service-brief" }, catalog),
  });
  assert.equal(other.canAuthor, false);
  assert.equal(other.certifiedOnly, true);
});

test("an import of a pinned workflow is allowed for an analyst", () => {
  const analyst = ["read", "author", "publish"];
  assert.equal(ui.importRefusal(analyst, "ticket-desk", true), null);
  assert.equal(
    ui.importRefusal(analyst, "ticket-desk", false),
    "Your role can build certified workflow types only, so this workflow cannot be imported.",
  );
  assert.equal(ui.importRefusal(["read"], "ticket-desk", true), "Your role cannot import workflows.");
});

test("the type of a draft is the offered type its pin or reservation names", () => {
  assert.equal(ui.draftType(catalog, { id: "ticket-desk", certified_type: pin }), ticket);
  assert.equal(ui.draftType(catalog, { id: "finance-acr-demo-v1" }), pricing);
  assert.equal(ui.draftType(catalog, { id: "service-brief" }), undefined);
  // A pin of another definition of the type is not this offered type.
  assert.equal(
    ui.draftType(catalog, {
      id: "ticket-desk",
      certified_type: { ...pin, digest: "c".repeat(64) },
    }),
    undefined,
  );
  assert.equal(ui.draftType(null, { id: "ticket-desk", certified_type: pin }), undefined);
});

test("the offered types are read once each, and a type that cannot be read is left out", async () => {
  const asked = [];
  const answers = {
    "/workflow-types": [
      { id: "ticket-review", version: 1, label: "Ticket review", noun: "ticket review", description: "", pin },
      { id: "pricing-review", version: 1, label: "Pricing change review", noun: "pricing review", description: "", pin: pricingPin },
    ],
    "/workflow-types/ticket-review": ticket,
  };
  const api = async (path) => {
    asked.push(path);
    if (path in answers) return answers[path];
    throw new Error("unavailable");
  };
  const read = await ui.readTypeCatalog(api);
  assert.deepEqual(asked.sort(), [
    "/workflow-types",
    "/workflow-types/pricing-review",
    "/workflow-types/ticket-review",
  ]);
  assert.deepEqual(read.offered.map((item) => item.id), ["ticket-review", "pricing-review"]);
  assert.deepEqual(read.types, [ticket]);
  await assert.rejects(ui.readTypeCatalog(async () => { throw new Error("offline"); }));
});

test("type reads belong to one identity, and only the latest read for it counts", () => {
  let state = ui.noTypeReads;
  state = ui.startTypeRead(state, "lab:analyst", 1);
  assert.equal(state.status, "loading");
  state = ui.startTypeRead(state, "lab:analyst", 2);
  // The later read answers first; the earlier answer, arriving after it, is ignored.
  state = ui.finishTypeRead(state, "lab:analyst", 2, { catalog });
  state = ui.finishTypeRead(state, "lab:analyst", 1, { catalog: { offered: [], types: [] } });
  assert.equal(ui.catalogFor(state, "lab:analyst"), catalog);
  assert.equal(state.status, "read");
  // Another identity sees nothing of the first identity's types.
  assert.equal(ui.catalogFor(state, "lab:reviewer"), null);
  const next = ui.startTypeRead(state, "lab:reviewer", 3);
  assert.equal(next.status, "loading");
  assert.equal(ui.catalogFor(next, "lab:reviewer"), null);
  // A late answer for the first identity does not land on the second.
  assert.equal(ui.finishTypeRead(next, "lab:analyst", 2, { catalog }), next);
});

test("a failed read is told apart from one still loading", () => {
  let state = ui.startTypeRead(ui.noTypeReads, "lab:analyst", 1);
  state = ui.finishTypeRead(state, "lab:analyst", 1, { failed: true });
  assert.equal(state.status, "failed");
  // Reading again after a failure is loading again.
  assert.equal(ui.startTypeRead(state, "lab:analyst", 2).status, "loading");
  // A read again after success keeps what was read while it runs.
  const read = ui.finishTypeRead(ui.startTypeRead(state, "lab:analyst", 2), "lab:analyst", 2, { catalog });
  const again = ui.startTypeRead(read, "lab:analyst", 3);
  assert.equal(again.status, "read");
  assert.equal(ui.catalogFor(again, "lab:analyst"), catalog);
});

test("a pinned draft opens only once its type is resolved for the person signed in", () => {
  const pinned = { id: "ticket-desk", certified_type: pin };
  const loading = ui.startTypeRead(ui.noTypeReads, "lab:analyst", 1);
  const read = ui.finishTypeRead(loading, "lab:analyst", 1, { catalog });
  const failed = ui.finishTypeRead(loading, "lab:analyst", 1, { failed: true });
  const other = ui.finishTypeRead(loading, "lab:analyst", 1, {
    catalog: { offered: [pricing.definition], types: [pricing] },
  });
  assert.equal(ui.pinnedView(pinned, loading, "lab:analyst"), "loading");
  assert.equal(ui.pinnedView(pinned, read, "lab:analyst"), "typed");
  assert.equal(ui.pinnedView(pinned, failed, "lab:analyst"), "failed");
  assert.equal(ui.pinnedView(pinned, other, "lab:analyst"), "not-offered");
  // Read for someone else: still loading for this person.
  assert.equal(ui.pinnedView(pinned, read, "lab:reviewer"), "loading");
  // Drafts without a pin, and the pricing review, are not held back.
  assert.equal(ui.pinnedView({ id: "plain" }, loading, "lab:analyst"), "none");
  assert.equal(ui.pinnedView({ id: "finance-acr-demo-v1", certified_type: pricingPin }, loading, "lab:analyst"), "none");
});
