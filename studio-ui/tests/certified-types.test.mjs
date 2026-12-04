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
/** An item of the types list, as the server gives it. */
const listed = (type) => ({
  id: type.definition.id,
  version: 1,
  label: type.definition.label,
  noun: type.definition.noun,
  description: "",
  workflow_id: type.definition.workflow_id,
  pin: type.pin,
});
const catalog = { offered: [listed(ticket), listed(pricing)], types: [ticket, pricing] };

test("a draft carrying a pin is certified", () => {
  assert.equal(ui.isCertifiedDraft({ id: "ticket-desk", certified_type: pin }, catalog), true);
  // A pinned draft stays certified while the offered types cannot be read; the server decides.
  assert.equal(ui.isCertifiedDraft({ id: "ticket-desk", certified_type: pin }, null), true);
});

test("a draft whose ID an offered type reserves is certified", () => {
  assert.equal(ui.isCertifiedDraft({ id: "finance-acr-demo-v1" }, catalog), true);
  assert.equal(ui.isCertifiedDraft({ id: "service-brief" }, catalog), false);
  // Reservation comes from the types: a catalog that no longer reserves the ID does not.
  const withoutPricing = { offered: [listed(ticket)], types: [ticket] };
  assert.equal(ui.isCertifiedDraft({ id: "finance-acr-demo-v1" }, withoutPricing), false);
});

