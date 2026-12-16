import assert from "node:assert/strict";
import { readdirSync, readFileSync } from "node:fs";
import { test } from "node:test";

// The interface uses four type sizes (title, section, body, meta), three weights and no
// tracking beyond the title's; DESIGN.md defines the roles and tokens.css carries them.
const source = new URL("../src/", import.meta.url);
const files = (folder) =>
  readdirSync(folder, { withFileTypes: true }).flatMap((entry) =>
    entry.isDirectory()
      ? files(new URL(`${entry.name}/`, folder))
      : [new URL(entry.name, folder)],
  );
const all = files(source);
const stylesheets = all.filter(
  (file) => file.pathname.endsWith(".css") && !file.pathname.endsWith("/tokens.css"),
);
const components = all.filter((file) => /\.tsx?$/.test(file.pathname));
const role = "(title|section|body|meta)";

function declarations(property) {
  return stylesheets.flatMap((file) =>
    [...readFileSync(file, "utf8").matchAll(new RegExp(`(?<![\\w-])${property}:\\s*([^;]+);`, "g"))].map(
      (match) => ({ file: file.pathname.split("/src/")[1], value: match[1].trim() }),
    ),
  );
}

test("every font size is one of the four type roles", () => {
  const allowed = new RegExp(`^(var\\(--type-${role}-size\\)|inherit)$`);
  assert.deepEqual(
    declarations("font-size").filter(({ value }) => !allowed.test(value)),
    [],
  );
});

test("weights are regular, medium or strong", () => {
  const allowed = new RegExp(`^(400|500|600|inherit|var\\(--type-${role}-weight\\))$`);
  assert.deepEqual(
    declarations("font-weight").filter(({ value }) => !allowed.test(value)),
    [],
  );
});

test("tracking comes only from the type roles", () => {
  const allowed = new RegExp(`^(0|normal|var\\(--type-${role}-tracking\\))$`);
  assert.deepEqual(
    declarations("letter-spacing").filter(({ value }) => !allowed.test(value)),
    [],
  );
});

test("components use no off-scale type classes", () => {
  const offScale =
    /(?<![\w-])(text-(lg|xl|[2-9]xl|base|\[[^\]]+\])|font-(bold|semibold|extrabold|black|light|thin)|tracking-(?!normal)[\w[\].-]+|leading-(?!none)[\w[\].-]+)(?![\w-])/g;
  const found = components.flatMap((file) =>
    [...readFileSync(file, "utf8").matchAll(offScale)].map(
      (match) => `${file.pathname.split("/src/")[1]}: ${match[0]}`,
    ),
  );
  assert.deepEqual(found, []);
});
