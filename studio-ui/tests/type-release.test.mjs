// A typed workflow's versions use the pricing release panel with the type's own evidence.
import assert from "node:assert/strict";
import { test } from "node:test";
import { build } from "../node_modules/esbuild/lib/main.js";

const root = new URL("..", import.meta.url).pathname;
const {
  outputFiles: [bundle],
} = await build({
  stdin: {
    contents: `
      export * from "./src/version-status.ts";
      export * from "./src/PricingRelease.tsx";
      export * from "./src/TypeCases.tsx";
      export { createElement as h } from "react";
      export { renderToStaticMarkup } from "react-dom/server.node";
    `,
    resolveDir: root,
    loader: "tsx",
  },
  absWorkingDir: root,
  tsconfig: `${root}tsconfig.json`,
  bundle: true,
  platform: "node",
  format: "esm",
  write: false,
  loader: { ".css": "empty" },
  define: { "process.env.NODE_ENV": '"production"' },
  logLevel: "silent",
  external: ["node:*", "util", "stream", "crypto", "async_hooks", "buffer"],
  banner: {
    js: `import { createRequire as __cr } from "node:module"; const require = __cr(${JSON.stringify(root)});`,
  },
});
const ui = await import(
  `data:text/javascript;base64,${Buffer.from(bundle.contents).toString("base64")}`
);
const text = (html) => html.replace(/<[^>]+>/g, " ").replace(/\s+/g, " ");

const governance = (status, authors = ["analyst"]) => ({
  release_digest: "d".repeat(64),
  authors,
  publisher: "analyst",
  published_at: "2026-12-04T17:50:00Z",
  status,
  changed_by: null,
  changed_at: null,
});

test("a person who cannot activate a submitted version is told why", () => {
  assert.equal(
    ui.activationNote(false, "analyst", governance("published")),
    "Your role cannot activate versions. A release owner activates this version after reading its evidence.",
  );
  assert.equal(
    ui.activationNote(true, "analyst", governance("published")),
    "You wrote or submitted this version, so another person must activate it.",
  );
  // Someone who may activate it, or a version that is not waiting, needs no note.
  assert.equal(ui.activationNote(true, "release-owner", governance("published")), null);
  assert.equal(ui.activationNote(false, "analyst", governance("active")), null);
  assert.equal(ui.activationNote(false, "analyst", null), null);
});

test("the evidence of a typed version shows the type's results, summary and access", () => {
  const evidence = {
    release_id: "rel_1",
    workflow_id: "ticket-desk",
    version: 1,
    release_digest: "d".repeat(64),
    revision: 2,
    cases: [],
    run: {
      mode: "synthetic/offline",
      revision: 2,
      results_digest: "r".repeat(64),
      ran_by: "analyst",
      ran_at: "2026-12-04T17:49:00Z",
      results: [
        {
          name: "aging-ticket",
          passed: true,
          action: "approve",
          expected_outcome: "approved",
          actual_outcome: "approved",
          status: "completed",
          failures: [],
          expected: { queue: "urgent" },
          observed: { queue: "urgent" },
        },
      ],
    },
    confirmation: {
      revision: 2,
      results_digest: "r".repeat(64),
      summary_digest: "s".repeat(64),
      confirmed_by: "analyst",
      confirmed_at: "2026-12-04T17:49:30Z",
    },
    summary: {
      name: "Ticket desk",
      description: "",
      reads: [],
      ai_drafts: [],
      rules: [],
      decides: [],
      saves: [],
      access: [],
      blocks: [],
      connections: [],
      digest: "s".repeat(64),
    },
    access: ["“Draft ticket brief” reads severity, queue through the scripted-model connection"],
    recorded_at: "2026-12-04T17:50:00Z",
  };
  const observed = [{ name: "queue", label: "Queue", path: ["queue"], choices: [] }];
  const html = ui.renderToStaticMarkup(
    ui.h(ui.ReleaseEvidenceView, {
      evidence,
      governance: governance("published"),
      results: (run) => ui.h(ui.TypeCaseResults, { run, observed }),
    }),
  );
  const shown = text(html);
  assert.match(shown, /Queue/);
  assert.match(shown, /urgent \(expected urgent\)/);
  assert.match(shown, /Summary confirmed by analyst at 2026-12-04T17:49:30Z/);
  assert.match(shown, /reads severity, queue through the scripted-model connection/);
  // The pricing review's own columns are not shown for another type.
  assert.doesNotMatch(shown, /Rules chose/);
});

