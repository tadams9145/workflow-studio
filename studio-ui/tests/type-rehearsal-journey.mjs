// The journey the type rehearsal drives on a real Studio, as each role, in a headless browser.
// It is started by type-rehearsal.browser.mjs for the rehearsal itself, and by
// type-rehearsal-breakage.browser.mjs for the breakage check, which breaks what one page
// shows to prove that a step notices. This module has no way to break anything: a caller
// that wants to must hand in its own `prepare`, and the rehearsal's entry point hands in none.
//
// The plan is written by the controller from the type's own pack: the type's ID, the workflow
// IDs to use, the example cases to request, which optional parts the type has, and every step
// to run, by number and name. The controller refuses a type this journey cannot run for.
//
// Three helpers carry what the journey claims about a screen:
//   `sameRegion`   compares a region a person reads, whole, with what the Studio holds, read
//                  through the API in the same role. Only what is visible is read.
//   `sameMessages` is called by `sameRegion`: the alerts and status messages visible on the
//                  page at that moment must be exactly the ones expected there, usually none.
//   `named`        is called before every click, fill and selection: the caption a person
//                  sees on the control must be the name the control was found by.
// A step that fails on one of these reports a difference: what was on the screen and what
// was held. Each step saves its own result file, then screenshots and JSON files. Where a
// screen gives no way to try something, the step says so in its result file and tries it
// through the API, in the session of the same signed-in role. A step the type has no part
// for is reported as not applicable, never as passed.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import {
  constants,
  copyFileSync,
  lstatSync,
  readFileSync,
  writeFileSync,
} from "node:fs";
import { join, resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

const roles = [
  "analyst",
  "release-owner",
  "requester",
  "reviewer",
  "developer",
  "rule-owner",
];
const confirmWords = "I have read the summary and it does what I meant";
const submitted = "Submitted, waiting for activation";
const noProblems = "The server found no problems with this draft.";
const outcomeWords = { approved: "Approved", returned: "Returned" };
const actionWords = { approve: "Approve", reject: "Return" };
const reviewWords = {
  pending: "Pending",
  approved: "Approved",
  rejected: "Returned",
};
const draftNote =
  "Written by AI and shown for the review. It was left out of the saved result.";
const summaryClosing =
  "Written by code from the workflow definition. No model wrote it.";
// The summary's sections, as the screens title them.
const summarySections = [
  ["reads", "What it reads"],
  ["ai_drafts", "What AI drafts"],
  ["rules", "Which rules apply"],
  ["decides", "Who decides"],
  ["saves", "What is saved"],
  ["access", "Access it needs"],
  ["connections", "How the blocks connect"],
];
// How a run's state is worded on the request form, in the run list and on the run summary.
const runWords = {
  awaiting_review: {
    status: "Awaiting review",
    listed: "Awaiting review",
    summarised: "Awaiting review",
  },
  completed: {
    status: "Completed",
    listed: "Completed",
    summarised: "Run completed",
  },
  rejected: {
    status: "Returned",
    listed: "Returned",
    summarised: "Request returned",
  },
};
// How one decision is made and recorded on the reviewer's screen.
const decided = {
  approved: {
    press: "Approve packet",
    recorded: "Approval recorded",
    run: "completed",
  },
  returned: {
    press: "Return packet",
    recorded: "Return recorded",
    run: "rejected",
  },
};
const suspended = (held) =>
  `This version was suspended. ${held} until a release owner restores and activates the version.`;

const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });
const heading = (scope, name) =>
  scope.getByRole("heading", { name, exact: true });
const region = (scope, name) =>
  scope.getByRole("region", { name, exact: true });
const text = (scope, value) => scope.getByText(value, { exact: true });
const squeezed = (value) => String(value).replace(/\s+/g, " ").trim();
/** A value as the screens print it: text as it is, anything else as JSON. */
const printed = (value) =>
  squeezed(typeof value === "string" ? value : JSON.stringify(value));
/** A JSON value with every object's keys in order, so equal values print alike. */
const canonical = (value) =>
  Array.isArray(value)
    ? value.map(canonical)
    : value && typeof value === "object"
      ? Object.fromEntries(
          Object.keys(value)
            .sort()
            .map((key) => [key, canonical(value[key])]),
        )
      : value;
/** Whether two JSON values are equal in structure and content, whatever their key order. */
const sameValue = (left, right) =>
  JSON.stringify(canonical(left)) === JSON.stringify(canonical(right));
/** The digest the Studio keeps for a value: sorted keys, no spaces, ASCII only. */
const studioDigest = (value) =>
  createHash("sha256")
    .update(
      JSON.stringify(canonical(value)).replace(
        /[\u0080-\uffff]/g,
        (character) =>
          `\\u${character.charCodeAt(0).toString(16).padStart(4, "0")}`,
      ),
    )
    .digest("hex");
/**
 * A list the rule recorded with ranks, read in that recorded rank order; null for anything
 * else. Every entry must be a record with a distinct whole-number rank.
 */
const rankedRows = (value) => {
  if (!Array.isArray(value) || !value.length) return null;
  const ranks = new Set();
  for (const item of value) {
    if (!item || typeof item !== "object" || Array.isArray(item)) return null;
    if (!Number.isInteger(item.rank) || ranks.has(item.rank)) return null;
    ranks.add(item.rank);
  }
  return [...value].sort((left, right) => left.rank - right.rank);
};
/** A ranked list's table as a person reads it: the column names, then each row's cells. */
const rankedTable = (rows) => {
  const columns = [
    "rank",
    ...Object.keys(rows[0]).filter((name) => name !== "rank"),
  ];
  const cell = (value) =>
    value === undefined
      ? ""
      : typeof value === "object" && value !== null
        ? JSON.stringify(value)
        : String(value);
  return squeezed(
    [
      ...columns,
      ...rows.flatMap((row) => columns.map((name) => cell(row[name]))),
    ].join(" "),
  );
};
/** A saved value as the step history prints it: a ranked list in its recorded rank order. */
const printedSaved = (value) => printed(rankedRows(value) ?? value);
/**
 * A value as the rule explanation prints it: a list item by item, a record name by name,
 * as nested lists on the screen, read here as their words in order.
 */
const shownValue = (value) =>
  Array.isArray(value)
    ? value.length
      ? value.map(shownValue).join(" ")
      : "Empty list"
    : value && typeof value === "object"
      ? Object.keys(value).length
        ? Object.entries(value)
            .map(([name, item]) => `${name} ${shownValue(item)}`)
            .join(" ")
        : "Empty record"
      : value === null
        ? "null"
        : value === ""
          ? "Empty string"
          : squeezed(value);
/** A clock time as the run list and the run summary print it. */
const clock = (value) =>
  `${new Date(value).toLocaleTimeString("en-US", { timeZone: "UTC", hour: "2-digit", minute: "2-digit", second: "2-digit" })} UTC`;
/** A date and time as the review inbox prints it. */
const reviewTime = (value) =>
  new Intl.DateTimeFormat("en-US", {
    dateStyle: "medium",
    timeStyle: "medium",
    timeZone: "UTC",
  }).format(new Date(value));

/** A failure of one of the three helpers, with what was on the screen and what was held. */
class Fault extends Error {
  constructor(difference) {
    const { region: where, control, part, kind } = difference;
    super(
      `${where ?? control}: ${part ?? kind}. Screen: ${JSON.stringify(difference.shown ?? null).slice(0, 260)} Held: ${JSON.stringify(difference.held ?? null).slice(0, 260)}`,
    );
    this.difference = difference;
  }
}

/**
 * The first way the rows on the screen differ from the rows held, or null. Rows are matched
 * by their first cell, so a missing row is reported as missing and not as every later row
 * being different.
 */
export function firstDifference(shown, held) {
  const cells = (row, on, kept) => {
    for (let at = 0; at < Math.max(on.length, kept.length); at += 1)
      if (on[at] !== kept[at])
        return {
          kind: "cell differs",
          row,
          cell: at,
          shown: on[at] ?? null,
          held: kept[at] ?? null,
        };
    return null;
  };
  if (shown.length === 1 && held.length === 1)
    return cells(held[0][0] ?? null, shown[0], held[0]);
  const labels = (rows) => rows.map((row) => row[0] ?? null);
  const unique = (rows) => new Set(labels(rows)).size === rows.length;
  if (!unique(shown) || !unique(held)) {
    for (let at = 0; at < Math.max(shown.length, held.length); at += 1) {
      if (!shown[at]) return { kind: "row missing", row: held[at][0] ?? null };
      if (!held[at]) return { kind: "row not held", row: shown[at][0] ?? null };
      const found = cells(held[at][0] ?? null, shown[at], held[at]);
      if (found) return found;
    }
    return null;
  }
  for (const row of held)
    if (!labels(shown).includes(row[0] ?? null))
      return { kind: "row missing", row: row[0] };
  for (const row of shown)
    if (!labels(held).includes(row[0] ?? null))
      return { kind: "row not held", row: row[0] ?? null };
  for (const row of held) {
    const on = shown.find((item) => item[0] === row[0]);
    const found = cells(row[0], on, row);
    if (found) return found;
  }
  return JSON.stringify(labels(shown)) === JSON.stringify(labels(held))
    ? null
    : { kind: "order differs", shown: labels(shown), held: labels(held) };
}

/**
 * Runs the whole journey and returns its summary. `prepare(page, label)` is called for each
 * new page before it loads anything; the rehearsal passes none.
 */
