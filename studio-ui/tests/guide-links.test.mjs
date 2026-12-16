import assert from "node:assert/strict";
import { readdirSync } from "node:fs";
import { test } from "node:test";
import {
  guideLink,
  guideLinks,
  guidesDirectory,
  guidesIndex,
} from "../src/guide-links.ts";

const guides = new URL("../../docs/guides/", import.meta.url);

test("every in-app guide link is a page under the guides directory", () => {
  assert.equal(guidesDirectory, "/guides");
  assert.equal(guidesIndex, "/guides/index.html");
  for (const link of guideLinks) {
    assert.match(link.href, /^\/guides\/[a-z-]+\.html$/);
    assert.ok(link.label.length > 0 && link.summary.length > 0);
    assert.equal(link.name.toLowerCase(), link.label.toLowerCase());
  }
  assert.equal(
    new Set(guideLinks.map((link) => link.id)).size,
    guideLinks.length,
  );
});

test("each guide in the repository has an in-app link, and each link has a guide", () => {
  const sources = readdirSync(guides)
    .filter((name) => name.endsWith(".md") && name !== "README.md")
    .map((name) => `/guides/${name.replace(/\.md$/, ".html")}`)
    .sort();
  assert.deepEqual(guideLinks.map((link) => link.href).sort(), sources);
});

test("a guide is found by its identifier, and an unknown identifier is refused", () => {
  assert.equal(guideLink("analyst").href, "/guides/analyst-guide.html");
  assert.equal(guideLink("sdk").href, "/guides/sdk-guide.html");
  assert.throws(() => guideLink("nothing"), /No guide/);
});