test("Activate is not offered on a typed version to a person who wrote or submitted it", () => {
  const published = governance("published", ["analyst"]);
  assert.equal(ui.activationOffered(true, { subject: "release-owner" }, published), true);
  assert.equal(ui.activationOffered(true, { subject: "analyst" }, published), false);
  assert.equal(ui.activationOffered(false, { subject: "release-owner" }, published), false);
  // The pricing review's panel is unchanged: without a type, what was visible stays visible.
  assert.equal(ui.activationOffered(true, undefined, published), true);
});

test("a typed version's submitter who is not among its authors is not offered Activate either", () => {
  // The governance record keeps the authors and the submitter apart.
  const submitted = { ...governance("published", ["analyst"]), publisher: "developer" };
  assert.equal(ui.activationOffered(true, { subject: "developer" }, submitted), false);
  assert.equal(
    ui.activationNote(true, "developer", submitted),
    "You wrote or submitted this version, so another person must activate it.",
  );
  assert.equal(ui.activationOffered(true, { subject: "release-owner" }, submitted), true);
  assert.equal(ui.activationNote(true, "release-owner", submitted), null);
});

test("a person who only confirmed a version's cases and summary is not offered Activate", () => {
  // The release owner neither wrote nor submitted it, but confirmed its evidence.
  const published = governance("published", ["analyst"]);
  assert.equal(
    ui.activationOffered(true, { subject: "release-owner" }, published, "release-owner"),
    false,
  );
  assert.equal(
    ui.activationNote(true, "release-owner", published, "release-owner"),
    "You confirmed this version's cases and summary, so another person must activate it.",
  );
  // Someone else may activate it; an author is still told the author's reason.
  assert.equal(ui.activationOffered(true, { subject: "reviewer" }, published, "release-owner"), true);
  assert.equal(ui.activationNote(true, "reviewer", published, "release-owner"), null);
  assert.equal(
    ui.activationNote(true, "analyst", published, "analyst"),
    "You wrote or submitted this version, so another person must activate it.",
  );
  // The pricing review's panel bars its confirmer the same way.
  assert.equal(ui.activationOffered(true, { subject: "analyst" }, published, "analyst"), false);
  assert.equal(ui.confirmedIt("analyst", "analyst"), true);
  assert.equal(ui.confirmedIt("release-owner", "analyst"), false);
  // No confirmer read yet, or an empty one, bars no one by itself.
  assert.equal(ui.activationOffered(true, { subject: "release-owner" }, published, null), true);
  assert.equal(ui.activationOffered(true, { subject: "" }, published, ""), true);
});

test("the release panel hides Activate from the person who confirmed the version", () => {
  const evidence = {
    release_id: "rel_1",
    workflow_id: "pricing-review",
    version: 1,
    release_digest: "d".repeat(64),
    revision: 1,
    cases: [],
    run: {},
    confirmation: { confirmed_by: "release-owner", confirmed_at: "2026-12-04T17:49:30Z" },
    summary: {},
    access: [],
    recorded_at: "2026-12-04T17:49:40Z",
  };
  assert.equal(ui.activateVisible(true, governance("published"), evidence), true);
  assert.equal(
    ui.activationOffered(
      ui.activateVisible(true, governance("published"), evidence),
      { subject: evidence.confirmation.confirmed_by },
      governance("published"),
      evidence.confirmation.confirmed_by,
    ),
    false,
  );
});

test("on the pricing panel too, an editor or submitter is not offered Activate", () => {
  const published = governance("published", ["analyst"]);
  // Told who is on screen, the pricing panel follows the server's rule for every barred person.
  assert.equal(ui.activationOffered(true, { subject: "analyst" }, published, "release-owner"), false);
  assert.equal(
    ui.activationOffered(true, { subject: "developer" }, { ...published, publisher: "developer" }, null),
    false,
  );
  assert.equal(ui.activationOffered(true, { subject: "release-owner" }, published, "analyst"), true);
  // Activate is offered only from the state the lifecycle table allows, with the right.
  const evidence = { release_digest: "d".repeat(64), confirmation: { confirmed_by: "analyst" } };
  assert.equal(ui.activateVisible(true, governance("published"), evidence), true);
  assert.equal(ui.activateVisible(true, governance("active"), evidence), false);
  assert.equal(ui.activateVisible(true, governance("declined"), evidence), false);
  assert.equal(ui.activateVisible(false, governance("published"), evidence), false);
});