export async function rehearse({
  origin,
  plan,
  evidence,
  codes,
  prepare = null,
}) {
  const steps = [];
  // Everything a page did that a person would not expect: errors, failed and refused requests.
  const diagnostics = [];
  // Every API request a page sent, in order. The sign-in request is logged without its body.
  const sent = [];
  const pending = [];
  const pages = new Map();
  let stage = "validate rehearsal inputs";
  let browser;
  let workflowId = "";
  let archive = "";
  let failure = null;
  let difference = null;
  let failed = false;
  const redact = (value) =>
    Object.values(codes).reduce(
      (kept, code) => kept.split(code).join("[redacted]"),
      String(value),
    );

  try {
    const typeId = plan.type;
    assert.match(typeId, /^[a-z][a-z0-9._-]{0,63}$/);
    assert.ok(Array.isArray(plan.steps) && plan.steps.length);
    assert.ok(
      roles.every(
        (role) =>
          typeof codes[role] === "string" &&
          /^[\w-]{16,130}$/.test(codes[role]),
      ),
    );
    assert.equal(new Set(roles.map((role) => codes[role])).size, roles.length);

    // Steps and evidence --------------------------------------------------------------------

    let current;
    const prefix = () => `step${String(current.number).padStart(2, "0")}`;
    /** Saves a JSON file for the current step, with no access code in it. */
    const save = (slug, value) => {
      const file = `${prefix()}-${slug}.json`;
      writeFileSync(
        join(evidence, file),
        redact(JSON.stringify(value, null, 2)) + "\n",
        {
          flag: "wx",
        },
      );
      current.files.push(file);
      return file;
    };
    /** Saves a screenshot for the current step: the whole page unless told otherwise. */
    const shot = async (page, slug, fullPage = true) => {
      const file = `${prefix()}-${slug}.png`;
      await page
        .waitForLoadState("networkidle", { timeout: 4000 })
        .catch(() => {});
      // A whole-page picture is taken from the top, so the fixed header is drawn once.
      if (fullPage) await page.evaluate(() => window.scrollTo(0, 0));
      await page.screenshot({ path: join(evidence, file), fullPage });
      current.files.push(file);
    };
    /** The next step the plan lists, which must be the one asked for. */
    const begin = (key) => {
      const next = plan.steps[steps.length];
      assert.equal(next?.key, key, "the steps run in the order the plan lists");
      stage = next.name;
      current = {
        number: next.number,
        key,
        name: next.name,
        status: "failed",
        files: [],
        api: [],
        expected: [],
        regions: [],
        notes: [],
      };
      steps.push(current);
    };
    /** The step's own result file: its number and key, how it ended and what it did. */
    const keepResult = (more = {}) => {
      const file = save("result", {
        step: current.number,
        key: current.key,
        name: current.name,
        status: current.status,
        ...more,
        notes: current.notes,
        regions_compared_with_the_studio: current.regions,
        api_calls: current.api,
        refusals_a_screen_was_expected_to_meet: current.expected.map(
          ({ seen, ...wanted }) => wanted,
        ),
      });
      // It is listed first: the controller reads it to know whose evidence this is.
      current.files.splice(current.files.indexOf(file), 1);
      current.files.unshift(file);
    };
    const settled = () => Promise.allSettled(pending.splice(0));
    /**
     * One numbered step. It fails if a page met an error or a refusal that the step did not
     * say, exactly, that it expects.
     */
    async function step(key, run) {
      begin(key);
      const from = diagnostics.length;
      try {
        await run((note) => current.notes.push(note));
        await settled();
        for (const wanted of current.expected)
          assert.equal(
            wanted.seen,
            wanted.times,
            `expected ${wanted.times} of ${wanted.method} ${wanted.path} ${wanted.status} ${wanted.code}`,
          );
        assert.deepEqual(
          diagnostics.slice(from).filter((item) => !item.expected),
          [],
          "a page met an error or a refusal this step does not expect",
        );
        current.status = "passed";
      } finally {
        // Kept for a step that failed, too: it shows how far the step got.
        keepResult();
      }
    }
    /** A step this type has no part for. It is reported as such, with the reason, never as passed. */
    function notApplicable(key, reason) {
      begin(key);
      current.status = "not_applicable";
      keepResult({ reason });
    }
    /**
     * A refusal one page is expected to receive: the exact route, method, status and code,
     * and how many times. Anything else a page is refused fails the step. The answer is a
     * function that waits until the page is quiet and checks the count so far.
     */
    const expectRefusal = (wanted) => {
      const entry = { ...wanted, seen: 0 };
      current.expected.push(entry);
      return async () => {
        await settled();
        assert.equal(
          entry.seen,
          entry.times,
          `expected ${entry.times} of ${entry.method} ${entry.path} ${entry.status} ${entry.code} by now`,
        );
      };
    };

    // What a person can see ------------------------------------------------------------------

    /**
     * Reads, inside one element, rows of the texts a person can see. An element that is
     * hidden, by itself or by an ancestor, or that takes no room, is left out. A field is
     * read by the value it holds.
     */
    const visibleRows = (root, parts) =>
      root.evaluate((element, wanted) => {
        const seen = (item) => {
          if (
            !item.checkVisibility({
              opacityProperty: true,
              visibilityProperty: true,
              contentVisibilityAuto: true,
            })
          )
            return false;
          const box = item.getBoundingClientRect();
          return box.width > 2 && box.height > 2;
        };
        const read = (item) =>
          (item.matches("input, textarea") ? item.value : item.innerText)
            .replace(/\s+/g, " ")
            .trim();
        return wanted.map(({ within, row, cell }) => {
          const inside = within ? element.querySelector(within) : element;
          if (!inside || !seen(inside)) return null;
          const rows =
            row === null ? [inside] : [...inside.querySelectorAll(row)];
          return rows
            .filter(seen)
            .map((item) =>
              (cell === null ? [item] : [...item.querySelectorAll(cell)])
                .filter(seen)
                .map(read),
            );
        });
      }, parts);
    /**
     * The alerts and status messages a person can see on the page must be exactly the ones
     * expected at this point. Usually none are: a message nobody expects is a fault.
     */
    async function sameMessages(where, page, expected) {
      const shown = await page.evaluate(() =>
        [...document.querySelectorAll('[role="alert"], [role="status"]')]
          .filter((item) => {
            if (
              !item.checkVisibility({
                opacityProperty: true,
                visibilityProperty: true,
              })
            )
              return false;
            const box = item.getBoundingClientRect();
            return box.width > 2 && box.height > 2;
          })
          .map((item) => item.innerText.replace(/\s+/g, " ").trim())
          .filter(Boolean),
      );
      const wanted = expected.map(squeezed);
      const extra = shown.find((message) => !wanted.includes(message));
      if (extra !== undefined)
        throw new Fault({
          kind: "message not expected",
          region: where,
          part: "the alerts and status messages on the page",
          shown: extra,
          held: wanted,
        });
      const missing = wanted.find((message) => !shown.includes(message));
      if (missing !== undefined || shown.length !== wanted.length)
        throw new Fault({
          kind: "message missing",
          region: where,
          part: "the alerts and status messages on the page",
          shown,
          held: missing ?? wanted,
        });
      return shown;
    }
    /**
     * Compares one region a person reads with what the Studio holds, as a whole.
     *
     * `root` is the region. Each part names rows inside it (`row`, a selector, or the region
     * itself; `within` narrows to one element inside the region first) and the cells of each
     * row (`cell`), and gives every row held, in order, with every cell. The rows on the
     * screen must be exactly those: one missing, one extra or one different fails. A part
     * with nothing to compare fails too, so no comparison can pass by having nothing in it.
     * With `whole`, the region's entire visible text must be the parts' cells in order, so
     * nothing a person can read in the region goes uncompared. Last, the page's visible
     * alerts and status messages must be exactly `messages`.
     */
    async function sameRegion(
      name,
      root,
      parts,
      { whole = false, messages = [] } = {},
    ) {
      await root.waitFor({ state: "visible" }).catch(() => {
        throw new Fault({ kind: "region not visible", region: name });
      });
      assert.ok(parts.length, `${name}: nothing was compared`);
      for (const { what, expected } of parts)
        if (
          !Array.isArray(expected) ||
          !expected.length ||
          !expected.every(
            (cells) =>
              Array.isArray(cells) &&
              cells.length &&
              cells.every((item) => typeof item === "string" && item),
          )
        )
          throw new Error(`${name}: nothing is held to compare for ${what}`);
      const shown = await visibleRows(
        root,
        parts.map(({ within = null, row = null, cell = null }) => ({
          within,
          row,
          cell,
        })),
      );
      for (const [index, { what, expected }] of parts.entries()) {
        if (shown[index] === null)
          throw new Fault({
            kind: "region not visible",
            region: name,
            part: what,
          });
        const found = firstDifference(shown[index], expected);
        if (found) throw new Fault({ ...found, region: name, part: what });
      }
      if (whole) {
        const on = squeezed(await root.innerText());
        const held = squeezed(
          parts.flatMap((part) => part.expected.flat()).join(" "),
        );
        if (on !== held)
          throw new Fault({
            kind: "text not accounted for",
            region: name,
            part: "everything a person can read in it",
            shown: on,
            held,
          });
      }
      const seen = await sameMessages(name, root.page(), messages);
      current.regions.push({ region: name, messages_on_the_page: seen });
    }

    // Controls ---------------------------------------------------------------------------------

    /**
     * The caption a person sees on a control must be the name the control was found by. A
     * button, an option or a summary is read by its own text; a field, a choice or a tick box
     * by the label beside it. `icon` allows a control that shows a picture and no words.
     */
    async function named(control, name, { icon = false } = {}) {
      await control.waitFor();
      const shown = await control.evaluate((element) => {
        const read = (item) =>
          item ? item.innerText.replace(/\s+/g, " ").trim() : null;
        const role = element.getAttribute("role");
        if (
          role === "option" ||
          (element.matches("button, summary, a") && role !== "combobox")
        )
          return read(element);
        if (element.labels && element.labels.length)
          return read(element.labels[0]);
        const field = element.closest(".field");
        return field ? read(field.querySelector(".field-label")) : null;
      });
      if (icon && shown === "") return;
      if (shown !== name)
        throw new Fault({
          kind: "caption differs",
          control: name,
          shown,
          held: name,
        });
    }
    const press = async (scope, name, options) => {
      const control = button(scope, name);
      await named(control, name, options);
      await control.click();
    };
    const write = async (control, name, value) => {
      await named(control, name);
      await control.fill(value);
    };
    const tick = async (control, name) => {
      await named(control, name);
      await control.check();
    };
    const pick = async (control, name, value) => {
      await named(control, name);
      await control.selectOption(value);
    };
    const choose = async (page, scope, name, value) => {
      const box = scope.getByRole("combobox", { name, exact: true });
      await named(box, name);
      await box.click();
      const option = page.getByRole("option", { name: value, exact: true });
      await named(option, value);
      await option.click();
    };
    const views = (page) =>
      page.getByRole("navigation", { name: "Workspace views" });

    /**
     * One request to the Studio in the session of the role signed in on `page`, for what the
     * screens give no way to try, and to read what the Studio holds. The session is read
     * first, for its token; that read is not recorded, the request is. Neither passes
     * through the page, so nothing done to a page can change them.
     */
    async function call(page, method, path, body) {
      const request = page.context().request;
      const session = await (await request.get(`${origin}/api/session`)).json();
      const response = await request.fetch(`${origin}${path}`, {
        method,
        headers: {
          "x-studio-csrf": session.csrf,
          "x-studio-authoring-surface": "canvas",
          "content-type": "application/json",
        },
        data: body === undefined ? undefined : JSON.stringify(body),
      });
      let answer = null;
      try {
        answer = await response.json();
      } catch {
        // An answer with no JSON body is recorded by its status alone.
      }
      const record = {
        role: session.subject,
        method,
        path,
        status: response.status(),
      };
      if (response.status() >= 400)
        Object.assign(record, { code: answer?.code, message: answer?.message });
      current.api.push(record);
      return { status: response.status(), body: answer };
    }
    const refused = (answer, status, code) =>
      assert.deepEqual([answer.status, answer.body?.code], [status, code]);
    const accepted = (answer, status = 200) => {
      assert.equal(answer.status, status, JSON.stringify(answer.body));
      return answer.body;
    };

    // The browser ---------------------------------------------------------------------------

    stage = "launch isolated browser";
    delete process.env.DEBUG;
    delete process.env.PWDEBUG;
    const { chromium } = await import("playwright");
    browser = await chromium.launch({
      headless: true,
      executablePath: process.env.STUDIO_BROWSER_EXECUTABLE,
      args: [
        "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
        "--proxy-server=http://127.0.0.1:1",
        "--proxy-bypass-list=127.0.0.1",
        "--disable-quic",
      ],
    });

    /** A new isolated context signed in as one role. `label` tells two pages of a role apart. */
    async function signIn(role, label = role) {
      const context = await browser.newContext({
        viewport: { width: 1440, height: 1100 },
        serviceWorkers: "block",
        acceptDownloads: true,
      });
      context.setDefaultTimeout(15_000);
      context.setDefaultNavigationTimeout(15_000);
      const page = await context.newPage();
      if (prepare) await prepare(page, label);
      // Browser exception text and console text are not kept: they can include credentials.
      const note = (entry) =>
        diagnostics.push({ page: label, step: current?.number, ...entry });
      page.on("pageerror", () => note({ kind: "page-error" }));
      page.on("request", (request) => {
        const url = new URL(request.url());
        if (url.origin !== origin)
          note({ kind: "off-origin-request", method: request.method() });
        else if (url.pathname.startsWith("/api/")) {
          const entry = {
            page: label,
            method: request.method(),
            path: url.pathname,
          };
          // The sign-in request carries the access code, so its body is never read.
          if (url.pathname !== "/api/session/identity") {
            try {
              entry.body = request.postDataJSON() ?? undefined;
            } catch {
              entry.body = undefined;
            }
          }
          sent.push(entry);
        }
      });
      page.on("requestfailed", (request) => {
        if (request.failure()?.errorText !== "net::ERR_ABORTED")
          note({ kind: "request-failed", method: request.method() });
      });
      page.on("response", (response) => {
        if (response.status() < 400) return;
        const stepNow = current;
        const entry = {
          kind: "http-error",
          step: stepNow?.number,
          method: response.request().method(),
          path: new URL(response.url()).pathname,
          status: response.status(),
        };
        pending.push(
          response
            .json()
            .catch(() => null)
            .then((body) => {
              entry.code = body?.code;
              const wanted = stepNow?.expected?.find(
                (item) =>
                  item.seen < item.times &&
                  item.page === label &&
                  item.method === entry.method &&
                  item.path === entry.path &&
                  item.status === entry.status &&
                  item.code === entry.code,
              );
              if (wanted) wanted.seen += 1;
              entry.expected = !!wanted;
              note(entry);
            }),
        );
      });
      await page.goto(origin);
      await heading(page, "Sign in to Workflow Studio").waitFor();
      await press(page, "Switch fixture identity");
      const dialog = page.getByRole("dialog", {
        name: "Switch synthetic identity",
      });
      await write(
        dialog.getByLabel("Fixture access code"),
        "Fixture access code",
        codes[role],
      );
      await press(dialog, "Use fixture identity");
      await dialog.waitFor({ state: "hidden" });
      assert.equal(await page.locator(".identity-label").innerText(), role);
      await button(views(page), "Builder").waitFor();
      pages.set(label, page);
      return page;
    }
    /** Opens one address afresh, as a person who follows a link does. */
    const open = async (page, hash) => {
      await page
        .waitForLoadState("networkidle", { timeout: 4000 })
        .catch(() => {});
      await page.goto("about:blank");
      await page.goto(`${origin}/${hash}`);
      await page.locator(".identity-label").waitFor();
    };
    /** What one page sent to the API since `from` entries had been logged. */
    const sentBy = (label, from) =>
      sent.slice(from).filter((entry) => entry.page === label);

    stage = "sign in as each role";
    const analyst = await signIn("analyst");
    const developer = await signIn("developer");
    const owner = await signIn("release-owner");
    const requester = await signIn("requester");
    const reviewer = await signIn("reviewer");
    const ruleOwner = await signIn("rule-owner");
    await settled();
    assert.deepEqual(diagnostics, [], "signing in met no error and no refusal");

    // The type, as the Studio describes it ----------------------------------------------------

    stage = "read the type";
    current = {
      number: 0,
      name: stage,
      files: [],
      api: [],
      expected: [],
      regions: [],
    };
    const type = accepted(
      await call(analyst, "GET", `/api/workflow-types/${typeId}`),
    );
    const { label, noun, roles: blocks } = type.definition;
    assert.equal(type.definition.id, typeId);
    assert.deepEqual(
      type.pin,
      plan.pin,
      "the Studio offers the type that was planned",
    );
    const roleLabel = (role) =>
      role.ai_draft ? `${role.label} (draft)` : role.label;
    const optional = blocks.filter((role) => !role.required);
    const draftRole = blocks.find((role) => role.ai_draft);
    const reviewRole = blocks.find((role) => role.kind === "review");
    const saveRole = blocks.find((role) => role.kind === "publish");
    const ruleRole = blocks.find((role) => role.kind === "logic");
    assert.equal(!!draftRole, plan.applicable.draft);
    assert.equal(!!ruleRole, plan.applicable.rule);
    const ids = plan.workflow_ids;
    workflowId = ids.main;
    const workflowName = `${label} rehearsal`.slice(0, 80);
    const workflowHash = `#/workflows/${workflowId}`;
    const draftRoute = (spec) =>
      `/api/${spec.schema_version === 4 ? "logic/workflows" : "workflows"}/${spec.id}`;
    const validateRoute = (spec) =>
      spec.schema_version === 4 ? "/api/logic/validate" : "/api/validate";
    const cases = (page) => region(page, "Example cases");
    const releasePanel = (page) => region(page, "Release for activation");
    const requestPanel = (page) => region(page, `${label} request`);
    const requestStatus = (page) => region(page, `${label} request status`);
    const packet = (page) =>
      page.getByRole("article", { name: "Selected review packet" });
    /** Another draft of the type, made through the API to be changed in a way no screen offers. */
    const scratchDraft = async (id, suffix) =>
      accepted(
        await call(analyst, "POST", `/api/workflow-types/${typeId}/workflows`, {
          id,
          name: `${workflowName} ${suffix}`.slice(0, 80),
          optional: optional.map((role) => role.role),
        }),
        201,
      );
    const node = (spec, role) =>
      spec.nodes.find((item) => item.id === role.node);
    const versionsOf = async (id) =>
      accepted(await call(analyst, "GET", "/api/releases")).filter(
        (item) => item.workflow_id === id,
      );
    /** Opens one published version of a rule in the rule editor's dialog. */
    const openRule = async (page, opener, ruleId, version) => {
      await opener();
      const dialog = page.getByRole("dialog", { name: "Custom logic" });
      await pick(dialog.getByLabel("Rule", { exact: true }), "Rule", ruleId);
      await pick(
        dialog.getByLabel("Published version", { exact: true }),
        "Published version",
        String(version),
      );
      return dialog.getByRole("region", {
        name: "Version approval",
        exact: true,
      });
    };

    // The regions a person reads, each compared whole with what the Studio holds --------------

    /** The plain-language summary, part by part in the order it is read. */
    const summaryParts = (stored, within = null) => {
      const sections = summarySections.map(([key, title]) => [
        title,
        ...stored[key].map(squeezed),
      ]);
      const settings = stored.blocks.flatMap((block) => [
        squeezed(block.label),
        ...block.settings.map(squeezed),
      ]);
      assert.ok(
        sections.some((row) => row.length > 1) && settings.length,
        "the Studio holds a summary with lines in it",
      );
      return [
        {
          what: "the name and the description",
          within,
          cell: ":scope > h4, :scope > p:not(.pricing-meta)",
          expected: [
            [
              squeezed(stored.name),
              ...(stored.description ? [squeezed(stored.description)] : []),
            ],
          ],
        },
        {
          what: "every section and every block's settings",
          within,
          row: "section",
          cell: "h5, summary, li",
          expected: [...sections, ["Every block and setting", ...settings]],
        },
        {
          what: "the closing line, which is fixed wording",
          within,
          cell: ":scope > p.pricing-meta",
          expected: [[summaryClosing]],
        },
      ];
    };
    const sameSummary = (reader, scope, stored, messages) =>
      sameRegion(
        `the summary shown to the ${reader}`,
        region(scope, "Plain-language summary"),
        summaryParts(stored),
        { whole: true, messages },
      );
    /** The case evidence table: who ran it, every column, every row, every failure's reason. */
    const caseEvidenceParts = (run, within = null) => {
      for (const result of run.results)
        if (!result.passed)
          assert.ok(
            result.failures.length,
            "the Studio gives a reason for a failed case",
          );
      return [
        {
          what: "who ran the cases and when",
          within,
          cell: ":scope > p",
          expected: [
            [
              `Run by ${run.ran_by} at ${run.ran_at} in a disposable synthetic rehearsal.`,
            ],
          ],
        },
        {
          what: "the columns, whose headings are fixed wording beside the type's own",
          within,
          row: "thead tr",
          cell: "th",
          expected: [
            [
              "Case",
              "Reviewer",
              "Outcome",
              ...type.observed.map((field) => squeezed(field.label)),
              "Result",
            ],
          ],
        },
        {
          what: "every case's reviewer action, outcome, observed values and result",
          within,
          row: "tbody tr",
          cell: "th, td",
          expected: run.results.map((result) => [
            result.name,
            actionWords[result.action],
            `${result.actual_outcome ? outcomeWords[result.actual_outcome] : `Not decided (${result.status})`} (expected ${outcomeWords[result.expected_outcome]})`,
            ...type.observed.map(
              (field) =>
                `${result.observed[field.name] ?? "None"} (expected ${result.expected[field.name] ?? "Not stated"})`,
            ),
            result.passed
              ? "Passed"
              : squeezed(["Failed", ...result.failures].join(" ")),
          ]),
        },
      ];
    };
    const sameCaseEvidence = (reader, scope, run, messages) =>
      sameRegion(
        `the case evidence shown to the ${reader}`,
        region(scope, "Case results"),
        caseEvidenceParts(run),
        { whole: true, messages },
      );
    /** A deadline as the screens word it: the time in UTC, with the date on any other day. */
    const deadlineWords = (decideBy, checkedAt) => {
      const at = new Date(decideBy);
      const now = new Date(checkedAt);
      const format = (date, options) =>
        new Intl.DateTimeFormat("en-US", {
          timeZone: "UTC",
          ...options,
        }).format(date);
      const day = { year: "numeric", month: "numeric", day: "numeric" };
      const time = `${format(at, { hour: "2-digit", minute: "2-digit", hourCycle: "h23" })} UTC`;
      if (format(at, day) === format(now, day)) return time;
      const sameYear =
        format(at, { year: "numeric" }) === format(now, { year: "numeric" });
      return `${time} on ${format(at, { month: "short", day: "numeric", ...(sameYear ? {} : { year: "numeric" }) })}`;
    };
    /** One review's status as the status route reports it now, with its deadline in words. */
    const reviewStatus = async (page, reviewId) => {
      const status = accepted(
        await call(page, "GET", `/api/review-status/${reviewId}`),
      );
      const words =
        status.status === "pending" && status.decide_by
          ? deadlineWords(status.decide_by, status.checked_at)
          : null;
      return { status, words };
    };
    /**
     * The requester's request status: its heading, its run, the whole deadline while it waits,
     * why it is on hold, the reason it was returned, and its three controls. All of it, and
     * nothing else.
     */
    const sameRequestStatus = async (page, sentRun) => {
      const run = accepted(
        await call(page, "GET", `/api/runs/${sentRun.runId}`),
      );
      const review = accepted(
        await call(page, "GET", `/api/reviews/${sentRun.reviewId}`),
      );
      const { status, words } = await reviewStatus(page, sentRun.reviewId);
      const lines = [
        run.status === "completed" && review.status === "approved"
          ? "Approved"
          : runWords[run.status].status,
        `Run ${run.id}`,
      ];
      const messages = [];
      if (run.reason) lines.push(squeezed(run.reason.message));
      if (run.status === "awaiting_review") {
        assert.ok(words, "the Studio reports a deadline for a waiting request");
        lines.push(`A reviewer must decide by ${words}.`);
        if (!status.can_decide) {
          assert.deepEqual(
            [status.blocker, status.release_status],
            ["release_inactive", "quarantined"],
          );
          lines.push(suspended("Your request is on hold"));
          // The hold is also said as a status message.
          messages.push(suspended("Your request is on hold"));
        }
      }
      if (review.status === "rejected")
        lines.push(`Return reason ${squeezed(review.decision.reason)}`);
      await sameRegion(
        "the request status shown to the requester",
        requestStatus(page),
        [
          {
            what: "its heading and every line under it",
            cell: "h3, p",
            expected: [lines],
          },
          {
            what: "its controls, whose captions are fixed wording",
            cell: "button",
            expected: [
              ["Refresh status", "Open run history", "Start a new request"],
            ],
          },
        ],
        { whole: true, messages },
      );
      return { run, review, status, words, lines };
    };
    /** The reviewer's packet: every field the review block shows, where each came from, its value. */
    const samePacket = async (article, sentRun) => {
      const review = accepted(
        await call(reviewer, "GET", `/api/reviews/${sentRun.reviewId}`),
      );
      const { fields, origins } = review.packet;
      assert.deepEqual(
        Object.keys(fields).sort(),
        [
          ...Object.keys(node(frozen, reviewRole).bindings),
          ...(draftRole ? ["ai_summary"] : []),
        ].sort(),
        "the packet holds every field the type's review block shows",
      );
      await sameRegion(
        "the review packet shown to the reviewer",
        article.locator("section.review-proposal"),
        [
          {
            what: "its heading, which is fixed wording",
            cell: ":scope > h4",
            expected: [["Exact proposal"]],
          },
          {
            what: "every field, where it came from and its value",
            row: ".result-field",
            cell: "strong, strong + *, :scope > p, :scope > pre, :scope > .ranked-list-scroll, :scope > details > summary",
            // A list the rule recorded with ranks is a table in that rank order, with the
            // exact value as recorded behind its own summary.
            expected: Object.entries(fields).map(([name, value]) => [
              name,
              origins[name] === "ai_draft"
                ? "AI draft"
                : origins[name].replaceAll("_", " "),
              ...(rankedRows(value)
                ? [rankedTable(rankedRows(value)), "Exact value as recorded"]
                : [
                    typeof value === "object" && value !== null
                      ? squeezed(JSON.stringify(value, null, 2))
                      : squeezed(value),
                  ]),
            ]),
          },
        ],
        { whole: true },
      );
      for (const [name, value] of Object.entries(fields)) {
        const rows = rankedRows(value);
        if (!rows) continue;
        const table = article
          .locator(".result-field")
          .filter({
            has: reviewer.getByText(name, { exact: true }),
          })
          .locator("table.ranked-list tbody tr");
        // The rows a person reads are in rising recorded rank, one for each entry.
        assert.deepEqual(
          (await table.locator("td:first-child").allInnerTexts()).map(Number),
          rows.map((row) => row.rank),
          `the packet's ${name} reads in its recorded rank order`,
        );
      }
      return review;
    };
    /**
     * The draft in the packet is the text the scripted model returned for this request, and
     * it is the one field of the packet marked as an AI draft. Returns that text.
     */
    const draftOf = async (review, sentRun) => {
      const run = accepted(
        await call(reviewer, "GET", `/api/runs/${sentRun.runId}`),
      );
      const receipt = accepted(
        await call(
          reviewer,
          "GET",
          `/api/runs/${sentRun.runId}/evidence/${run.receipts[draftRole.node]}`,
        ),
      );
      const returned = Object.values(receipt.payload ?? {}).filter(
        (value) => typeof value === "string" && value,
      );
      assert.equal(receipt.model?.status, "candidate");
      assert.equal(returned.length, 1, "the scripted model returned one text");
      assert.equal(review.packet.fields.ai_summary, returned[0]);
      assert.deepEqual(
        Object.entries(review.packet.origins)
          .filter(([, source]) => source === "ai_draft")
          .map(([name]) => name),
        ["ai_summary"],
      );
      return returned[0];
    };
    /**
     * Where the reviewer sees a waiting review: its row in the inbox and the packet's header,
     * each with the workflow, the review's state, who submitted it, its times and the whole
     * deadline.
     */
    const sameReviewerDeadline = async (reviewId) => {
      const review = accepted(
        await call(reviewer, "GET", `/api/reviews/${reviewId}`),
      );
      const { status, words } = await reviewStatus(reviewer, reviewId);
      assert.deepEqual([status.status, status.can_decide], ["pending", true]);
      assert.ok(words);
      const { workflow_id: workflow, submitter } = review.packet;
      await sameRegion(
        "the review's row in the reviewer's inbox",
        reviewer
          .getByRole("navigation", { name: "Review packets" })
          .getByRole("button")
          .filter({ hasText: reviewId }),
        [
          {
            what: "the workflow, the state, who submitted it and when, the deadline and the packet",
            cell: "strong, .review-status, span.review-list-item-meta > span, time, span.review-list-item-meta:not(:has(*)), code",
            expected: [
              [
                workflow,
                reviewWords[review.status],
                submitter,
                `${reviewTime(review.packet.created_at)} UTC`,
                `Decide by ${words}`,
                // The request's own single values, so one packet can be told from another.
                ...Object.entries(review.packet.fields)
                  .filter(
                    ([name, value]) =>
                      review.packet.origins[name] === "caller" &&
                      ["string", "number", "boolean"].includes(typeof value),
                  )
                  .map(([name, value]) => `${name} ${String(value)}`),
                reviewId,
              ],
            ],
          },
        ],
        { whole: true },
      );
      const header = packet(reviewer).locator("header.review-packet-header");
      await sameRegion(
        "the header of the reviewer's packet",
        header,
        [
          {
            what: "the workflow, the state, who submitted it, when it expires and the deadline",
            cell: "h3, .review-status, dt, dd, p.review-packet-context time",
            expected: [
              [
                workflow,
                reviewWords[review.status],
                "Submitted by",
                submitter,
                "Expires (UTC)",
                reviewTime(review.packet.expires_at),
                `Decide by ${words}`,
              ],
            ],
          },
        ],
        { whole: true },
      );
      assert.equal(
        await header
          .locator("p.review-packet-context time")
          .getAttribute("datetime"),
        status.decide_by,
      );
      return { status, words };
    };
    // This fresh workspace has only the rehearsed generic type active. Its
    // requester must see both empty states, and no other status or alert.
    const runMessages = [
      "No active pricing workflow is available here. No pricing requests in your history yet.",
    ];
    /**
     * The rule step's receipt in the inspector: the rule, the row it chose, every clause, and
     * so what it recommended for this run, whatever the example cases happen to assert.
     * `stepName` is what the run's page calls the rule's step.
     */
    const sameRuleExplanation = async (page, run, stepName, history) => {
      const receipt = accepted(
        await call(
          page,
          "GET",
          `/api/runs/${run.id}/evidence/${run.receipts[ruleRole.node]}`,
        ),
      );
      const { pin, evaluator, explanation } = receipt.logic;
      const recommended = Object.entries(receipt.payload ?? {});
      assert.ok(
        recommended.length,
        "the rule's receipt holds what it recommended",
      );
      // The receipt is whole: it holds every output the frozen rule declares, no error,
      // and the digest the Studio keeps for exactly these outputs.
      const rule = frozen?.logic_definitions?.[pin.digest]?.definition;
      assert.ok(rule, "the frozen release holds the rule the receipt names");
      assert.deepEqual(
        recommended.map(([name]) => name).sort(),
        rule.output_fields.map((field) => field.name).sort(),
        "the receipt holds every output the rule declares",
      );
      assert.equal(receipt.logic.error ?? null, null);
      assert.equal(
        studioDigest(receipt.payload),
        receipt.content_digest,
        "the receipt's digest is over exactly these outputs",
      );
      // Each output the explanation traces must be the value the receipt holds. An output
      // with no clause in the explanation is accepted only when the explanation says it
      // was truncated, and the whole receipt is attested above.
      for (const [name, value] of recommended) {
        const traced = explanation.entries.filter(
          (entry) => entry.field === name,
        );
        if (traced.length)
          assert.ok(
            traced.some((entry) => sameValue(entry.value, value)),
            `the receipt's explanation gives ${name}`,
          );
        else
          assert.equal(
            explanation.truncated,
            true,
            `the receipt's explanation gives ${name}, or says it was truncated`,
          );
      }
      assert.ok(
        explanation.entries.length,
        "the receipt's explanation has clauses",
      );
      const opener = page.getByRole("button", { name: stepName }).first();
      await named(opener, stepName);
      await opener.click();
      const inspector = page.locator("section.receipt-detail");
      await inspector.getByText("Rule explanation").click();
      const parts = [
        {
          what: "its title, which is fixed wording",
          cell: ":scope > summary",
          expected: [["Rule explanation"]],
        },
        {
          what: "the rule, its version and its evaluator",
          row: ":scope > dl.logic-value-list > div",
          cell: "dt, dd",
          expected: [
            ["Rule", `${pin.id} · Version ${pin.version}`],
            ["Digest", pin.digest],
            ["Evaluator", evaluator],
          ],
        },
      ];
      if (explanation.selected_row)
        parts.push({
          what: "the row the rule chose",
          cell: ".logic-subgroup > p:first-of-type",
          expected: [
            [
              `Selected row ${explanation.selected_row === "otherwise" ? "Otherwise" : explanation.selected_row}`,
            ],
          ],
        });
      parts.push({
        what: "every clause and what it gave, the recommendation among them",
        row: "ol.logic-clause-list > li",
        cell: ":scope > dl > div > dt, :scope > dl > div > dd",
        expected: explanation.entries.map((entry) =>
          Object.entries(entry).flatMap(([name, value]) => [
            name,
            shownValue(value),
          ]),
        ),
      });
      if (explanation.truncated)
        parts.push({
          what: "the note that the explanation was truncated",
          cell: ".logic-subgroup > p:last-of-type",
          expected: [["Explanation detail was truncated."]],
        });
      await sameRegion(
        `the rule explanation in the receipt inspector${history}`,
        inspector.locator("details.logic-receipt"),
        parts,
        { whole: true, messages: runMessages },
      );
      await inspector.scrollIntoViewIfNeeded();
      return Object.fromEntries(recommended);
    };
    /**
     * One run's own page: its row in the run list and its summary line, each with when the
     * run was made; every step with how it ended; the request; the decision and its reason;
     * the AI draft; the saved result with every field and value; and the rule step's receipt.
     * `frozenSpec` is the version's frozen workflow; without it the screen shows what the run
     * itself kept, as it does for a version that is not active.
     */
    const sameRunPage = async (page, sentRun, frozenSpec) => {
      const run = accepted(
        await call(page, "GET", `/api/runs/${sentRun.runId}`),
      );
      const review = accepted(
        await call(page, "GET", `/api/reviews/${sentRun.reviewId}`),
      );
      assert.ok(["completed", "rejected"].includes(run.status));
      const history = frozenSpec ? "" : " of a suspended version's run";
      await region(page, "Pricing requests, version 2")
        .getByRole("status")
        .filter({ hasText: "No active pricing workflow is available here." })
        .filter({ hasText: "No pricing requests in your history yet." })
        .waitFor();
      await sameRegion(
        `the run's row in the run list${history}`,
        page.locator(".history-row").filter({ hasText: run.id }),
        [
          {
            what: "the workflow, the run, its version, its outcome and when it was made",
            cell: ":scope > .history-entry, :scope > .history-entry + *, :scope > .status-word, :scope > time",
            expected: [
              [
                `${squeezed(run.workflow_name)} ${run.id}`,
                `v${run.version}`,
                runWords[run.status].listed,
                clock(run.created_at),
              ],
            ],
          },
        ],
        { whole: true, messages: runMessages },
      );
      await sameRegion(
        `the run summary${history}`,
        page.locator(".run-header"),
        [
          {
            what: "the workflow, the outcome, the run, when it was made and its version",
            cell: ".run-heading-title, .run-status, .run-id, .run-header-meta > *:not(svg)",
            expected: [
              [
                squeezed(run.workflow_name),
                runWords[run.status].summarised,
                run.id,
                clock(run.created_at),
                "·",
                `Version ${run.version}`,
              ],
            ],
          },
        ],
        { whole: true, messages: runMessages },
      );
      // How each step ended, from the run's own record of its steps.
      const latest = new Map();
      for (const item of run.steps) latest.set(item.node_id, item);
      const ended = (item) =>
        !item
          ? "Not reached"
          : item.status !== "completed"
            ? `Not completed (${item.status})`
            : item.outcome === "rejected"
              ? "Returned"
              : item.outcome === "approved"
                ? "Approved"
                : "Completed";
      const listed = frozenSpec
        ? frozenSpec.nodes.map((item) => [
            squeezed(item.label),
            ended(latest.get(item.id)),
          ])
        : [...latest.values()].map((item) => [
            squeezed(item.label),
            ended(item),
          ]);
      const reviewNode = review.packet.node_id;
      assert.equal(reviewNode, reviewRole.node);
      assert.equal(
        ended(latest.get(reviewNode)),
        outcomeWords[run.status === "completed" ? "approved" : "returned"],
      );
      const title = frozenSpec
        ? `${label} step history`
        : "Certified workflow step history";
      const details = region(page, title);
      const parts = [
        {
          what: "the title, the version and the release",
          cell: ":scope > header > *",
          expected: [
            [
              title,
              `Workflow version ${run.version}`,
              `Release ${run.release_id} · ${run.release_digest}`,
            ],
          ],
        },
        {
          what: "the request",
          row: 'section[aria-label="Request"] dl > div',
          cell: "dt, dd",
          expected: Object.entries(run.inputs).map(([name, value]) => [
            name,
            printed(value),
          ]),
        },
        {
          what: "every step and how it ended",
          row: "[data-pricing-step]",
          cell: ":scope > h4, :scope > h4 + *",
          expected: listed,
        },
        {
          what: "who decided, when and why",
          row: `[data-pricing-step="${reviewNode}"] > div:has(> p)`,
          cell: "p",
          expected: [
            [
              `Reviewed by ${review.decision.reviewer} · ${review.decision.decided_at}`,
              `${review.decision.decision === "reject" ? "Return reason" : "Decision reason"} ${squeezed(review.decision.reason)}`,
            ],
          ],
        },
      ];
      if (draftRole)
        parts.push({
          what: "the AI draft, marked as a draft and as left out of the result",
          row: ".result-field",
          cell: "strong, strong + *, p",
          expected: [
            [
              frozenSpec ? roleLabel(draftRole) : "AI draft",
              "AI draft",
              squeezed(review.packet.fields.ai_summary),
              draftNote,
            ],
          ],
        });
      if (ruleRole && run.receipts[ruleRole.node]) {
        // PC-03: the rule's step names what it recommended, as its receipt holds it, under
        // the name the type gives that value. A suspended version's run is shown without its
        // frozen definition, so the page does not know its type and uses the rule's own name.
        const ruleReceipt = accepted(
          await call(
            page,
            "GET",
            `/api/runs/${run.id}/evidence/${run.receipts[ruleRole.node]}`,
          ),
        );
        const names = new Map(
          type.observed.map((field) => [
            field.path?.length === 1 ? field.path[0] : field.name,
            field.label,
          ]),
        );
        parts.push({
          what: "what the rule recommended, in the rule's step",
          row: `[data-step-recommendation="${ruleRole.node}"] > div`,
          cell: "dt, dd",
          expected: Object.entries(ruleReceipt.payload ?? {}).map(
            ([name, value]) => [
              squeezed((frozenSpec && names.get(name)) || name),
              value === null ? "None" : printed(value),
            ],
          ),
        });
      }
      await sameRegion(
        `the step history${history || " of the run"}`,
        details,
        parts,
        { messages: runMessages },
      );
      const saved = details.locator('section[aria-label="Saved result"]');
      if (run.status === "completed") {
        assert.equal(run.result.review, "approved");
        await sameRegion(
          `the saved result in the step history${history}`,
          saved,
          [
            {
              what: "its heading and note, which are fixed wording",
              cell: ":scope > h4, :scope > p",
              expected: [
                [
                  "Saved result",
                  "Saved after the reviewer approved the request.",
                ],
              ],
            },
            {
              what: "every field and its value",
              row: "dl > div",
              cell: "dt, dd",
              expected: Object.entries(run.result.fields).map(
                ([name, value]) => [name, printedSaved(value)],
              ),
            },
          ],
          { whole: true, messages: runMessages },
        );
        assert.ok(!("ai_summary" in run.result.fields));
        assert.ok(
          !Object.values(run.result.origins ?? {}).includes("ai_draft"),
        );
        if (draftRole)
          assert.ok(
            !JSON.stringify(run.result.fields).includes(
              JSON.stringify(review.packet.fields.ai_summary).slice(1, -1),
            ),
            "the saved result holds none of the draft's text",
          );
      } else {
        // A returned request saved nothing: no result is shown and the Studio holds none.
        assert.equal(await saved.count(), 0);
        assert.equal(run.result ?? null, null);
      }
      const recommended = ruleRole
        ? await sameRuleExplanation(
            page,
            run,
            frozenSpec
              ? node(frozenSpec, ruleRole).label
              : latest.get(ruleRole.node).label,
            history,
          )
        : null;
      return { run, review, recommended };
    };

    // T2 ---------------------------------------------------------------------------------------

    const created = `${label} draft created. Run its example cases before submitting it.`;
    await step("build", async () => {
      await press(views(analyst), "Builder", { icon: true });
      await press(analyst, "New workflow");
      const dialog = analyst.getByRole("dialog", { name: "New workflow" });
      await tick(
        dialog.getByRole("radio", { name: label, exact: true }),
        label,
      );
      for (const role of optional)
        await tick(
          dialog.getByRole("checkbox", { name: roleLabel(role), exact: true }),
          roleLabel(role),
        );
      await write(
        dialog.getByRole("textbox", { name: "Workflow name" }),
        "Workflow name",
        workflowName,
      );
      await write(
        dialog.getByRole("textbox", { name: "Workflow ID" }),
        "Workflow ID",
        workflowId,
      );
      await press(dialog, "Create draft");
      await dialog.waitFor({ state: "hidden" });
      await analyst.waitForURL((url) => url.hash === workflowHash);
      await heading(analyst, `${label} blocks`).waitFor();
      await text(analyst, noProblems).waitFor();
      await text(
        region(analyst, "Compare draft examples"),
        "Optional synthetic rehearsal. It leaves submission and activation checks unchanged.",
      ).waitFor();
      const draft = accepted(
        await call(analyst, "GET", `/api/workflows/${workflowId}`),
      );
      assert.equal(draft.authoring_surface, "canvas");
      assert.deepEqual(draft.spec.certified_type, plan.pin);
      assert.equal(draft.spec.name, workflowName);
      assert.deepEqual(
        draft.spec.nodes.map((item) => item.id).sort(),
        blocks.map((role) => role.node).sort(),
      );
      await sameRegion(
        "the builder shown to the analyst",
        region(analyst, `${label} blocks`),
        [
          {
            what: "the workflow's name and description, as the draft holds them",
            cell: "#type-workflow-name, #type-workflow-description",
            expected: [
              [squeezed(draft.spec.name), squeezed(draft.spec.description)],
            ],
          },
          {
            what: "every block: what it is, whether it is required, what it does and the name the draft gives it",
            row: "ol.type-blocks > li",
            cell: "h4, h4 + *, :scope > p, input",
            expected: blocks.map((role) => [
              roleLabel(role),
              role.required ? "Required" : "Optional",
              squeezed(role.detail),
              squeezed(node(draft.spec, role).label),
            ]),
          },
        ],
        { messages: [created, noProblems] },
      );
      await shot(analyst, "builder");
      save("draft", {
        workflow_id: draft.spec.id,
        name: draft.spec.name,
        certified_type: draft.spec.certified_type,
        revision: draft.revision,
        blocks: draft.spec.nodes.map((item) => ({
          id: item.id,
          kind: item.kind,
          label: item.label,
        })),
      });
    });

    // T3 ---------------------------------------------------------------------------------------

    /**
     * Changes a scratch draft of the type in the builder, as an analyst does, saves it there,
     * and shows that the Studio refuses it: its refusal is read on the screen where the change
     * was made, submission is refused and no version is made. `act` makes the change on screen
     * and returns the row whose refusal is read; `saved` checks what the Studio now holds.
     */
    const refuseOnScreen = async (id, suffix, act, saved, code) => {
      const draft = await scratchDraft(id, suffix);
      await open(analyst, `#/workflows/${draft.spec.id}`);
      const builder = region(analyst, `${label} blocks`);
      await text(builder, noProblems).waitFor();
      const row = await act(builder);
      await builder
        .getByText(/^The server found [0-9]+ problems? with this draft\.$/)
        .waitFor();
      await press(analyst, "Save draft");
      await analyst
        .getByText("Save the draft to run its example cases.")
        .waitFor({ state: "detached" });
      const kept = accepted(
        await call(analyst, "GET", `/api/workflows/${draft.spec.id}`),
      );
      assert.ok(kept.revision > draft.revision, "the builder saved the draft");
      saved(kept.spec);
      const checked = accepted(
        await call(analyst, "POST", validateRoute(kept.spec), kept.spec),
      );
      assert.equal(checked.valid, false);
      const issue = checked.issues.find((item) => item.code === code);
      assert.ok(issue, `expected ${code} among ${checked.issues.map((item) => item.code)}`);
      // The refusal is shown on the row of the block it names.
      await text(row, issue.message).waitFor();
      refused(
        await call(analyst, "POST", `/api/workflows/${draft.spec.id}/publish`, {
          revision: kept.revision,
        }),
        422,
        "invalid_workflow",
      );
      assert.deepEqual(await versionsOf(draft.spec.id), []);
      // With the draft refused, nothing on the screen submits it.
      const submit = button(analyst, "Submit for activation");
      if (await submit.count()) assert.equal(await submit.isDisabled(), true);
      await shot(analyst, suffix);
      save("refused-draft", {
        workflow_id: draft.spec.id,
        refused_with: code,
        message: issue.message,
        at_submission: "invalid_workflow",
        changed_on_screen: true,
      });
      return { row, issue };
    };
    const blockRow = (builder, role) =>
      builder
        .getByRole("list", { name: `${label} blocks` })
        .getByRole("listitem", { name: roleLabel(role), exact: true });
    const onScreenNote =
      "The change is made and saved in the builder. Submission is then sent through the API, as no screen submits a draft the server has refused.";
    if (draftRole)
      await step("draft_refused", async (note) => {
        // 6D: the builder lets a block read another block's output (BU-01), so the AI draft's
        // text is wired into the saved result on screen, and refused on the saved result's row.
        note(onScreenNote);
        const catalog = accepted(await call(analyst, "GET", "/api/catalog"));
        const operation = catalog.find(
          (item) => item.operation.id === draftRole.operation,
        )?.operation;
        assert.ok(operation?.outputs?.length);
        const output = operation.outputs[0].name;
        // A new draft names its blocks as the type's own graph does.
        const draftLabel = type.definition.variants
          .flatMap((variant) => variant.nodes)
          .find((item) => item.id === draftRole.node).label;
        await refuseOnScreen(
          ids.draft_saved,
          "draft-saved",
          async (builder) => {
            const row = blockRow(builder, saveRole);
            const fields = row.getByRole("group", {
              name: `Fields ${roleLabel(saveRole)} reads from other blocks`,
            });
            await fields.locator("summary").click();
            await fields
              .getByLabel(`${roleLabel(saveRole)} reads`, { exact: true })
              .selectOption({ label: `${draftLabel} · ${output}` });
            await press(fields, "Read field");
            return row;
          },
          (spec) =>
            assert.ok(
              Object.values(node(spec, saveRole).bindings).some(
                (binding) => binding.source === draftRole.node && binding.field === output,
              ),
              "the saved result reads the AI draft's text",
            ),
          "draft_authority",
        );
      });
    else
      notApplicable(
        "draft_refused",
        "This type has no AI draft block, so there is no AI text to wire to the saved result.",
      );
    await step("review_required", async (note) => {
      // 6D: the typed builder removes any block (BU-01), so the review is removed on screen,
      // the draft is saved there, and the refusal is read on the review block's own row.
      note(onScreenNote);
      const reviewLabel = roleLabel(reviewRole);
      const { row } = await refuseOnScreen(
        ids.no_review,
        "no-review",
        async (builder) => {
          const row = blockRow(builder, reviewRole);
          await press(row, `Remove ${reviewLabel}`);
          return row;
        },
        (spec) => {
          assert.equal(node(spec, reviewRole), undefined);
          assert.equal(
            spec.edges.some((edge) => [edge.source, edge.target].includes(reviewRole.node)),
            false,
          );
        },
        `${type.definition.code_prefix}_block_missing`,
      );
      await text(row, `This draft has no ${reviewLabel} block.`).waitFor();
    });

    await step("uncertified", async (note) => {
      // In the browser the analyst is offered certified types only.
      await open(analyst, workflowHash);
      await press(analyst, "New workflow");
      const dialog = analyst.getByRole("dialog", { name: "New workflow" });
      await dialog.getByRole("radio", { name: label, exact: true }).waitFor();
      assert.equal(
        await dialog.getByRole("radio", { name: "Blank workflow" }).count(),
        0,
      );
      await text(
        dialog,
        "Your role can build certified workflow types only.",
      ).waitFor();
      await shot(analyst, "new-workflow-dialog", false);
      await press(dialog, "Cancel");
      await dialog.waitFor({ state: "hidden" });
      // A developer, who may, saves one. The analyst can open it and cannot change it.
      const plain = {
        id: ids.plain,
        name: "Rehearsal workflow of no type",
        description: "",
        schema_version: 1,
        inputs: [],
        example_input: {},
        nodes: [
          {
            id: "result",
            kind: "publish",
            label: "Save result",
            bindings: {},
            operation: null,
            equals: null,
            position: { x: 50, y: 0 },
          },
        ],
        edges: [],
      };
      note(
        "The workflow of no type is saved by the developer through the API, so that there is one for the analyst to open.",
      );
      const made = accepted(
        await call(developer, "PUT", `/api/workflows/${plain.id}`, {
          spec: plain,
          revision: 0,
        }),
      );
      await open(analyst, `#/workflows/${plain.id}`);
      await heading(analyst, plain.name).first().waitFor();
      await text(
        analyst,
        "Your role can build certified workflow types only. This workflow is read-only.",
      ).waitFor();
      assert.equal(await button(analyst, "Save draft").isDisabled(), true);
      await shot(analyst, "read-only");
      note(
        "The screen gives the analyst no way to save this workflow, so both saves are tried through the API.",
      );
      const over = await call(analyst, "PUT", `/api/workflows/${plain.id}`, {
        spec: { ...plain, name: "Changed by the analyst" },
        revision: made.revision,
      });
      const fresh = await call(
        analyst,
        "PUT",
        `/api/workflows/${ids.plain_analyst}`,
        {
          spec: { ...plain, id: ids.plain_analyst },
          revision: 0,
        },
      );
      refused(over, 403, "uncertified_workflow");
      refused(fresh, 403, "uncertified_workflow");
      const kept = accepted(
        await call(developer, "GET", `/api/workflows/${plain.id}`),
      );
      assert.equal(kept.spec.name, plain.name);
      assert.equal(kept.revision, made.revision);
      refused(
        await call(developer, "GET", `/api/workflows/${ids.plain_analyst}`),
        404,
        "unavailable",
      );
    });

    // T2, continued ----------------------------------------------------------------------------

    let release;
    // What the analyst confirmed: the results and the summary, by the Studio's own digests.
    let confirmed;
    // The workflow as the activated version froze it.
    let frozen;
    await step("rehearse", async (note) => {
      await open(analyst, workflowHash);
      const panel = cases(analyst);
      const group = (index) =>
        panel.getByRole("group", { name: `Case ${index + 1}`, exact: true });
      await group(type.cases.length - 1).waitFor();
      await text(analyst, noProblems).waitFor();
      assert.equal(
        await panel.getByRole("group", { name: /^Case [0-9]+$/ }).count(),
        type.cases.length,
      );
      const confirm = button(panel, confirmWords);
      const submit = button(panel, "Submit for activation");
      const ranWords = (count) =>
        `Cases ran: ${count} of ${type.cases.length} passed.`;
      const ran = (count) =>
        panel
          .getByRole("status")
          .getByText(ranWords(count))
          .waitFor({ timeout: 90_000 });
      const draft = accepted(
        await call(analyst, "GET", `/api/workflows/${workflowId}`),
      );
      const at = { revision: draft.revision };
      const held = async () =>
        accepted(
          await call(
            analyst,
            "GET",
            `/api/workflows/${workflowId}/cases?revision=${draft.revision}`,
          ),
        );
      const tryConfirm = (state, resultsDigest) =>
        call(analyst, "POST", `/api/workflows/${workflowId}/cases/confirm`, {
          ...at,
          results_digest: resultsDigest,
          summary_digest: state.summary.digest,
        });
      const trySubmit = () =>
        call(analyst, "POST", `/api/workflows/${workflowId}/publish`, at);
      note(
        "While the gate is not met the Confirm and Submit controls are disabled, so each is also tried through the API to show the Studio's own refusal.",
      );

      // Before any case has run: nothing can be confirmed or submitted.
      const before = await held();
      assert.deepEqual(
        [before.run ?? null, before.can_confirm, before.ready],
        [null, false, false],
      );
      assert.equal(await confirm.isDisabled(), true);
      assert.equal(await submit.isDisabled(), true);
      await sameSummary("analyst", panel, before.summary, [noProblems]);
      refused(
        await tryConfirm(before, "0".repeat(64)),
        409,
        "type_results_changed",
      );
      refused(await trySubmit(), 409, "type_cases_required");

      // The gate needs three passing cases with an approval and a return among them. With
      // every case of one outcome expecting the other, none of that outcome passes.
      const approvals = type.cases.filter(
        (item) => item.expected_outcome === "approved",
      );
      const fewer =
        type.cases.length - approvals.length <= approvals.length
          ? "returned"
          : "approved";
      const other = fewer === "returned" ? "approved" : "returned";
      const flipped = type.cases
        .map((item, index) => ({ item, index }))
        .filter(({ item }) => item.expected_outcome === fewer);
      const expect = async (indexes, outcome) => {
        for (const index of indexes)
          await choose(
            analyst,
            group(index),
            "Expected outcome",
            outcomeWords[outcome],
          );
        await text(
          panel,
          "Cases changed. Run them again to update results.",
        ).waitFor();
        await press(panel, "Run cases");
      };
      await expect(
        flipped.map(({ index }) => index),
        other,
      );
      const failing = type.cases.length - flipped.length;
      await ran(failing);
      const blocked = await held();
      assert.deepEqual([blocked.can_confirm, blocked.ready], [false, false]);
      for (const { item } of flipped)
        assert.equal(
          blocked.run.results.find((result) => result.name === item.name)
            .passed,
          false,
        );
      // Every row, the failed ones with the reason the Studio gives.
      await sameCaseEvidence("analyst", panel, blocked.run, [
        noProblems,
        ranWords(failing),
      ]);
      assert.equal(await confirm.isDisabled(), true);
      assert.equal(await submit.isDisabled(), true);
      await sameRegion(
        "what the analyst is told is still needed",
        panel.getByRole("list", { name: "Before you can submit", exact: true }),
        [
          {
            what: "every blocker",
            row: "li",
            expected: blocked.blockers.map((item) => [squeezed(item)]),
          },
        ],
        { whole: true, messages: [noProblems, ranWords(failing)] },
      );
      refused(
        await tryConfirm(blocked, blocked.run.results_digest),
        409,
        "type_cases_failing",
      );
      refused(await trySubmit(), 409, "type_cases_required");
      await shot(analyst, "cases-failing");
      const observed = {
        before_any_run: { blockers: before.blockers },
        blocked: { failing: flipped.length, blockers: blocked.blockers },
      };
      if (flipped.length > 1) {
        // Recorded, not judged: what the gate answers while exactly one case still fails.
        await expect(
          flipped.slice(1).map(({ index }) => index),
          fewer,
        );
        await ran(type.cases.length - 1);
        const one = await held();
        observed.with_one_case_failing = {
          passed: one.run.results.filter((result) => result.passed).length,
          of: one.run.results.length,
          can_confirm: one.can_confirm,
          blockers: one.blockers,
        };
        note(
          `With one of ${type.cases.length} cases failing, the Studio answered can_confirm ${one.can_confirm}. This is recorded as observed and is not judged here.`,
        );
      }
      await expect([flipped[0].index], fewer);
      await ran(type.cases.length);

      // Every case passes, an approval and a return among them, and nothing is confirmed yet.
      const passing = await held();
      const passed = [noProblems, ranWords(type.cases.length)];
      assert.equal(passing.run.results.length, type.cases.length);
      assert.ok(passing.run.results.every((result) => result.passed));
      assert.deepEqual(
        [
          ...new Set(
            passing.run.results.map((result) => result.actual_outcome),
          ),
        ].sort(),
        ["approved", "returned"],
      );
      assert.deepEqual([passing.can_confirm, passing.ready], [true, false]);
      await sameCaseEvidence("analyst", panel, passing.run, passed);
      await sameSummary("analyst", panel, passing.summary, passed);
      assert.equal(passing.summary.digest, before.summary.digest);
      await text(
        panel,
        "Read and confirm the summary for these results.",
      ).waitFor();
      assert.equal(await submit.isDisabled(), true);
      refused(await trySubmit(), 409, "type_cases_required");
      assert.deepEqual(await versionsOf(workflowId), []);
      await shot(analyst, "cases-passed");

      await press(panel, confirmWords);
      await panel.getByText(/^Summary confirmed by analyst at /).waitFor();
      await text(panel, "Ready to submit for activation.").waitFor();
      const ready = await held();
      assert.equal(ready.ready, true);
      assert.deepEqual(
        [
          ready.confirmation.confirmed_by,
          ready.confirmation.results_digest,
          ready.confirmation.summary_digest,
        ],
        ["analyst", passing.run.results_digest, passing.summary.digest],
      );
      assert.equal(
        squeezed(
          await panel
            .getByText(/^Summary confirmed by analyst at /)
            .innerText(),
        ),
        `Summary confirmed by analyst at ${ready.confirmation.confirmed_at}.`,
      );
      confirmed = {
        results_digest: passing.run.results_digest,
        summary_digest: passing.summary.digest,
        confirmed_at: ready.confirmation.confirmed_at,
      };
      await press(panel, "Submit for activation");
      await panel
        .getByText(/^Version [0-9]+ submitted for activation\.$/)
        .waitFor();
      const version = releasePanel(analyst);
      await text(version, submitted).waitFor();
      await text(
        version,
        "Your role cannot activate versions. A release owner activates this version after reading its evidence.",
      ).waitFor();
      assert.equal(await button(version, "Activate").count(), 0);
      await shot(analyst, "submitted");
      const listed = await versionsOf(workflowId);
      assert.equal(listed.length, 1);
      release = listed[0];
      note(
        "The analyst's screen shows no Activate control, so activation is tried through the API.",
      );
      refused(
        await call(analyst, "POST", `/api/releases/${release.id}/activate`),
        403,
        "permission_denied",
      );
      const standing = accepted(
        await call(analyst, "GET", `/api/releases/${release.id}/governance`),
      );
      assert.deepEqual(
        [standing.status, standing.publisher, standing.release_digest],
        ["published", "analyst", release.digest],
      );
      save("gate", observed);
      save("submitted-version", {
        release_id: release.id,
        version: release.version,
        release_digest: standing.release_digest,
        submitted_by: standing.publisher,
        status: standing.status,
        confirmed,
        results: passing.run.results.map((result) => ({
          name: result.name,
          passed: result.passed,
          outcome: result.actual_outcome,
          observed: result.observed,
        })),
      });
    });

    // T4 ---------------------------------------------------------------------------------------

    if (ruleRole)
      await step("rule", async (note) => {
        const main = accepted(
          await call(analyst, "GET", `/api/workflows/${workflowId}`),
        ).spec;
        const pin = node(main, ruleRole).logic;
        const rulePath = `/api/logic/definitions/${pin.id}`;
        const approvals = (page) =>
          call(page, "GET", "/api/logic/approvals?include_context=true");
        const entry = (rows, version) =>
          rows.find(
            (row) => row.logic_id === pin.id && row.version === version,
          );
        const before = entry(accepted(await approvals(developer)), pin.version);
        assert.equal(before.status, "approved");
        assert.equal(
          before.is_author,
          true,
          "The developer shipped this rule with the type.",
        );
        assert.notEqual(before.approved_by, "developer");
        note(
          `The type's rule version ${pin.version} arrived approved by ${before.approved_by} when the workspace was seeded, so the refusals are shown with a new version written by the same author. The new version is saved, tested and published through the API.`,
        );
        const shipped = accepted(
          await call(developer, "GET", `${rulePath}/versions/${pin.version}`),
        );
        const definition = {
          ...shipped.definition,
          description: `${shipped.definition.description} Rehearsal revision.`,
        };
        const saved = accepted(
          await call(developer, "PUT", rulePath, {
            revision: 0,
            visibility: "shared",
            workflow_id: null,
            definition,
            case_reasons: {},
          }),
        );
        const at = { revision: saved.revision, digest: saved.digest };
        assert.equal(
          accepted(await call(developer, "POST", `${rulePath}/test`, at))
            .passed,
          true,
        );
        const next = accepted(
          await call(developer, "POST", `${rulePath}/publish`, at),
        );
        assert.ok(next.version > pin.version);
        assert.notEqual(next.digest, pin.digest);
        const waitingEntry = entry(
          accepted(await approvals(developer)),
          next.version,
        );
        assert.deepEqual(
          [waitingEntry.status, waitingEntry.is_author],
          ["unapproved", true],
        );
        // The author asks to approve their own version.
        const own = await call(
          developer,
          "POST",
          `${rulePath}/versions/${next.version}/approval`,
          { digest: next.digest },
        );
        refused(own, 403, "permission_denied");
        note(
          "permission_denied shows that the author's role lacks the right to approve rules. No demo role holds both rights, so this step does not reach the rule that a person may not approve their own version. That rule is proved by test_approval_checks_the_reader_author_and_digest_before_any_write, not by this step.",
        );
        assert.equal(
          entry(accepted(await approvals(developer)), next.version).status,
          "unapproved",
        );
        // A draft of the type whose rule block pins the new, unapproved version.
        note(
          "The builder for a certified type offers no control that changes the rule version a block pins, so the draft is changed through the API.",
        );
        const draft = await scratchDraft(ids.new_rule, "new-rule");
        const spec = structuredClone(draft.spec);
        const block = node(spec, ruleRole);
        const definitions = { ...spec.logic_definitions };
        delete definitions[block.logic.digest];
        block.logic = {
          id: next.id,
          version: next.version,
          digest: next.digest,
        };
        spec.logic_definitions = { ...definitions, [next.digest]: next };
        const kept = accepted(
          await call(analyst, "PUT", draftRoute(spec), {
            spec,
            revision: draft.revision,
          }),
        );
        const unapproved = await call(
          analyst,
          "POST",
          `/api/workflows/${spec.id}/publish`,
          {
            revision: kept.revision,
          },
        );
        refused(unapproved, 409, "rule_unapproved");
        assert.deepEqual(await versionsOf(spec.id), []);
        // On the author's screen the version waits, with no control that approves it.
        await open(developer, `#/workflows/${ids.plain}`);
        const ownView = await openRule(
          developer,
          async () => {
            const opener = developer
              .getByRole("button", { name: "Custom logic" })
              .first();
            await named(opener, "Custom logic");
            await opener.click();
          },
          pin.id,
          next.version,
        );
        await sameRegion(
          "the approval state shown to the rule's author",
          ownView,
          [
            {
              what: "the state and what the author is told, which are fixed wording",
              cell: "p",
              expected: [
                [
                  "Waiting for approval",
                  "A different person must approve this version.",
                ],
              ],
            },
          ],
          { whole: true, messages: ["Waiting for approval"] },
        );
        assert.equal(await button(ownView, "Approve this version").count(), 0);
        await shot(developer, "author-cannot-approve", false);
        await developer.keyboard.press("Escape");

        // A second person, the release owner, reads the version and approves it in the Studio.
        await open(owner, workflowHash);
        const approval = await openRule(
          owner,
          () => press(owner, "Browse rules"),
          pin.id,
          next.version,
        );
        await text(approval, "Waiting for approval").waitFor();
        await press(approval, "Approve this version");
        await press(approval, "Confirm approval");
        await approval.getByText(/^Approved by a second person · /).waitFor();
        await shot(owner, "second-person-approves", false);
        await owner.keyboard.press("Escape");
        const after = entry(accepted(await approvals(owner)), next.version);
        assert.deepEqual(
          [after.status, after.approved_by, after.digest],
          ["approved", "release-owner", next.digest],
        );
        // The same submission is no longer refused for its rule; it now reaches the case gate.
        const then = await call(
          analyst,
          "POST",
          `/api/workflows/${spec.id}/publish`,
          {
            revision: kept.revision,
          },
        );
        refused(then, 409, "type_cases_required");

        // 6D: a rule owner, signed in, writes and publishes a rule of their own. Their role
        // cannot approve it, and a second person, the release owner, approves it in the Studio.
        const ownedId = `${pin.id}-by-rule-owner`;
        const ownedPath = `/api/logic/definitions/${ownedId}`;
        const ownedSaved = accepted(
          await call(ruleOwner, "PUT", ownedPath, {
            revision: 0,
            visibility: "shared",
            workflow_id: null,
            definition: {
              ...shipped.definition,
              id: ownedId,
              description: `${shipped.definition.description} Written by the rule owner.`,
            },
            case_reasons: {},
          }),
        );
        const ownedAt = { revision: ownedSaved.revision, digest: ownedSaved.digest };
        assert.equal(
          accepted(await call(ruleOwner, "POST", `${ownedPath}/test`, ownedAt)).passed,
          true,
        );
        const owned = accepted(
          await call(ruleOwner, "POST", `${ownedPath}/publish`, ownedAt),
        );
        const ownedEntry = (rows) =>
          rows.find((row) => row.logic_id === ownedId && row.version === owned.version);
        assert.deepEqual(
          (({ status, is_author }) => [status, is_author])(
            ownedEntry(accepted(await approvals(ruleOwner))),
          ),
          ["unapproved", true],
        );
        const ownedOwn = await call(
          ruleOwner,
          "POST",
          `${ownedPath}/versions/${owned.version}/approval`,
          { digest: owned.digest },
        );
        refused(ownedOwn, 403, "permission_denied");
        await open(owner, workflowHash);
        const ownedApproval = await openRule(
          owner,
          () => press(owner, "Browse rules"),
          ownedId,
          owned.version,
        );
        await text(ownedApproval, "Waiting for approval").waitFor();
        await press(ownedApproval, "Approve this version");
        await press(ownedApproval, "Confirm approval");
        await ownedApproval.getByText(/^Approved by a second person · /).waitFor();
        await owner.keyboard.press("Escape");
        const ownedAfter = ownedEntry(accepted(await approvals(ruleOwner)));
        assert.deepEqual(
          [ownedAfter.status, ownedAfter.approved_by, ownedAfter.digest],
          ["approved", "release-owner", owned.digest],
        );
        save("rule-approval", {
          rule: pin.id,
          shipped_version: {
            version: pin.version,
            status: before.status,
            approved_by: before.approved_by,
          },
          new_version: {
            version: next.version,
            digest: next.digest,
            written_by: "developer",
          },
          author_approval: {
            status: own.status,
            code: own.body?.code,
            message: own.body?.message,
            shows: "the author's role lacks the right to approve rules",
          },
          submission_with_new_version: {
            workflow_id: spec.id,
            status: unapproved.status,
            code: unapproved.body?.code,
            message: unapproved.body?.message,
          },
          approved_by_a_second_person: {
            approved_by: after.approved_by,
            at: after.approved_at,
          },
          rule_owner_version: {
            rule: ownedId,
            version: owned.version,
            digest: owned.digest,
            written_by: "rule-owner",
            own_approval: { status: ownedOwn.status, code: ownedOwn.body?.code },
            approved_by: ownedAfter.approved_by,
            at: ownedAfter.approved_at,
          },
          same_submission_after_approval: {
            status: then.status,
            code: then.body?.code,
          },
        });
      });
    else
      notApplicable(
        "rule",
        "This type has no rule block, so there is no rule version to approve.",
      );

    // T2, concluded ----------------------------------------------------------------------------

    /** The version's standing: every fact the release owner is shown about who did what. */
    const governanceParts = (standing, within = null) => [
      {
        what: "the version, its status, who authored and submitted it, and who activated it",
        within,
        cell: "dt, dd",
        expected: [
          [
            "Version",
            String(release.version),
            "Status",
            standing.status === "active" ? "Active" : submitted,
            "Authored by",
            standing.authors.join(", "),
            "Submitted by",
            `${standing.publisher} at ${standing.published_at}`,
            "Activated by",
            standing.status === "active"
              ? `${standing.changed_by} at ${standing.changed_at}`
              : "Not yet",
          ],
        ],
      },
    ];
    await step("activate", async (note) => {
      await open(owner, workflowHash);
      const version = releasePanel(owner);
      await text(version, submitted).waitFor();
      note(
        "The stored evidence is read through the API in the release owner's session, to compare the release owner's screen with it.",
      );
      const stored = accepted(
        await call(owner, "GET", `/api/releases/${release.id}/evidence`),
      );
      const standing = accepted(
        await call(owner, "GET", `/api/releases/${release.id}/governance`),
      );
      assert.deepEqual(
        [
          stored.release_id,
          stored.release_digest,
          stored.workflow_id,
          stored.version,
        ],
        [release.id, release.digest, workflowId, release.version],
      );
      // The stored confirmation is the one the analyst made, of these results and this summary.
      assert.deepEqual(
        [
          stored.confirmation.confirmed_by,
          stored.confirmation.results_digest,
          stored.confirmation.summary_digest,
          stored.confirmation.confirmed_at,
          stored.run.results_digest,
          stored.summary.digest,
        ],
        [
          "analyst",
          confirmed.results_digest,
          confirmed.summary_digest,
          confirmed.confirmed_at,
          confirmed.results_digest,
          confirmed.summary_digest,
        ],
      );
      assert.equal(stored.run.results.length, type.cases.length);
      assert.ok(stored.run.results.every((result) => result.passed));
      assert.deepEqual(
        [standing.status, standing.publisher, standing.changed_by ?? null],
        ["published", "analyst", null],
      );
      const shown = version.locator(".pricing-release-evidence");
      await sameRegion(
        "the version's standing shown to the release owner",
        shown.locator("dl.pricing-governance"),
        governanceParts(standing),
        { whole: true },
      );
      await sameCaseEvidence("release owner", version, stored.run, []);
      await sameSummary("release owner", version, stored.summary, []);
      // Everything the release owner can read about this release, with nothing left over.
      await sameRegion(
        "the release evidence shown to the release owner",
        shown,
        [
          ...governanceParts(standing, "dl.pricing-governance"),
          {
            what: "when the evidence was recorded and who confirmed the summary",
            cell: ":scope > p.pricing-meta",
            expected: [
              [
                `Evidence recorded at ${stored.recorded_at} for draft revision ${stored.revision}. Summary confirmed by ${stored.confirmation.confirmed_by} at ${stored.confirmation.confirmed_at}.`,
              ],
            ],
          },
          {
            what: "the access it needs",
            row: ":scope > section:first-of-type",
            cell: "h4, li",
            expected: [["Access it needs", ...stored.access.map(squeezed)]],
          },
          {
            what: "the heading of the case results, which is fixed wording",
            cell: ":scope > section:nth-of-type(2) > h4",
            expected: [["Case results"]],
          },
          ...caseEvidenceParts(stored.run, '[aria-label="Case results"]'),
          ...summaryParts(
            stored.summary,
            '[aria-label="Plain-language summary"]',
          ),
        ],
        { whole: true },
      );
      await shot(owner, "evidence");
      await press(version, "Activate");
      await text(version, "Active").waitFor();
      await version.getByText(/release-owner at /).waitFor();
      await shot(owner, "active");
      const now = accepted(
        await call(owner, "GET", `/api/releases/${release.id}/governance`),
      );
      assert.deepEqual(
        [now.status, now.release_digest, now.publisher, now.changed_by],
        ["active", release.digest, "analyst", "release-owner"],
      );
      await sameRegion(
        "the version's standing shown to the release owner after activation",
        shown.locator("dl.pricing-governance"),
        governanceParts(now),
        { whole: true },
      );
      frozen = accepted(
        await call(owner, "GET", `/api/releases/${release.id}/contract`),
      ).release.material.spec;
      save("activated-version", {
        release_id: release.id,
        version: release.version,
        release_digest: now.release_digest,
        submitted_by: now.publisher,
        activated_by: now.changed_by,
        evidence_shown: {
          recorded_at: stored.recorded_at,
          revision: stored.revision,
          confirmed_by: stored.confirmation.confirmed_by,
          results_digest: stored.run.results_digest,
          summary_digest: stored.summary.digest,
          cases: stored.run.results.length,
        },
      });
    });

    // Requests ---------------------------------------------------------------------------------

    /** Fills the type's request form with one example case's values. */
    const fillRequest = async (page, item) => {
      const panel = requestPanel(page);
      await panel
        .getByRole("button", {
          name: `Submit ${noun} request`,
          disabled: false,
        })
        .waitFor();
      for (const field of type.form) {
        const value = item.form[field.name];
        if (field.kind === "choice") {
          const wanted = field.choices.find((choice) => choice.value === value);
          await choose(page, panel, field.label, wanted.label);
        } else
          await write(
            panel.getByLabel(field.label, { exact: true }),
            field.label,
            value,
          );
      }
    };
    /**
     * Submits one example case through the request form. The page must have sent that case's
     * form, once, to the activated version, and the Studio must hold that case's request.
     */
    const submitRequest = async (page, name, item) => {
      await fillRequest(page, item);
      const from = sent.length;
      await press(requestPanel(page), `Submit ${noun} request`);
      const status = requestStatus(page);
      await heading(status, "Awaiting review").waitFor({ timeout: 30_000 });
      const posted = sentBy(name, from).filter(
        (entry) => entry.method === "POST",
      );
      assert.deepEqual(
        posted.map((entry) => [entry.path, entry.body.form]),
        [[`/api/releases/${release.id}/requests`, item.form]],
      );
      const runId = /Run (run_[a-f0-9]+)/.exec(await status.innerText())?.[1];
      assert.ok(runId);
      const run = accepted(await call(page, "GET", `/api/runs/${runId}`));
      assert.deepEqual(run.inputs, item.inputs);
      assert.deepEqual(
        [run.release_id, run.release_digest, run.version, run.status],
        [release.id, release.digest, release.version, "awaiting_review"],
      );
      const sentRun = { runId, reviewId: run.approval.review_id };
      await sameRequestStatus(page, sentRun);
      return sentRun;
    };
    const openPacket = async (reviewId) => {
      await open(reviewer, `#/reviews/${reviewId}`);
      await packet(reviewer).waitFor();
      return packet(reviewer);
    };

    const runs = {};
    /** One request from the form to its outcome, decided as `kind` says. */
    const request = (kind, item, reason) => async (note) => {
      await open(requester, workflowHash);
      const sentRun = await submitRequest(requester, "requester", item);
      runs[kind] = sentRun;
      await shot(requester, "request-awaiting-review");

      const article = await openPacket(sentRun.reviewId);
      const review = await samePacket(article, sentRun);
      assert.deepEqual(
        [
          review.packet.run_id,
          review.packet.release_id,
          review.packet.submitter,
        ],
        [sentRun.runId, release.id, "requester"],
      );
      for (const [name, value] of Object.entries(item.expected))
        assert.equal(
          review.packet.fields[name],
          value,
          `the packet's ${name} is the case's`,
        );
      const draft = draftRole ? await draftOf(review, sentRun) : null;
      await sameReviewerDeadline(sentRun.reviewId);
      await shot(reviewer, "review-packet");
      await write(
        article.getByLabel("Decision reason"),
        "Decision reason",
        reason,
      );
      await press(article, decided[kind].press);
      await heading(article, decided[kind].recorded).waitFor();
      await shot(reviewer, "decision-recorded");

      const status = requestStatus(requester);
      await press(status, "Refresh status");
      await heading(status, outcomeWords[kind]).waitFor({ timeout: 30_000 });
      const told = await sameRequestStatus(requester, sentRun);
      assert.equal(told.review.decision.reason, reason);
      await shot(requester, "request-outcome");

      await press(status, "Open run history");
      await requester
        .locator(".history-row")
        .filter({ hasText: sentRun.runId })
        .waitFor();
      await shot(requester, "run-details");
      const { run, recommended } = await sameRunPage(
        requester,
        sentRun,
        frozen,
      );
      assert.deepEqual(
        [run.status, run.release_id, run.inputs],
        [decided[kind].run, release.id, item.inputs],
      );
      if (kind === "approved")
        for (const [name, value] of Object.entries(item.expected))
          assert.equal(
            run.result.fields[name],
            value,
            `the saved ${name} is the case's`,
          );
      // Where the type gives an answer key that is independent of its rule, the signed
      // receipt, the packet the reviewer read and the saved result must each hold it.
      if (item.outputs) {
        assert.ok(recommended, "the answer key is for the type's rule");
        assert.deepEqual(
          Object.keys(item.outputs).sort(),
          Object.keys(recommended).sort(),
          "the answer key covers every output of the rule",
        );
        for (const [name, value] of Object.entries(item.outputs)) {
          assert.ok(
            sameValue(recommended[name], value),
            `the receipt's ${name} is the answer key's`,
          );
          assert.ok(
            sameValue(review.packet.fields[name], value),
            `the packet's ${name} is the answer key's`,
          );
          if (kind === "approved")
            assert.ok(
              sameValue(run.result.fields[name], value),
              `the saved ${name} is the answer key's`,
            );
        }
      }
      if (ruleRole) await shot(requester, "run-rule-receipt", false);
      save("run", {
        run_id: run.id,
        release_id: run.release_id,
        version: run.version,
        form_the_page_sent: item.form,
        request_the_studio_holds: run.inputs,
        expected: item.expected,
        recommended_by_the_rule: recommended,
        status: run.status,
        saved_result: run.result?.fields ?? null,
        ai_draft_shown_to_the_reviewer: draft,
      });
    };
    await step(
      "approved",
      request(
        "approved",
        plan.approval,
        "Checked the synthetic record against the recommended route.",
      ),
    );
    await step(
      "returned",
      request(
        "returned",
        plan.returned,
        "The synthetic record is incomplete, so the request is returned.",
      ),
    );

    // T6 and T5 ----------------------------------------------------------------------------------

    let waiting;
    const second = await signIn("requester", "requester-second");
    await step("deadline", async () => {
      await open(requester, workflowHash);
      waiting = await submitRequest(requester, "requester", plan.waiting);
      await open(reviewer, "#/reviews");
      await reviewer
        .getByRole("navigation", { name: "Review packets" })
        .getByRole("button")
        .filter({ hasText: waiting.reviewId })
        .click();
      await packet(reviewer).waitFor();
      const told = await sameRequestStatus(requester, waiting);
      const seen = await sameReviewerDeadline(waiting.reviewId);
      assert.equal(told.status.decide_by, seen.status.decide_by);
      await shot(requester, "requester-deadline");
      await shot(reviewer, "reviewer-deadline");
      save("deadline", {
        review_id: waiting.reviewId,
        run_id: waiting.runId,
        decide_by: seen.status.decide_by,
        checked_at: seen.status.checked_at,
        requester_sees: `A reviewer must decide by ${told.words}.`,
        reviewer_sees_in_the_list_and_in_the_packet: `Decide by ${seen.words}`,
      });
    });

    if (draftRole)
      await step("draft_labelled", async () => {
        // A waiting packet: the draft is there to be read before any decision is made.
        const article = await openPacket(waiting.reviewId);
        const review = await samePacket(article, waiting);
        const draft = await draftOf(review, waiting);
        await shot(reviewer, "draft-in-packet");
        // The approved run: its details show the draft as a draft, and its result leaves it
        // out. Read on the second requester's page: the first still holds its waiting request.
        await open(second, `#/runs/${runs.approved.runId}`);
        await second
          .locator(".history-row")
          .filter({ hasText: runs.approved.runId })
          .waitFor();
        const { run, review: decidedReview } = await sameRunPage(
          second,
          runs.approved,
          frozen,
        );
        await shot(second, "draft-left-out");
        save("draft", {
          waiting_review: waiting.reviewId,
          draft_in_the_waiting_packet: draft,
          approved_run: run.id,
          draft_shown_for_the_approved_run:
            decidedReview.packet.fields.ai_summary,
          saved_result_fields: Object.keys(run.result.fields),
        });
      });
    else
      notApplicable(
        "draft_labelled",
        "This type has no AI draft block, so no packet shows a draft.",
      );

    await step("suspend", async (note) => {
      // A second requester has the form open and filled before the version is suspended.
      await open(second, workflowHash);
      await fillRequest(second, plan.approval);
      await openPacket(waiting.reviewId);
      await write(
        packet(reviewer).getByLabel("Decision reason"),
        "Decision reason",
        "Checked the synthetic record.",
      );

      await open(owner, workflowHash);
      const version = releasePanel(owner);
      await text(version, "Active").waitFor();
      await press(version, "Suspend version");
      await text(
        version,
        "New requests will be refused and waiting requests cannot be decided until the version is restored and activated again.",
      ).waitFor();
      await press(version, "Suspend now");
      await text(version, "Suspended").waitFor();
      await text(version, "Version suspended.").waitFor();
      await shot(owner, "suspended");

      // The new request: the form looks up the active version when Submit is pressed, finds
      // none, says so and sends nothing.
      const runsBefore = accepted(
        await call(second, "GET", "/api/runs"),
      ).length;
      const fromRequest = sent.length;
      await press(requestPanel(second), `Submit ${noun} request`);
      await requestPanel(second)
        .getByRole("alert")
        .getByText("No version is active, so nothing was submitted.")
        .waitFor();
      await second
        .waitForLoadState("networkidle", { timeout: 4000 })
        .catch(() => {});
      const afterSubmit = sentBy("requester-second", fromRequest).map(
        (entry) => `${entry.method} ${entry.path}`,
      );
      // The active-version lookup is scoped to this workflow, even if it
      // would be outside the first page of the release list.
      assert.deepEqual(
        afterSubmit,
        [`GET /api/workflows/${workflowId}/current-release`],
        "after Submit the page made the active-version lookup and nothing else",
      );
      assert.equal(await requestStatus(second).count(), 0);
      await shot(second, "new-request-refused");
      note(
        "The form made one read and sent nothing, so the same request is sent through the API to show the Studio's own refusal.",
      );
      refused(
        await call(second, "POST", `/api/releases/${release.id}/requests`, {
          form: plan.approval.form,
          idempotency_key: `rehearsal-suspended-${Date.now()}`,
        }),
        409,
        "release_inactive",
      );
      assert.equal(
        accepted(await call(second, "GET", "/api/runs")).length,
        runsBefore,
      );

      // The reviewer, with a reason typed, presses Approve: the status is read first.
      const article = packet(reviewer);
      const fromDecision = sent.length;
      await press(article, "Approve packet");
      await article
        .getByText(suspended("This request cannot be decided"), { exact: true })
        .first()
        .waitFor();
      assert.equal(await button(article, "Approve packet").isDisabled(), true);
      assert.equal(await button(article, "Return packet").isDisabled(), true);
      assert.equal(await heading(article, "Approval recorded").count(), 0);
      assert.deepEqual(
        sentBy("reviewer", fromDecision).filter(
          (entry) => entry.method !== "GET",
        ),
        [],
        "the page sent no decision once it knew the version was suspended",
      );
      await shot(reviewer, "reviewer-refused");
      note(
        "The reviewer's screen sent no decision and now disables both, so the same decision is sent through the API to show the Studio's own refusal.",
      );
      const held = accepted(
        await call(reviewer, "GET", `/api/reviews/${waiting.reviewId}`),
      );
      refused(
        await call(
          reviewer,
          "POST",
          `/api/reviews/${waiting.reviewId}/decisions`,
          {
            packet_digest: held.packet_digest,
            decision: "approve",
            reason: "Checked the synthetic record.",
            idempotency_key: `rehearsal-suspended-decision-${Date.now()}`,
          },
        ),
        409,
        "release_inactive",
      );
      assert.equal(
        accepted(
          await call(reviewer, "GET", `/api/reviews/${waiting.reviewId}`),
        ).status,
        "pending",
      );

      // The requester whose request waits is told it is on hold, with its deadline still shown.
      await press(requestStatus(requester), "Refresh status");
      await requestStatus(requester)
        .getByText(suspended("Your request is on hold"), { exact: true })
        .waitFor();
      const onHold = await sameRequestStatus(requester, waiting);
      assert.deepEqual(
        [onHold.status.status, onHold.status.can_decide, onHold.status.blocker],
        ["pending", false, "release_inactive"],
      );
      await shot(requester, "request-on-hold");

      // Past runs stay readable, with what each run itself kept.
      note(
        "Reading a past run of a suspended version, the screen asks once for the version's frozen definition and is refused with release_inactive. It then shows what the run itself kept. One such refusal on each of the two visits is the only refusal a screen is expected to meet in this step.",
      );
      for (const kind of ["approved", "returned"]) {
        const once = expectRefusal({
          page: "requester-second",
          method: "GET",
          path: `/api/releases/${release.id}/contract`,
          status: 409,
          code: "release_inactive",
          times: 1,
          visit: `the ${kind} run`,
        });
        await open(second, `#/runs/${runs[kind].runId}`);
        await second
          .locator(".history-row")
          .filter({ hasText: runs[kind].runId })
          .waitFor();
        const details = region(second, "Certified workflow step history");
        await text(
          details,
          "This version is no longer active, so block names from its definition are not shown.",
        ).waitFor();
        await shot(second, `past-run-${kind}`);
        await sameRunPage(second, runs[kind], null);
        await once();
        if (ruleRole)
          await shot(second, `past-run-${kind}-rule-receipt`, false);
      }
      save("suspension", {
        release_id: release.id,
        request_tried: plan.approval.form,
        requests_the_page_sent_after_submit: afterSubmit,
        review_status_while_suspended: onHold.status,
        past_runs_read: runs,
      });
    });

    await step("restore", async () => {
      const version = releasePanel(owner);
      await press(version, "Restore version");
      await text(version, "Version restored.").waitFor();
      await text(version, submitted).waitFor();
      await text(
        version,
        "This version was restored. It must be activated again before requests can run.",
      ).waitFor();
      await shot(owner, "restored");
      await press(version, "Activate");
      await text(version, "Active").waitFor();
      await shot(owner, "active-again");

      const article = await openPacket(waiting.reviewId);
      await sameReviewerDeadline(waiting.reviewId);
      await write(
        article.getByLabel("Decision reason"),
        "Decision reason",
        "Checked after the version was restored.",
      );
      await press(article, "Approve packet");
      await heading(article, "Approval recorded").waitFor();
      await shot(reviewer, "decided-after-restore");
      await press(requestStatus(requester), "Refresh status");
      await heading(requestStatus(requester), "Approved").waitFor({
        timeout: 30_000,
      });
      await sameRequestStatus(requester, waiting);
      await shot(requester, "approved-after-restore");
      const standing = accepted(
        await call(owner, "GET", `/api/releases/${release.id}/governance`),
      );
      assert.deepEqual(
        [standing.status, standing.release_digest],
        ["active", release.digest],
      );
      const run = accepted(
        await call(requester, "GET", `/api/runs/${waiting.runId}`),
      );
      assert.deepEqual(
        [run.status, run.result.review],
        ["completed", "approved"],
      );
    });

    // T7 ---------------------------------------------------------------------------------------

    await step("download", async () => {
      await open(developer, workflowHash);
      await heading(developer, workflowName).first().waitFor();
      await press(views(developer), "API & SDK", { icon: true });
      const integration = region(developer, "Integrate this workflow");
      await choose(
        developer,
        integration,
        "Integration release",
        `Version ${release.version}`,
      );
      await choose(developer, integration, "Project language", "Python");
      await shot(developer, "integration");
      const download = button(integration, "Download project");
      await named(download, "Download project");
      const [got] = await Promise.all([
        developer.waitForEvent("download"),
        download.click(),
      ]);
      try {
        assert.equal(
          got.suggestedFilename(),
          `${workflowId}-v${release.version}-python.zip`,
        );
        assert.equal(await got.failure(), null);
        const file = `${prefix()}-project.zip`;
        copyFileSync(
          await got.path(),
          join(evidence, file),
          constants.COPYFILE_EXCL,
        );
        archive = file;
        current.files.push(file);
      } finally {
        await got.delete();
      }
    });
    stage = "";
  } catch (error) {
    failed = true;
    difference = error instanceof Fault ? error.difference : null;
    // The message is kept without any access code; a timeout can mention the typed code.
    failure = redact(error?.message ?? error)
      .split("\n")
      .slice(0, 6)
      .join(" ")
      .slice(0, 900);
    const frame = String(error?.stack).match(
      /type-rehearsal-journey\.mjs:(\d+):(\d+)/,
    );
    if (frame)
      diagnostics.push({ kind: "driver-location", line: Number(frame[1]) });
    // What each role's screen showed when the step failed.
    for (const [role, page] of pages)
      await page
        .screenshot({
          path: join(evidence, `failed-${role}.png`),
          fullPage: true,
        })
        .catch(() => {});
  } finally {
    if (browser)
      await browser.close().catch(() => {
        failed = true;
      });
  }
  return {
    steps: steps.map(({ number, key, name, status, files }) => ({
      number,
      key,
      name,
      status,
      files,
    })),
    failedAt: failed ? stage : null,
    failure,
    // What the failing helper saw and what it held, when one of the three helpers failed.
    difference: difference && JSON.parse(redact(JSON.stringify(difference))),
    diagnostics,
    workflowId,
    archive,
  };
}

/** What both entry points read from the command line and from standard input. */
export function readInputs(argv) {
  const option = (name) => {
    const at = argv.indexOf(name);
    return at > 1 && argv[at + 1] ? argv[at + 1] : "";
  };
  const supplied = argv.find((item) =>
    /^http:\/\/127\.0\.0\.1:[0-9]{1,5}\/?$/.test(item),
  );
  assert.ok(supplied, "give the Studio's loopback address");
  const origin = new URL(supplied).origin;
  assert.ok(Number(new URL(origin).port) >= 1024);
  const scratch = fileURLToPath(new URL("../../.demo-tmp", import.meta.url));
  const evidence = resolve(option("--evidence"));
  assert.ok(evidence.startsWith(scratch + sep));
  assert.ok(lstatSync(evidence).isDirectory());
  const plan = JSON.parse(readFileSync(resolve(option("--plan")), "utf8"));
  assert.ok(!process.stdin.isTTY);
  const codes = JSON.parse(readFileSync(0, "utf8"));
  return { origin, evidence, plan, codes, option };
}

/** Prints the summary the controller reads, and ends with the exit code it expects. */
export function report(summary) {
  if (summary.failedAt !== null) process.exitCode = 1;
  console.log(JSON.stringify(summary));
}
