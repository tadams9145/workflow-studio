// S2 browser check: an analyst builds the pricing review from an empty canvas,
// and each forbidden change is refused on its block by the real validator.
// Catalog, blueprint and validation come from the Studio app in-process (FastAPI TestClient,
// no socket): a short Python helper seeds a throwaway store, signs in the
// analyst, registers one draft operation of theirs, and answers one request.
import assert from "node:assert/strict";
import { execFile } from "node:child_process";
import { fileURLToPath } from "node:url";
import { promisify } from "node:util";
import tailwindcss from "@tailwindcss/vite";
import { chromium } from "playwright";
import { build } from "vite";

const fromHere = (path) => fileURLToPath(new URL(path, import.meta.url));
const python =
  process.env.STUDIO_FIXTURE_PYTHON || fromHere("../../.venv/bin/python");
const MINE = "analyst.lookup.v1";
const helper = `
import json, os, pathlib, secrets, sys, tempfile
os.environ["STUDIO_STORE_MAC_KEY"] = secrets.token_hex(32)  # throwaway store only
os.environ.pop("STUDIO_STORE_MAC_KEY_FILE", None)
from fastapi.testclient import TestClient
from workflow_studio_server import demo_identities, fixtures
from workflow_studio_server.api import create_app
from workflow_studio_server.runtime import Studio

method, path = sys.argv[1], sys.argv[2]
body = sys.stdin.read() or None
with tempfile.TemporaryDirectory() as folder:
    studio = Studio(pathlib.Path(folder) / "canvas.sqlite")
    try:
        demo_identities.seed_demo(studio, "lab")
        app = create_app(studio)
        with TestClient(app) as client:
            token, session = app.state.sessions.mint("lab", "analyst")
            client.cookies.set("studio_session", token)
            client.headers["x-studio-csrf"] = session["csrf"]
            own = fixtures.operations()[0].model_dump(mode="json")
            own.update(id=${JSON.stringify(MINE)}, label="My price lookup")
            assert client.post("/api/operations", json=own).json()["status"] == "draft"
            response = client.request(
                method, path, content=body, headers={"Content-Type": "application/json"}
            )
            print(json.dumps({"status": response.status_code, "body": response.json()}))
    finally:
        studio.close()
`;
const run = promisify(execFile);
async function server(method, path, body) {
  const child = run(python, ["-c", helper, method, path], {
    cwd: fromHere("../../"),
    encoding: "utf8",
    timeout: 60000,
    maxBuffer: 8 * 1024 * 1024,
  });
  child.child.stdin.end(body ?? "");
  const { stdout } = await child;
  return JSON.parse(stdout);
}
const [{ body: blueprint }, { body: catalog }] = await Promise.all([
  server("GET", "/api/pricing-review/blueprint"),
  server("GET", "/api/catalog"),
]);
assert.equal(
  catalog.find((item) => item.operation.id === MINE).status,
  "draft",
);

const harness = `
import { createElement as h, useCallback, useEffect, useState } from "react";
import { createRoot } from "react-dom/client";
import { PricingCanvas } from "/src/PricingCanvas.tsx";
import { NewWorkflowDialog } from "/src/NewWorkflowDialog.tsx";
import "/src/styles.css";

function Harness() {
  const [catalog, setCatalog] = useState(null);
  const [open, setOpen] = useState(true);
  const [started, setStarted] = useState(false);
  const api = useCallback(async (path, method = "GET", body) => {
    const response = await fetch("/api" + path, {
      method,
      headers: { "Content-Type": "application/json" },
      body: body === undefined ? undefined : typeof body === "string" ? body : JSON.stringify(body),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.message || "Request failed.");
    return data;
  }, []);
  useEffect(() => {
    void api("/catalog").then(setCatalog);
  }, [api]);
  // Stands in for the cases panel, which hands the canvas one case's recorded steps.
  const [path, setPath] = useState(null);
  useEffect(() => {
    window.showCasePath = setPath;
  }, []);
  return h("main", null,
    h(NewWorkflowDialog, {
      open, busy: false, error: "", onOpenChange: setOpen,
      restoreFocus: () => {},
      onCreate: () => { throw new Error("blank workflow chosen"); },
      onCreatePricing: () => { setOpen(false); setStarted(true); },
    }),
    started && catalog && h(PricingCanvas, {
      api, catalog, editable: true, path, onClearPath: () => setPath(null),
      onSave: (spec) => api("/workflows/" + spec.id, "PUT", { spec, revision: 0 }),
    }));
}
createRoot(document.getElementById("root")).render(h(Harness));
`;
const { output } = await build({
  root: fromHere("../"),
  configFile: false,
  plugins: [
    tailwindcss(),
    {
      name: "pricing-harness",
      resolveId: (id) =>
        id === "pricing-harness" ? "\0pricing-harness" : null,
      load: (id) => (id === "\0pricing-harness" ? harness : null),
    },
  ],
  resolve: { alias: { "@": fromHere("../src") } },
  esbuild: { jsx: "automatic" },
  logLevel: "warn",
  build: { write: false, rollupOptions: { input: "pricing-harness" } },
});
const origin = "http://127.0.0.1:45921";
const assets = new Map(output.map((file) => [`/${file.fileName}`, file]));
const tags = output.map((file) =>
  file.fileName.endsWith(".css")
    ? `<link rel="stylesheet" href="/${file.fileName}">`
    : file.type === "chunk" && file.isEntry
      ? `<script type="module" src="/${file.fileName}"></script>`
      : "",
);