test("an offered type whose record cannot be read keeps the built-in reservation", () => {
  // The pricing review is offered, but this person may not read its full record.
  const unread = { offered: [listed(ticket), listed(pricing)], types: [ticket] };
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

test("the types list is read alone; a type's full record is read only when needed", async () => {
  const asked = [];
  const api = async (path) => {
    asked.push(path);
    if (path === "/workflow-types") return [listed(ticket), listed(pricing)];
    throw new Error("unavailable");
  };
  const read = await ui.readTypeCatalog(api);
  assert.deepEqual(asked, ["/workflow-types"]);
  assert.deepEqual(read, { offered: [listed(ticket), listed(pricing)], types: [] });
  await assert.rejects(ui.readTypeCatalog(async () => { throw new Error("offline"); }));
  // One type's full record, read on its own.
  const one = await ui.readTypeDetail(async (path) => (asked.push(path), ticket), "ticket-review");
  assert.equal(one, ticket);
  assert.equal(asked.at(-1), "/workflow-types/ticket-review");
});

test("reservations come from the list, so a type whose record is unreadable still reserves", () => {
  // As for a rule owner, who may not read the pricing type's record.
  const listOnly = { offered: [listed(ticket), listed(pricing)], types: [] };
  assert.equal(ui.isCertifiedDraft({ id: "finance-acr-demo-v1" }, listOnly), true);
  assert.equal(ui.isCertifiedDraft({ id: "service-brief" }, listOnly), false);
  const withoutPricing = { offered: [listed(ticket)], types: [] };
  assert.equal(ui.isCertifiedDraft({ id: "finance-acr-demo-v1" }, withoutPricing), false);
});

test("the record needed for a draft is its pinned or reserving type's, if offered", () => {
  const listOnly = { offered: [listed(ticket), listed(pricing)], types: [] };
  assert.equal(ui.neededType(listOnly, { id: "ticket-desk", certified_type: pin }), "ticket-review");
  assert.equal(ui.neededType(listOnly, { id: "finance-acr-demo-v1" }), "pricing-review");
  assert.equal(ui.neededType(listOnly, { id: "plain" }), undefined);
  assert.equal(
    ui.neededType(listOnly, { id: "ticket-desk", certified_type: { ...pin, digest: "c".repeat(64) } }),
    undefined,
  );
  assert.equal(ui.neededType(null, { id: "ticket-desk", certified_type: pin }), undefined);
  // The New workflow dialog needs the types it offers beside the pricing review's own entry.
  assert.deepEqual(ui.dialogTypes(listOnly), ["ticket-review"]);
});

test("a type's record is added for the identity that read it, and its failure is told", () => {
  let state = ui.finishTypeRead(ui.startTypeRead(ui.noTypeReads, "lab:analyst", 1), "lab:analyst", 1, {
    catalog: { offered: [listed(ticket), listed(pricing)], types: [] },
  });
  const pinned = { id: "ticket-desk", certified_type: pin };
  // Listed, its record not yet read: still loading.
  assert.equal(ui.pinnedView(pinned, state, "lab:analyst"), "loading");
  const failed = ui.failTypeDetail(state, "lab:analyst", 1, "ticket-review");
  assert.equal(ui.pinnedView(pinned, failed, "lab:analyst"), "failed");
  // A record read for someone else is not added.
  assert.equal(ui.addTypeDetail(state, "lab:reviewer", 1, ticket), state);
  state = ui.addTypeDetail(state, "lab:analyst", 1, ticket);
  assert.equal(ui.pinnedView(pinned, state, "lab:analyst"), "typed");
  assert.equal(ui.draftType(ui.catalogFor(state, "lab:analyst"), pinned), ticket);
  // A newer read of the list keeps the records already read.
  const again = ui.finishTypeRead(ui.startTypeRead(state, "lab:analyst", 2), "lab:analyst", 2, {
    catalog: { offered: [listed(ticket), listed(pricing)], types: [] },
  });
  assert.equal(ui.draftType(ui.catalogFor(again, "lab:analyst"), pinned), ticket);
});

test("type reads belong to one identity, and only the latest read for it counts", () => {
  let state = ui.noTypeReads;
  state = ui.startTypeRead(state, "lab:analyst", 1);
  assert.equal(state.status, "loading");
  state = ui.startTypeRead(state, "lab:analyst", 2);
  // The later read answers first; the earlier answer, arriving after it, is ignored.
  state = ui.finishTypeRead(state, "lab:analyst", 2, { catalog });
  state = ui.finishTypeRead(state, "lab:analyst", 1, { catalog: { offered: [], types: [] } });
  assert.deepEqual(ui.catalogFor(state, "lab:analyst"), catalog);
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
  assert.deepEqual(ui.catalogFor(again, "lab:analyst"), catalog);
});

test("a pinned draft opens only once its type is resolved for the person signed in", () => {
  const pinned = { id: "ticket-desk", certified_type: pin };
  const loading = ui.startTypeRead(ui.noTypeReads, "lab:analyst", 1);
  const read = ui.finishTypeRead(loading, "lab:analyst", 1, { catalog });
  const failed = ui.finishTypeRead(loading, "lab:analyst", 1, { failed: true });
  const other = ui.finishTypeRead(loading, "lab:analyst", 1, {
    catalog: { offered: [listed(pricing)], types: [pricing] },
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

test("a type's record is accepted only for the latest list read that still offers its pin", () => {
  const listed2 = { offered: [listed(ticket), listed(pricing)], types: [] };
  const read = ui.finishTypeRead(ui.startTypeRead(ui.noTypeReads, "lab:analyst", 1), "lab:analyst", 1, {
    catalog: listed2,
  });
  // A newer list omits the ticket review; the record read for the older list then arrives.
  const newer = ui.finishTypeRead(ui.startTypeRead(read, "lab:analyst", 2), "lab:analyst", 2, {
    catalog: { offered: [listed(pricing)], types: [] },
  });
  const pinned = { id: "ticket-desk", certified_type: pin };
  assert.equal(ui.pinnedView(pinned, newer, "lab:analyst"), "not-offered");
  assert.equal(ui.addTypeDetail(newer, "lab:analyst", 1, ticket), newer, "an older read's record");
  assert.equal(ui.addTypeDetail(newer, "lab:analyst", 2, ticket), newer, "a type no longer offered");
  assert.equal(ui.failTypeDetail(newer, "lab:analyst", 1, "ticket-review"), newer);
  assert.equal(ui.pinnedView(pinned, newer, "lab:analyst"), "not-offered");
  // While a newer list is still being read, an older read's record is not taken either.
  const reading = ui.startTypeRead(read, "lab:analyst", 3);
  assert.equal(ui.addTypeDetail(reading, "lab:analyst", 1, ticket), reading);
  // A record whose pin differs from the one offered is not taken.
  const other = { ...ticket, pin: { ...pin, digest: "e".repeat(64) } };
  assert.equal(ui.addTypeDetail(read, "lab:analyst", 1, other), read);
  // The record for the latest list that offers exactly its pin is.
  assert.equal(ui.pinnedView(pinned, ui.addTypeDetail(read, "lab:analyst", 1, ticket), "lab:analyst"), "typed");
});