const browser = await chromium.launch({
  executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
  args: [
    "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
    "--proxy-server=http://127.0.0.1:1",
    "--proxy-bypass-list=127.0.0.1",
    "--disable-quic",
  ],
});

try {
  const context = await browser.newContext({
    viewport: { width: 1440, height: 1100 },
    serviceWorkers: "block",
  });
  const unexpected = [];
  const errors = [];
  const validations = [];
  const saves = [];
  await context.routeWebSocket("**/*", (socket) => {
    unexpected.push(`WebSocket ${socket.url()}`);
    socket.close();
  });
  await context.route("**/*", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const method = request.method();
    if (url.origin === origin && !url.search) {
      if (method === "GET" && url.pathname === "/") {
        return route.fulfill({
          contentType: "text/html",
          body: `<!doctype html><html lang="en"><meta charset="utf-8"><title>Pricing canvas fixture</title>${tags.join("")}<div id="root"></div></html>`,
        });
      }
      const file = assets.get(url.pathname);
      if (method === "GET" && file) {
        return route.fulfill({
          contentType: url.pathname.endsWith(".css")
            ? "text/css"
            : "text/javascript",
          body: file.type === "chunk" ? file.code : file.source,
        });
      }
      if (method === "GET" && url.pathname === "/api/pricing-review/blueprint")
        return route.fulfill({ json: blueprint });
      if (method === "GET" && url.pathname === "/api/catalog")
        return route.fulfill({ json: catalog });
      if (method === "POST" && url.pathname === "/api/validate") {
        const answer = await server("POST", url.pathname, request.postData());
        validations.push({ spec: request.postDataJSON(), ...answer });
        return route.fulfill({ status: answer.status, json: answer.body });
      }
      if (
        method === "PUT" &&
        url.pathname === `/api/workflows/${blueprint.workflow.id}`
      ) {
        saves.push(request.postDataJSON());
        return route.fulfill({
          json: { spec: saves.at(-1).spec, revision: 1 },
        });
      }
    }
    unexpected.push(`${method} ${request.url()}`);
    return route.abort();
  });

  const page = await context.newPage();
  page.on("pageerror", (error) => errors.push(error.message));
  await page.goto(origin);

  // The dialog offers the pricing review type and hides the free-form ID.
  const dialog = page.getByRole("dialog", { name: "New workflow" });
  await dialog.getByRole("radio", { name: "Pricing change review" }).check();
  assert.equal(await dialog.getByLabel("Workflow ID").count(), 0);
  await dialog.getByRole("button", { name: "Open pricing canvas" }).click();

  const canvas = page.getByRole("region", { name: "Pricing review canvas" });
  await canvas.getByText("The canvas is empty.").waitFor();
  // The workflow's name is the page's title, so the canvas does not repeat it. The
  // toolbar says where the draft stands in words, and those words are not announcements.
  const toolbar = canvas.locator(".pricing-toolbar");
  assert.deepEqual(
    await canvas.getByRole("heading", { level: 2 }).allInnerTexts(),
    ["Build"],
  );
  assert.equal(
    await canvas
      .getByRole("heading", { name: blueprint.workflow.name, exact: true })
      .count(),
    0,
  );
  const checkState = toolbar.locator("[data-check-state]");
  const states = async () => [
    await checkState.getAttribute("data-check-state"),
    (await checkState.innerText()).trim(),
  ];
  assert.deepEqual(await states(), ["unchecked", "Not checked yet"]);
  // Whether the draft is saved is said once, in the page header, not here as well.
  assert.equal(await toolbar.locator(".state-chip").count(), 1);
  assert.equal(
    await toolbar.locator("[data-check-state]").evaluateAll(
      (chips) =>
        chips.filter((chip) => chip.closest("[role=status], [aria-live]"))
          .length,
    ),
    0,
    "the state words are not a second announcement",
  );
  const problemList = canvas.getByRole("list", { name: "Problems to fix" });
  assert.equal(await problemList.count(), 0);
  // With nothing to undo the two buttons say so and can still be reached.
  const undoButton = canvas.getByRole("button", {
    name: "Undo last edit",
    exact: true,
  });
  const redoButton = canvas.getByRole("button", {
    name: "Redo last edit",
    exact: true,
  });
  for (const control of [undoButton, redoButton]) {
    assert.equal(await control.getAttribute("aria-disabled"), "true");
    assert.equal(await control.evaluate((node) => node.disabled), false);
  }
  // Canvas and Block list are one two-part switch.
  const viewSwitch = canvas.getByRole("group", { name: "Builder view" });
  assert.match(await viewSwitch.getAttribute("class"), /\bsegmented\b/);
  assert.deepEqual(
    await viewSwitch
      .getByRole("button")
      .evaluateAll((buttons) =>
        buttons.map((b) => [b.innerText, b.getAttribute("aria-pressed")]),
      ),
    [
      ["Canvas", "true"],
      ["Block list", "false"],
    ],
  );
  // Forced colours remove the chosen half's fill, so it takes the system's highlight.
  await page.emulateMedia({ forcedColors: "active" });
  const forcedSwitch = await viewSwitch.evaluate((group) => {
    // The colour change eases; read where it settles.
    for (const easing of document.getAnimations()) easing.finish();
    const probe = document.createElement("span");
    document.body.append(probe);
    const system = (name) => {
      probe.style.color = name;
      return getComputedStyle(probe).color;
    };
    const look = (node) => {
      const style = getComputedStyle(node);
      return [style.backgroundColor, style.color];
    };
    const [chosen, other] = group.querySelectorAll("button");
    const shown = {
      highlight: [system("Highlight"), system("HighlightText")],
      chosen: look(chosen),
      other: look(other),
    };
    probe.remove();
    return shown;
  });
  await page.emulateMedia({ forcedColors: "none" });
  assert.deepEqual(
    forcedSwitch.chosen,
    forcedSwitch.highlight,
    `the chosen view takes the highlight under forced colours: ${JSON.stringify(forcedSwitch)}`,
  );
  assert.notDeepEqual(forcedSwitch.other, forcedSwitch.highlight);
  const palette = canvas.getByRole("complementary", {
    name: "Blocks you can add",
  });
  assert.deepEqual(await palette.getByRole("button").allTextContents(), [
    "Add Condition",
    "Add In-flight check",
    "Add Finance rules",
    "Add AI summary (draft)",
    "Add Review",
    "Add Save result",
    "Add My price lookup",
  ]);
  const paletteText = await palette.innerText();
  for (const hidden of [
    "Custom logic",
    "Subworkflow",
    "extension",
    ".v1",
    "JSON",
  ])
    assert.ok(!paletteText.includes(hidden), hidden);
  assert.match(paletteText, /release owner must approve/);

  await canvas.getByRole("button", { name: "Check with server" }).click();
  await canvas
    .getByRole("alert")
    .getByText("Place at least one block on the canvas")
    .waitFor();
  assert.equal(validations.length, 0);

  const add = (label) =>
    palette.getByRole("button", { name: `Add ${label}` }).click();
  const inspector = canvas.getByRole("complementary", {
    name: "Block settings",
  });
  const label = (role) =>
    blueprint.workflow.nodes.find((n) =>
      role === "summary"
        ? n.operation === "model.summary.v1"
        : role === "rules"
          ? n.operation?.endsWith(".assess.v1")
          : role === "in_flight"
            ? n.operation?.endsWith("opa-in-flight.v1")
            : n.kind === (role === "save" ? "publish" : role),
    ).label;
  const select = (role, nth = 0) =>
    inspector
      .getByRole("button", {
        name: new RegExp(`^${label(role).replace(/[?.]/g, "\\$&")}`),
      })
      .nth(nth)
      .click();
  const connect = async (from, to, port) => {
    await select(from);
    if (port)
      await inspector
        .getByLabel("From", { exact: true })
        .selectOption({ label: port });
    await inspector
      .getByLabel("To", { exact: true })
      .selectOption({ label: label(to) });
    await inspector
      .getByRole("button", { name: "Connect", exact: true })
      .click();
  };
  const disconnect = async (from, to) => {
    await select(from);
    await inspector
      .getByRole("button", { name: `Remove connection to ${label(to)}` })
      .click();
  };
  const remove = async (role, nth = 0) => {
    await select(role, nth);
    await inspector.getByRole("button", { name: "Remove block" }).click();
  };
  const check = async () => {
    const before = validations.length;
    const response = page.waitForResponse((r) =>
      r.url().endsWith("/api/validate"),
    );
    await canvas.getByRole("button", { name: "Check with server" }).click();
    await response;
    await page.waitForFunction(() =>
      [...document.querySelectorAll(".pricing-actions button")].every(
        (b) => !b.disabled,
      ),
    );
    assert.equal(validations.length, before + 1);
    const answer = validations.at(-1);
    assert.equal(answer.status, 200, JSON.stringify(answer.body));
    return { spec: answer.spec, issues: answer.body.issues };
  };
  const accepted = async () => {
    const result = await check();
    assert.deepEqual(result.issues, []);
    await canvas
      .getByText("The server accepted this pricing review.")
      .waitFor();
    assert.equal(await canvas.getByRole("alert").count(), 0);
    assert.deepEqual(await states(), ["accepted", "Accepted by the server"]);
    assert.equal(await problemList.count(), 0);
    return result.spec;
  };
  const idOf = (spec, role, nth = 0) =>
    spec.nodes.filter((n) => n.label === label(role))[nth].id;
  const block = (id) => page.locator(`[data-block-id="${id}"]`);
  // The first issue is the pricing-review refusal, named and placed by the server.
  const refused = async (code, where) => {
    const { spec, issues } = await check();
    const node_id = where && where(spec);
    assert.deepEqual([issues[0].code, issues[0].node_id], [code, node_id]);
    const message = issues[0].message;
    assert.ok(!/block-[0-9a-f]{8}|\.v1\b/.test(message), message);
    if (node_id) {
      await block(node_id).getByText(message).waitFor();
      assert.match(await block(node_id).getAttribute("class"), /is-invalid/);
      // Every problem on a block is listed above the canvas, named by its block, and
      // choosing one selects that block without moving the keyboard off the list.
      const onBlocks = issues.filter((issue) =>
        spec.nodes.some((n) => n.id === issue.node_id),
      );
      assert.equal(await problemList.getByRole("button").count(), onBlocks.length);
      const named = spec.nodes.find((n) => n.id === node_id).label;
      const entry = problemList
        .getByRole("button")
        .filter({ hasText: message })
        .first();
      assert.ok((await entry.innerText()).startsWith(named));
      assert.equal(await problemList.locator("[role=alert]").count(), 0);
      await inspector.getByRole("button").first().click();
      await entry.focus();
      await page.keyboard.press("Enter");
      await page.waitForFunction(
        (id) =>
          document
            .querySelector(`[data-block-id="${id}"]`)
            ?.classList.contains("is-selected"),
        node_id,
      );
      assert.equal(
        await entry.evaluate((node) => node === document.activeElement),
        true,
      );
      await inspector.getByRole("alert").getByText(message).waitFor();
      if (!problemsChecked) {
        problemsChecked = true;
        assert.deepEqual(await axeOn([".pricing-toolbar"], [".pricing-problems"]), []);
      }
      await select(
        Object.keys(roleLabels).find(
          (role) =>
            spec.nodes.find((n) => n.id === node_id).label === label(role),
        ),
        spec.nodes
          .filter(
            (n) => n.label === spec.nodes.find((m) => m.id === node_id).label,
          )
          .findIndex((n) => n.id === node_id),
      );
      await inspector.getByRole("alert").getByText(message).waitFor();
    } else {
      await canvas
        .getByRole("alert")
        .filter({ has: page.getByRole("list", { name: "Workflow problems" }) })
        .getByText(message)
        .waitFor();
    }
    assert.deepEqual(await states(), [
      "problems",
      `${issues.length} problem${issues.length === 1 ? "" : "s"}`,
    ]);
    return { spec, message };
  };
  let problemsChecked = false;
  const axeOn = async (...include) => {
    await page.addScriptTag({
      path: fromHere("../node_modules/axe-core/axe.min.js"),
    });
    return page.evaluate(async (include) => {
      const result = await window.axe.run(
        { include },
        { runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] },
      );
      return result.violations.map(({ id }) => id);
    }, include);
  };
  const roleLabels = {
    condition: "Condition",
    in_flight: "In-flight check",
    rules: "Finance rules",
    summary: "AI summary (draft)",
    review: "Review",
    save: "Save result",
  };

  // The next block can be added from an exit of the selected block in one step: it is
  // placed, connected and selected, the canvas says so, and one Undo takes both back.
  {
    await add("Condition");
    await select("condition");
    const next = inspector.getByRole("group", { name: "Add the next block" });
    const exit = next.getByLabel("Exit to continue from", { exact: true });
    const adding = next.getByLabel("Block to add", { exact: true });
    assert.deepEqual(await exit.locator("option").allInnerTexts(), [
      "Yes",
      "No",
    ]);
    assert.deepEqual(
      await adding.locator("option").allInnerTexts(),
      (await palette.getByRole("button").evaluateAll((buttons) =>
        buttons.filter((b) => !b.disabled).map((b) => b.innerText),
      )).map((text) => text.replace(/^Add /, "")),
    );
    await exit.selectOption({ label: "No" });
    await adding.selectOption({ label: "Finance rules" });
    await next.getByRole("button", { name: "Add and connect" }).focus();
    await page.keyboard.press("Enter");
    await page.waitForFunction(
      () => document.querySelectorAll(".react-flow__edge").length === 1,
    );
    assert.equal(await page.locator("[data-block-id]").count(), 2);
    assert.equal(
      (await canvas.locator(".pricing-status [role=status]").innerText()).trim(),
      `Added ${label("rules")} and connected ${label("condition")} to ${label("rules")} via No.`,
    );
    // The controls that were used have gone with the old selection: focus is on the
    // new block's settings, and the new block is the one selected.
    const heading = inspector.getByRole("heading", {
      name: label("rules"),
      exact: true,
    });
    assert.equal(
      await heading.evaluate((node) => node === document.activeElement),
      true,
    );
    assert.equal(
      await inspector
        .getByRole("button", { name: label("rules"), exact: true })
        .getAttribute("aria-pressed"),
      "true",
    );
    // Forced colours remove the fill that marks the block in use, so it takes the highlight.
    await page.emulateMedia({ forcedColors: "active" });
    const forcedBlock = await inspector
      .getByRole("button", { name: label("rules"), exact: true })
      .evaluate((node) => {
        for (const easing of document.getAnimations()) easing.finish();
        const probe = document.createElement("span");
        document.body.append(probe);
        probe.style.color = "Highlight";
        const highlight = getComputedStyle(probe).color;
        probe.remove();
        return { highlight, fill: getComputedStyle(node).backgroundColor };
      });
    await page.emulateMedia({ forcedColors: "none" });
    assert.equal(
      forcedBlock.fill,
      forcedBlock.highlight,
      "the block in use keeps its mark under forced colours",
    );
    assert.equal(validations.length, 0, "nothing was sent to the server");
    // With one exit left there is nothing to choose between.
    await select("condition");
    assert.equal(await exit.count(), 0);
    await adding.waitFor();
    // One Undo takes back the block and its connection together.
    await undoButton.click();
    await page.waitForFunction(
      () => document.querySelectorAll("[data-block-id]").length === 1,
    );
    assert.equal(await page.locator(".react-flow__edge").count(), 0);
    await undoButton.click();
    await canvas.getByText("The canvas is empty.").waitFor();
  }

  // Each exit with nothing connected carries a "+" beside it on the canvas. It chooses
  // that block and that exit in the settings and leaves the keyboard on the block to
  // add; nothing is added until the person picks one.
  {
    await add("Condition");
    const card = page.locator("[data-block-id]").first();
    const after = `Add a block after ${label("condition")}`;
    await card.getByRole("button", { name: `${after}, Yes exit`, exact: true }).waitFor();
    assert.deepEqual(
      await card
        .getByRole("button")
        .evaluateAll((buttons) => buttons.map((button) => button.getAttribute("aria-label"))),
      [`${after}, Yes exit`, `${after}, No exit`],
    );
    await card.getByRole("button", { name: `${after}, No exit`, exact: true }).click();
    const next = inspector.getByRole("group", { name: "Add the next block" });
    assert.equal(
      await next.getByLabel("Block to add", { exact: true }).evaluate(
        (select) =>
          new Promise((resolve) => {
            const until = performance.now() + 5000;
            const check = () =>
              select === document.activeElement
                ? resolve(true)
                : performance.now() > until
                  ? resolve(false)
                  : requestAnimationFrame(check);
            check();
          }),
      ),
      true,
      "the keyboard is on the block to add",
    );
    assert.equal(
      await next
        .getByLabel("Exit to continue from", { exact: true })
        .evaluate((select) => select.selectedOptions[0].textContent),
      "No",
    );
    assert.equal(await page.locator("[data-block-id]").count(), 1, "nothing is added yet");
    assert.equal(await page.locator(".react-flow__edge").count(), 0);
    await undoButton.click();
    await canvas.getByText("The canvas is empty.").waitFor();
  }

  for (const role of Object.keys(roleLabels)) await add(roleLabels[role]);
  await connect("condition", "in_flight", "Yes");
  await connect("condition", "rules", "No");
  await connect("in_flight", "rules");
  await connect("rules", "summary");
  await connect("summary", "review");
  await connect("review", "save");
  assert.equal(await page.locator(".react-flow__edge").count(), 6);

  // Undo and redo step through the edits one at a time, say what they did in the
  // canvas's one status region, and leave the keyboard on the button that was used.
  {
    const edges = page.locator(".react-flow__edge");
    const said = canvas.locator(".pricing-status [role=status]");
    const focusOn = (control) =>
      control.evaluate((node) => node === document.activeElement);
    assert.equal(await undoButton.getAttribute("aria-disabled"), "false");
    assert.equal(await redoButton.getAttribute("aria-disabled"), "true");
    await undoButton.focus();
    await page.keyboard.press("Enter");
    await page.waitForFunction(
      () => document.querySelectorAll(".react-flow__edge").length === 5,
    );
    assert.equal((await said.innerText()).trim(), "Undid the last edit.");
    assert.equal(await focusOn(undoButton), true);
    assert.equal(await redoButton.getAttribute("aria-disabled"), "false");
    await redoButton.click();
    await page.waitForFunction(
      () => document.querySelectorAll(".react-flow__edge").length === 6,
    );
    assert.equal((await said.innerText()).trim(), "Redid the last edit.");
    assert.equal(await redoButton.getAttribute("aria-disabled"), "true");
    assert.equal(await focusOn(redoButton), true);

    // The usual keystrokes do the same from anywhere on the canvas that is not a field.
    await undoButton.focus();
    await page.keyboard.press("Control+z");
    await page.waitForFunction(
      () => document.querySelectorAll(".react-flow__edge").length === 5,
    );
    await page.keyboard.press("Control+Shift+z");
    await page.waitForFunction(
      () => document.querySelectorAll(".react-flow__edge").length === 6,
    );
    await page.keyboard.press("Meta+z");
    await page.waitForFunction(
      () => document.querySelectorAll(".react-flow__edge").length === 5,
    );
    await page.keyboard.press("Control+y");
    await page.waitForFunction(
      () => document.querySelectorAll(".react-flow__edge").length === 6,
    );

    // In a text field the keystroke belongs to the field and the canvas is left alone.
    await select("save");
    const name = inspector.getByLabel("Block name", { exact: true });
    const original = await name.inputValue();
    await name.fill("Renamed for a moment");
    await page.keyboard.press("Control+z");
    assert.equal(await edges.count(), 6);
    assert.equal(await redoButton.getAttribute("aria-disabled"), "true");

    // Undoing a rename puts the old name back in the block's settings as well.
    await name.fill("Renamed for a moment");
    await inspector.getByRole("button", { name: "Apply settings" }).click();
    await inspector
      .getByRole("button", { name: /^Renamed for a moment/ })
      .waitFor();
    await undoButton.click();
    await inspector
      .getByRole("button", { name: new RegExp(`^${original}`) })
      .waitFor();
    assert.equal(
      await inspector.getByLabel("Block name", { exact: true }).inputValue(),
      original,
    );
    assert.equal(await focusOn(undoButton), true);
    assert.equal(
      await inspector.getByRole("button", { name: /^Renamed/ }).count(),
      0,
    );
  }

  // The picture reads as it opens: blocks at a readable size, the flow drawn left to
  // right with arrowheads, and each connection named after the blocks it joins.
  const scale = await page
    .locator(".react-flow__viewport")
    .evaluate((el) => new DOMMatrixReadOnly(getComputedStyle(el).transform).a);
  assert.ok(scale >= 0.75, `blocks are drawn at ${scale} of their size`);
  assert.equal(
    await page.locator(".react-flow__edge-path[marker-end]").count(),
    6,
    "every connection has an arrowhead",
  );
  assert.equal(
    await page
      .locator(".react-flow__handle.target:not(.react-flow__handle-left)")
      .count(),
    0,
    "blocks are entered from the left",
  );
  assert.equal(
    await page
      .locator(".react-flow__handle.source:not(.react-flow__handle-right)")
      .count(),
    0,
    "blocks are left from the right",
  );
  // A way out that means more than "next" is named once, beside the handle it leaves by.
  const exits = (role) =>
    page
      .locator(".react-flow__node", { hasText: label(role) })
      .locator(".exit-label")
      .allTextContents();
  assert.deepEqual(await exits("condition"), ["Yes", "No"]);
  assert.deepEqual(await exits("review"), ["Approved"]);
  assert.deepEqual(await exits("rules"), []);
  assert.equal(await page.locator(".react-flow__edge-textwrapper").count(), 0);
  const connectionNames = await page
    .locator(".react-flow__edge")
    .evaluateAll((edges) =>
      edges.map((edge) => [
        edge.getAttribute("aria-label"),
        edge.getAttribute("tabindex"),
      ]),
    );
  for (const [name, tabindex] of connectionNames) {
    assert.ok(!/block-[0-9a-f]{8}/.test(name), name);
    assert.equal(tabindex, null, "a connection is not a tab stop here");
  }
  assert.ok(
    connectionNames.some(
      ([name]) =>
        name === `${label("condition")} to ${label("in_flight")}, Yes exit`,
    ),
    connectionNames.map(([name]) => name).join(" | "),
  );

  const cardSizes = () =>
    page
      .locator(".react-flow__node .workflow-node")
      .evaluateAll((cards) =>
        cards.map((card) => [card.offsetWidth, card.offsetHeight]),
      );
  const sizesUnchecked = await cardSizes();
  const built = await accepted();
  // A status appearing on a block does not change the block's size.
  assert.deepEqual(await cardSizes(), sizesUnchecked);
  // Each block was placed where the pricing review draws it, whatever the order added.
  for (const node of built.nodes) {
    const drawn = blueprint.workflow.nodes.find(
      (n) => n.label === node.label,
    ).position;
    assert.deepEqual(
      [node.position.x, node.position.y],
      [drawn.x, drawn.y],
      node.label,
    );
  }

  // One card for every block: a status the server gave, one fact, and handles that line
  // up along the row whatever the height of the card.
  const status = (id) =>
    block(id).locator(".node-status").getAttribute("data-status");
  for (const node of built.nodes)
    assert.equal(await status(node.id), "accepted", node.label);
  const factOf = (id) => block(id).locator(".node-fact").textContent();
  assert.equal(await factOf(idOf(built, "review")), "Decision window 60 min");
  assert.equal(await factOf(idOf(built, "summary")), "Reads 2 request fields");
  assert.deepEqual(
    await page.locator(".workflow-node .node-draft").allTextContents(),
    ["AI draft"],
    "only the model block is marked as a draft",
  );
  const handleY = async (id, kind) => {
    const box = await block(id)
      .locator(`.react-flow__handle.${kind}`)
      .first()
      .boundingBox();
    return box.y + box.height / 2;
  };
  for (const [from, to] of [
    ["rules", "summary"],
    ["summary", "review"],
    ["review", "save"],
  ])
    assert.ok(
      Math.abs(
        (await handleY(idOf(built, from), "source")) -
          (await handleY(idOf(built, to), "target")),
      ) < 1,
      `${from} leaves level with where ${to} is entered`,
    );

  // A flat card: an outline and no shadow, ring-shaped ports, and curved connections.
  // Sizes are read before the canvas's zoom; the outline is the node-border token.
  const look = await page.evaluate(() => {
    const card = getComputedStyle(document.querySelector(".workflow-node"));
    const handle = document.querySelector(".workflow-node .react-flow__handle");
    const probe = document.createElement("span");
    probe.style.color = "var(--node-border)";
    document.body.append(probe);
    const nodeBorder = getComputedStyle(probe).color;
    probe.remove();
    return {
      shadow: card.boxShadow,
      outline: card.borderTopStyle === "solid" && card.borderTopColor === nodeBorder,
      port: [handle.offsetWidth, handle.offsetHeight],
      curved: [...document.querySelectorAll(".react-flow__edge-path")].every((path) =>
        /C/.test(path.getAttribute("d")),
      ),
    };
  });
  assert.deepEqual(
    look,
    { shadow: "none", outline: true, port: [12, 12], curved: true },
    "the card is drawn flat with ring ports and curved connections",
  );
  // The zoom controls float on the canvas as one horizontal pill.
  assert.deepEqual(
    await page.evaluate(() => {
      const controls = document.querySelector(".react-flow__controls");
      const buttons = [...controls.querySelectorAll("button")].map((button) =>
        button.getBoundingClientRect(),
      );
      return {
        row: buttons.every((box) => Math.abs(box.top - buttons[0].top) < 1),
        pill:
          parseFloat(getComputedStyle(controls).borderTopLeftRadius) >=
          controls.getBoundingClientRect().height / 2 - 1,
      };
    }),
    { row: true, pill: true },
    "zoom controls in one rounded row",
  );

  // Choosing a block from the list brings it into view and does not resize the canvas.
  const flow = canvas.locator(".pricing-flow");
  const inView = (id) =>
    page.waitForFunction((blockId) => {
      const block = document
        .querySelector(`[data-block-id="${blockId}"]`)
        .getBoundingClientRect();
      const pane = document
        .querySelector(".pricing-flow")
        .getBoundingClientRect();
      return (
        block.left >= pane.left &&
        block.right <= pane.right &&
        block.top >= pane.top &&
        block.bottom <= pane.bottom
      );
    }, id);
  await select("save");
  await inView(idOf(built, "save"));
  const heightWithSave = (await flow.boundingBox()).height;
  await select("review");
  await inView(idOf(built, "review"));
  assert.equal((await flow.boundingBox()).height, heightWithSave);
  // The canvas takes most of the window's height, not a fixed strip of it.
  const windowHeight = await page.evaluate(() => window.innerHeight);
  assert.ok(
    heightWithSave >= windowHeight * 0.65,
    `canvas ${heightWithSave}px of a ${windowHeight}px window`,
  );
  await select("condition");
  await inView(idOf(built, "condition"));

  // A block reached by keyboard shows where focus is, and is described truthfully:
  // Delete is switched off on this canvas, so nothing tells the person to press it.
  const reviewBlock = page.locator(
    `.react-flow__node[data-id="${idOf(built, "review")}"]`,
  );
  await page.keyboard.press("Shift");
  await reviewBlock.focus();
  const [outlineStyle, outlineWidth] = await reviewBlock.evaluate((el) => {
    const style = getComputedStyle(el);
    return [style.outlineStyle, Number.parseFloat(style.outlineWidth)];
  });
  assert.equal(outlineStyle, "solid", "a focused block has a visible outline");
  assert.ok(outlineWidth >= 2, `outline is ${outlineWidth}px`);
  const description = await page
    .locator(`#${await reviewBlock.getAttribute("aria-describedby")}`)
    .textContent();
  assert.ok(!/delete/i.test(description), description);
  assert.match(description, /arrow keys/i);
  const blueprintIds = new Set(blueprint.workflow.nodes.map((n) => n.id));
  assert.equal(built.id, blueprint.workflow.id);
  assert.deepEqual(built.inputs, blueprint.workflow.inputs);
  assert.equal(built.nodes.length, 6);
  for (const node of built.nodes) {
    assert.match(node.id, /^block-[0-9a-f]{8}$/);
    assert.ok(!blueprintIds.has(node.id));
  }

  // The AI summary may reach only the Review. Each attempt is refused on it.
  for (const [target, code] of [
    ["rules", "cycle"],
    ["save", "pricing_connection"],
    ["condition", "cycle"],
  ]) {
    const summaryId = idOf(built, "summary");
    const sizeBefore = await block(summaryId).evaluate((el) => [
      el.offsetWidth,
      el.offsetHeight,
    ]);
    await connect("summary", target);
    // An edit after an accepted check leaves no block claiming the server's acceptance.
    assert.equal(
      await page.locator('.node-status[data-status="accepted"]').count(),
      0,
    );
    const { spec, message } = await refused(code, (s) => idOf(s, "summary"));
    // The refused block keeps its size; the server's words hang beneath it, and its
    // status says how many problems it has. No other block claims to be accepted.
    assert.deepEqual(
      await block(summaryId).evaluate((el) => [
        el.offsetWidth,
        el.offsetHeight,
      ]),
      sizeBefore,
    );
    assert.equal(await status(summaryId), "refused");
    const listed = await block(summaryId).locator(".node-problems li").count();
    assert.ok(listed >= 1);
    assert.ok(
      (await block(summaryId).locator(".node-status").textContent()).includes(
        `${listed} ${listed === 1 ? "problem" : "problems"}`,
      ),
      "the status counts the problems listed beneath the block",
    );
    assert.ok(
      await block(summaryId)
        .locator(".node-problems")
        .evaluate(
          (note) =>
            note.getBoundingClientRect().top >=
            note.parentElement.getBoundingClientRect().bottom,
        ),
      "the problem note sits below the card",
    );
    assert.equal(
      await page.locator('.node-status[data-status="accepted"]').count(),
      0,
    );
    assert.equal(
      await canvas.getByText("Changed since the last check").count(),
      0,
    );
    await disconnect("summary", target);
    await canvas.getByText("Changed since the last check").waitFor();
    assert.deepEqual(await states(), ["stale", "Not checked since your changes"]);
    await accepted();
    assert.equal(
      await block(idOf(spec, "summary")).getByText(message).count(),
      0,
    );
  }

  await add("Review");
  await refused("pricing_block_duplicate", (s) => idOf(s, "review", 1));
  await remove("review", 1);
  await accepted();

  await connect("rules", "condition");
  await refused("cycle", (s) => idOf(s, "rules"));
  await disconnect("rules", "condition");
  await accepted();

  await remove("rules");
  await refused("pricing_block_missing", null);
  await add("Finance rules");
  await connect("condition", "rules", "No");
  await connect("in_flight", "rules");
  await connect("rules", "summary");
  const rebuilt = await accepted();
  const rules = idOf(rebuilt, "rules");
  const review = rebuilt.nodes.find((n) => n.kind === "review");
  assert.ok(Object.values(review.bindings).every((b) => b.source === rules));

  await add("My price lookup");
  {
    const { issues, spec } = await check();
    const mine = spec.nodes.find((n) => n.operation === MINE).id;
    const issue = issues.find((i) => i.code === "operation_unavailable");
    assert.equal(issue.node_id, mine);
    await block(mine).getByText(issue.message).waitFor();
    await inspector.getByRole("button", { name: /^My price lookup/ }).click();
    await inspector.getByRole("alert").getByText(issue.message).waitFor();
    await inspector.getByRole("button", { name: "Remove block" }).click();
  }
  await accepted();

  // Settings are forms, not JSON. The summary's inputs are shown, not offered.
  await select("summary");
  assert.equal(await inspector.locator("select").count(), 1, "only Connect To");
  await inspector.getByText("set by the pricing review").waitFor();
  await select("review");
  await inspector
    .getByText("Evidence older than 30 minutes is refused")
    .waitFor();
  const minutes = inspector.getByLabel("Decision window (minutes)", {
    exact: true,
  });
  assert.deepEqual(
    [await minutes.getAttribute("min"), await minutes.getAttribute("max")],
    ["1", "1440"],
  );
  await minutes.fill("30");
  await inspector
    .getByLabel("Block name", { exact: true })
    .fill("Reviewer decides");
  await inspector.getByRole("button", { name: "Apply settings" }).click();
  await inspector.getByRole("button", { name: /^Reviewer decides/ }).waitFor();
  await inspector.getByLabel("Block name", { exact: true }).fill(" ");
  await inspector.getByRole("button", { name: "Apply settings" }).click();
  await canvas.getByRole("alert").getByText("Enter a block name").waitFor();
  await inspector
    .getByLabel("Block name", { exact: true })
    .fill("Reviewer decides");
  await inspector.getByRole("button", { name: "Apply settings" }).click();
  const final = await accepted();
  const finalReview = final.nodes.find((n) => n.kind === "review");
  assert.equal(finalReview.label, "Reviewer decides");
  assert.equal(finalReview.review.expires_after_seconds, 1800);
  assert.equal(await canvas.getByText("{").count(), 0, "no JSON editor");

  await canvas.getByRole("button", { name: "Save draft" }).click();
  await canvas.getByText("Draft saved.").waitFor();
  assert.deepEqual(saves.at(-1).spec, final);

  // One example case's path is drawn on the saved draft: solid where the case went,
  // dashed where it did not, and said in words on the canvas and on each block.
  {
    const of = (role) => idOf(final, role);
    const went = [of("condition"), of("rules"), of("summary"), finalReview.id];
    await page.evaluate((path) => window.showCasePath(path), {
      name: "below-reference",
      steps: went.map((node_id) => ({ node_id, status: "completed" })),
    });
    const note = canvas.locator(".case-path-note");
    await note.getByText("Case below-reference").waitFor();
    assert.match(
      await note.innerText(),
      /reached 4 of 6 blocks, ending at Reviewer decides/,
    );
    assert.ok(
      await note.locator("p").evaluate((el) => el === document.activeElement),
      "choosing a case brings focus to the sentence that describes its path",
    );
    assert.equal(await page.locator(".react-flow__edge.is-taken").count(), 3);
    assert.equal(
      await page.locator(".react-flow__edge.is-not-taken").count(),
      3,
    );
    assert.deepEqual(
      (
        await page
          .locator('.workflow-node[data-path="reached"]')
          .evaluateAll((cards) => cards.map((card) => card.dataset.blockId))
      ).sort(),
      [...went].sort(),
    );
    assert.deepEqual(
      (
        await page
          .locator('.workflow-node[data-path="missed"]')
          .evaluateAll((cards) => cards.map((card) => card.dataset.blockId))
      ).sort(),
      [of("in_flight"), of("save")].sort(),
    );
    assert.match(
      await block(finalReview.id).locator(".node-status").textContent(),
      /Reached by this case/,
    );
    assert.match(
      await block(of("save")).locator(".node-status").textContent(),
      /Not reached by this case/,
    );
    await note.getByRole("button", { name: "Clear path" }).click();
    assert.equal(await page.locator("[data-path]").count(), 0);
    assert.equal(
      await page
        .locator(".react-flow__edge.is-taken, .react-flow__edge.is-not-taken")
        .count(),
      0,
    );
  }

  // The AI summary is optional: without it the rules lead straight to Review.
  await remove("summary");
  await select("rules");
  await inspector
    .getByLabel("To", { exact: true })
    .selectOption({ label: "Reviewer decides" });
  await inspector.getByRole("button", { name: "Connect", exact: true }).click();
  const withoutAi = await accepted();
  assert.ok(!withoutAi.nodes.some((n) => n.operation === "model.summary.v1"));

  await page.addScriptTag({
    path: fromHere("../node_modules/axe-core/axe.min.js"),
  });
  // The default theme is dark; the same regions are scanned again in light.
  // Controls ease their colours, so the scan waits until no transition is running.
  for (const theme of ["dark", "light"]) {
    await page.evaluate((theme) => {
      if (theme === "dark") delete document.documentElement.dataset.theme;
      else document.documentElement.dataset.theme = theme;
    }, theme);
    await page.waitForFunction(() => document.getAnimations().length === 0);
    const violations = await page.evaluate(async () => {
      const result = await window.axe.run(
        {
          include: [
            [".pricing-palette"],
            [".pricing-inspector"],
            [".pricing-toolbar"],
          ],
        },
        { runOnly: ["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"] },
      );
      return result.violations.map(({ id }) => id);
    });
    assert.deepEqual(violations, [], `axe in the ${theme} theme`);
  }
  const canvasToken = () =>
    page.evaluate(() =>
      getComputedStyle(document.documentElement).getPropertyValue("--canvas").trim(),
    );
  assert.equal(await canvasToken(), "#f2f2f2");
  await page.evaluate(() => delete document.documentElement.dataset.theme);
  assert.equal(await canvasToken(), "#171717");
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  console.log(
    "PASS analyst builds the pricing review; the real validator refuses each forbidden change on its block",
  );
} finally {
  await browser.close();
}
