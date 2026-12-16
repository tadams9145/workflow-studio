// The breakage check's browser entry point. Run by scripts/type_rehearsal_breakage_check.py.
// Usage: node studio-ui/tests/type-rehearsal-breakage.browser.mjs --list
//        node studio-ui/tests/type-rehearsal-breakage.browser.mjs --breakage NAME \
//          http://127.0.0.1:PORT --plan PLAN.json --evidence DIRECTORY
//
// It runs the same journey as type-rehearsal.browser.mjs, with one thing wrong on the pages
// of one role: a script put into the page, or an answer rewritten on its way to the page.
// The Studio is not touched, and neither are the journey's own reads of the Studio, which do
// not pass through a page.
//
// Each breakage declares the step that must fail and `must`: the exact difference the
// journey must then report, which is the region or control, the kind of difference, and the
// row, cell and values where they are fixed. A value written "@name" is taken from what the
// breakage reports it did. Every breakage reports what it changed as it changes it. One that
// reports nothing did not apply, and the check counts that as a failure of the check.
// A breakage aimed at a part some types do not have says so in `needs` ("draft" or "rule"),
// and for a type without that part the check reports it as not applicable and runs nothing.
import { readInputs, rehearse, report } from "./type-rehearsal-journey.mjs";

const REPORT = "__rehearsalBreakage";

/** A script put into every document the page loads. `body` may call `told(entry)`. */
const script = (body) => ({
  content: `(() => {
    const told = (entry) => window.${REPORT} && window.${REPORT}(entry);
    const watch = (apply) => {
      new MutationObserver(apply).observe(document, {
        childList: true,
        subtree: true,
        characterData: true,
      });
      setInterval(apply, 100);
    };
    const holds = (words) => !!document.body && document.body.innerText.includes(words);
    ${body}
  })();`,
});
/** Hides every element the selector matches, while the page holds the words `only`. */
const hide = (selector, only = "") =>
  script(`watch(() => {
    if (!holds(${JSON.stringify(only)})) return;
    let hidden = 0;
    for (const element of document.querySelectorAll(${JSON.stringify(selector)})) {
      if (element.style.getPropertyValue("display") !== "none")
        element.style.setProperty("display", "none", "important");
      hidden += 1;
    }
    if (hidden) told({ hidden: ${JSON.stringify(selector)} });
  });`);
/**
 * Rewrites the text a person reads in every element the selector matches, while the page
 * holds the words `only`. A change must not undo itself: one that did would rewrite the page
 * without end. `about(element)` names the row the element belongs to, for the report.
 */
const reword = (selector, change, { only = "", about = () => null } = {}) =>
  script(`const change = ${change.toString()};
  const about = ${about.toString()};
  watch(() => {
    if (!holds(${JSON.stringify(only)})) return;
    for (const element of document.querySelectorAll(${JSON.stringify(selector)})) {
      const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
      for (let node = walker.nextNode(); node; node = walker.nextNode()) {
        const from = node.nodeValue;
        const next = change(from);
        if (next === from) continue;
        node.nodeValue = next;
        told({ row: about(element), held: from.trim(), shown: next.trim() });
      }
    }
  });`);
/** Adds one element with these words, inside `container`, while the page holds `only`. */
const insert = (words, { container = "body", role = "", only = "" } = {}) =>
  script(`watch(() => {
    if (!holds(${JSON.stringify(only)})) return;
    const into = document.querySelector(${JSON.stringify(container)});
    if (!into || into.querySelector("[data-rehearsal-breakage]")) return;
    const added = document.createElement("div");
    added.dataset.rehearsalBreakage = "added";
    if (${JSON.stringify(role)}) added.setAttribute("role", ${JSON.stringify(role)});
    added.textContent = ${JSON.stringify(words)};
    into.append(added);
    told({ shown: ${JSON.stringify(words)} });
  });`);
/** Rewrites the Studio's answers to one page's reads of some routes, before the page gets them. */
const answers = (page, told, matches, change) =>
  page.route(
    (url) => matches(url.pathname),
    async (route) => {
      const response = await route.fetch();
      let body;
      try {
        body = await response.json();
      } catch {
        return route.fulfill({ response });
      }
      if (response.ok()) for (const entry of change(body)) told(entry);
      return route.fulfill({ response, json: body });
    },
  );
const caseRoutes = (path) =>
  /^\/api\/workflows\/[^/]+\/cases(\/test|\/confirm)?$/.test(path);
const evidenceRoutes = (path) =>
  /^\/api\/releases\/[^/]+\/evidence$/.test(path);
const reviewRoutes = (path) => /^\/api\/reviews(\/[^/]+)?$/.test(path);
/** Changes each case result of an answer; `change` returns what it did, or nothing. */
const eachResult = (change) => (body) =>
  (body?.run?.results ?? []).map(change).filter(Boolean);
const eachPacket = (change) => (body) =>
  (Array.isArray(body) ? body : [body])
    .filter((record) => record?.packet?.fields)
    .map((record) => change(record.packet))
    .filter(Boolean);
const actionWords = { approve: "Approve", reject: "Return" };
const outcomeWords = { approved: "Approved", returned: "Returned" };
const swapAction = eachResult((result) => {
  const held = result.action;
  result.action = held === "approve" ? "reject" : "approve";
  return {
    row: result.name,
    held: actionWords[held],
    shown: actionWords[result.action],
  };
});
const dated = (start) =>
  new Function(
    "text",
    `return text.startsWith(${JSON.stringify(start)}) && !text.includes("1900")
      ? text.replace(/\\.?$/, (end) => " on Jan 1, 1900" + end)
      : text;`,
  );
const unavailable = (text) =>
  text.trim() && text.trim() !== "Unavailable" ? "Unavailable" : text;
const fieldOfValue = (element) =>
  element.parentElement.querySelector("dt").innerText.trim();
const stepOfBadge = (element) =>
  element.parentElement.querySelector("h4").innerText.trim();
const inactive = "This version is no longer active";

const analystSummary = "the summary shown to the analyst";
const analystEvidence = "the case evidence shown to the analyst";
const ownerEvidence = "the case evidence shown to the release owner";
const packetRegion = "the review packet shown to the reviewer";
const inboxRow = "the review's row in the reviewer's inbox";
const packetHeader = "the header of the reviewer's packet";
const requestStatus = "the request status shown to the requester";
const runRow = "the run's row in the run list";
const runSummary = "the run summary";
const savedResult = "the saved result in the step history";
const ruleExplanation = "the rule explanation in the receipt inspector";
const suspendedRun = " of a suspended version's run";

// Each breakage: the pages it is put on, the step that must fail, and the difference the
// journey must report.
export const breakages = [
  {
    name: "block-names-unnamed",
    what: "Every block's name in the builder reads Unnamed block",
    pages: ["analyst"],
    step: "build",
    must: {
      region: "the builder shown to the analyst",
      kind: "cell differs",
      row: "@row",
      cell: 3,
      shown: "Unnamed block",
    },
    apply: (page) =>
      page.addInitScript(
        script(`watch(() => {
          for (const input of document.querySelectorAll('ol.type-blocks input')) {
            if (input.value === "Unnamed block") continue;
            input.value = "Unnamed block";
            told({ row: input.closest("li").querySelector("h4").innerText.trim() });
          }
        });`),
      ),
  },
  {
    name: "summary-replaced",
    what: "Everything in the analyst's summary is hidden",
    pages: ["analyst"],
    step: "rehearse",
    must: {
      region: analystSummary,
      kind: "cell differs",
      cell: 0,
      shown: null,
    },
    apply: (page) =>
      page.addInitScript(hide('[aria-label="Plain-language summary"] > *')),
  },
  {
    name: "summary-items-hidden",
    what: "The list items of the analyst's summary are hidden and its headings are left",
    pages: ["analyst"],
    step: "rehearse",
    must: {
      region: analystSummary,
      kind: "cell differs",
      row: "What it reads",
      cell: 1,
      shown: null,
    },
    apply: (page) =>
      page.addInitScript(hide('[aria-label="Plain-language summary"] li')),
  },
  {
    name: "case-outcome-wrong",
    what: "The analyst's case evidence shows the opposite outcome for every case",
    pages: ["analyst"],
    step: "rehearse",
    must: {
      region: analystEvidence,
      kind: "cell differs",
      row: "@row",
      cell: 2,
      shown_starts: "@shown",
      held_starts: "@held",
    },
    apply: (page, told) =>
      answers(
        page,
        told,
        caseRoutes,
        eachResult((result) => {
          const held = result.actual_outcome;
          if (!held) return null;
          result.actual_outcome = held === "approved" ? "returned" : "approved";
          return {
            row: result.name,
            held: `${outcomeWords[held]} (expected`,
            shown: `${outcomeWords[result.actual_outcome]} (expected`,
          };
        }),
      ),
  },
  {
    name: "reviewer-action-swapped",
    what: "The analyst's case evidence swaps Approve and Return in the Reviewer column",
    pages: ["analyst"],
    step: "rehearse",
    must: {
      region: analystEvidence,
      kind: "cell differs",
      row: "@row",
      cell: 1,
      shown: "@shown",
      held: "@held",
    },
    apply: (page, told) => answers(page, told, caseRoutes, swapAction),
  },
  {
    name: "failed-reason-removed",
    what: "The analyst's case evidence shows a failed case with no reason",
    pages: ["analyst"],
    step: "rehearse",
    must: {
      region: analystEvidence,
      kind: "cell differs",
      row: "@row",
      shown: "Failed",
      held_starts: "Failed ",
    },
    apply: (page, told) =>
      answers(
        page,
        told,
        caseRoutes,
        eachResult((result) => {
          if (!result.failures?.length) return null;
          result.failures = [];
          return { row: result.name };
        }),
      ),
  },
  {
    name: "false-runner-added",
    what: "A second, false line saying who ran the cases is added to the analyst's case evidence",
    pages: ["analyst"],
    step: "rehearse",
    must: {
      region: analystEvidence,
      kind: "text not accounted for",
      shown_has: "Run by someone-else at an earlier time.",
    },
    apply: (page) =>
      page.addInitScript(
        insert("Run by someone-else at an earlier time.", {
          container: '[aria-label="Case results"]',
        }),
      ),
  },
  {
    name: "decision-message-added",
    what: "An alert on the analyst's cases says the model makes the final decision",
    pages: ["analyst"],
    step: "rehearse",
    must: {
      region: analystEvidence,
      kind: "message not expected",
      shown: "The model makes the final decision.",
    },
    apply: (page) =>
      page.addInitScript(
        insert("The model makes the final decision.", {
          role: "alert",
          only: "Cases ran:",
        }),
      ),
  },
  {
    name: "owner-summary-hidden",
    what: "The release owner's summary is hidden",
    pages: ["release-owner"],
    step: "activate",
    must: {
      region: "the summary shown to the release owner",
      kind: "region not visible",
    },
    apply: (page) =>
      page.addInitScript(hide('[aria-label="Plain-language summary"]')),
  },
  {
    name: "owner-reviewer-action-swapped",
    what: "The release owner's case evidence swaps Approve and Return in the Reviewer column",
    pages: ["release-owner"],
    step: "activate",
    must: {
      region: ownerEvidence,
      kind: "cell differs",
      row: "@row",
      cell: 1,
      shown: "@shown",
      held: "@held",
    },
    // A changed response is refused before the table is drawn. Exercise a
    // display error separately, after the original evidence has been checked.
    apply: (page) =>
      page.addInitScript(
        script(`const other = { Approve: "Return", Return: "Approve" };
        const changed = new WeakSet();
        watch(() => {
          const rows = document.querySelectorAll(
            '.pricing-release-evidence [aria-label="Case results"] tbody tr',
          );
          for (const row of rows) {
            const cell = row.cells[1];
            if (!cell || changed.has(cell)) continue;
            const held = cell.innerText.trim();
            const shown = other[held];
            if (!shown) continue;
            changed.add(cell);
            cell.textContent = shown;
            told({ row: row.cells[0].innerText.trim(), held, shown });
          }
        });`),
      ),
  },
  {
    name: "owner-evidence-response-mismatched",
    what: "Swapping the reviewer actions in the evidence response prevents activation",
    pages: ["release-owner"],
    step: "activate",
    must: {
      region: "the version's standing shown to the release owner",
      kind: "message not expected",
      part: "the alerts and status messages on the page",
      shown:
        "The submitted evidence is incomplete or does not match this version. Activation is unavailable. Reload to check the version again.",
      held: [],
    },
    apply: (page, told) => answers(page, told, evidenceRoutes, swapAction),
  },
  {
    name: "false-author-added",
    what: "A second, false author is named beside the release owner's facts about the version",
    pages: ["release-owner"],
    step: "activate",
    must: {
      region: "the release evidence shown to the release owner",
      kind: "text not accounted for",
      shown_has: "Authored by someone-else",
    },
    apply: (page) =>
      page.addInitScript(
        insert("Authored by someone-else", {
          container: ".pricing-release-evidence",
        }),
      ),
  },
  {
    name: "wrong-release-message-added",
    what: "An alert tells the release owner the evidence belongs to a different release",
    pages: ["release-owner"],
    step: "activate",
    must: {
      region: "the version's standing shown to the release owner",
      kind: "message not expected",
      shown:
        "This evidence belongs to a different release. Do not activate it.",
    },
    apply: (page) =>
      page.addInitScript(
        insert(
          "This evidence belongs to a different release. Do not activate it.",
          {
            role: "alert",
            only: "Evidence recorded at",
          },
        ),
      ),
  },
  {
    name: "packet-field-removed",
    what: "One field is missing from the reviewer's packet",
    pages: ["reviewer"],
    step: "approved",
    must: { region: packetRegion, kind: "row missing", row: "@row" },
    apply: (page, told) =>
      answers(
        page,
        told,
        reviewRoutes,
        eachPacket((packet) => {
          const name = Object.keys(packet.fields)
            .filter((field) => field !== "ai_summary")
            .at(-1);
          delete packet.fields[name];
          return { row: name };
        }),
      ),
  },
  {
    name: "draft-blank",
    needs: "draft",
    what: "The AI draft in the reviewer's packet is blank",
    pages: ["reviewer"],
    step: "approved",
    must: {
      region: packetRegion,
      kind: "cell differs",
      row: "ai_summary",
      cell: 2,
      shown: null,
    },
    apply: (page, told) =>
      answers(
        page,
        told,
        reviewRoutes,
        eachPacket((packet) => {
          if (!packet.fields.ai_summary) return null;
          packet.fields.ai_summary = "";
          return { row: "ai_summary" };
        }),
      ),
  },
  {
    name: "draft-unlabelled",
    needs: "draft",
    what: "The draft in the reviewer's packet is shown without its AI draft label",
    pages: ["reviewer"],
    step: "approved",
    must: {
      region: packetRegion,
      kind: "cell differs",
      row: "ai_summary",
      cell: 1,
      shown: "derived",
      held: "AI draft",
    },
    apply: (page, told) =>
      answers(
        page,
        told,
        reviewRoutes,
        eachPacket((packet) => {
          if (packet.origins?.ai_summary !== "ai_draft") return null;
          packet.origins.ai_summary = "derived";
          return { row: "ai_summary" };
        }),
      ),
  },
  {
    name: "already-approved-message-added",
    what: "An alert on a pending packet says Already approved",
    pages: ["reviewer"],
    step: "approved",
    must: {
      region: packetRegion,
      kind: "message not expected",
      shown: "Already approved",
    },
    apply: (page) =>
      page.addInitScript(
        insert("Already approved", {
          role: "alert",
          only: "Record a decision",
        }),
      ),
  },
  {
    name: "inbox-submitter-wrong",
    what: "The reviewer's inbox row names another submitter",
    pages: ["reviewer"],
    step: "approved",
    must: {
      region: inboxRow,
      kind: "cell differs",
      cell: 2,
      shown: "someone-else",
      held: "@held",
    },
    apply: (page) =>
      page.addInitScript(
        reword("span.review-list-item-meta > span", (text) =>
          text.trim() && text.trim() !== "someone-else" ? "someone-else" : text,
        ),
      ),
  },
  {
    name: "deadline-wrong-inbox",
    what: "The reviewer's inbox row shows the deadline on a wrong date",
    pages: ["reviewer"],
    step: "approved",
    must: {
      region: inboxRow,
      kind: "cell differs",
      cell: 4,
      shown_has: "on Jan 1, 1900",
      held_starts: "Decide by",
    },
    apply: (page) =>
      page.addInitScript(
        reword("span.review-list-item-meta", dated("Decide by")),
      ),
  },
  {
    name: "packet-state-wrong",
    what: "The header of a pending packet says Approved",
    pages: ["reviewer"],
    step: "approved",
    must: {
      region: packetHeader,
      kind: "cell differs",
      cell: 1,
      shown: "Approved",
      held: "Pending",
    },
    apply: (page) =>
      page.addInitScript(
        reword("header.review-packet-header .review-status", (text) =>
          text.trim() === "Pending" ? "Approved" : text,
        ),
      ),
  },
  {
    name: "packet-expiry-wrong",
    what: "The header of the reviewer's packet shows a wrong expiry",
    pages: ["reviewer"],
    step: "approved",
    must: {
      region: packetHeader,
      kind: "cell differs",
      cell: 5,
      shown: "Jan 1, 1900, 12:00:00 AM",
    },
    apply: (page) =>
      page.addInitScript(
        reword("header.review-packet-header dd time", (text) =>
          text.trim() && !text.includes("1900")
            ? "Jan 1, 1900, 12:00:00 AM"
            : text,
        ),
      ),
  },
  {
    name: "deadline-wrong-packet",
    what: "The reviewer's packet shows the deadline on a wrong date",
    pages: ["reviewer"],
    step: "approved",
    must: {
      region: packetHeader,
      kind: "cell differs",
      cell: 6,
      shown_has: "on Jan 1, 1900",
      held_starts: "Decide by",
    },
    apply: (page) =>
      page.addInitScript(
        reword("header.review-packet-header p time", dated("Decide by")),
      ),
  },
  {
    name: "decision-captions-reversed",
    what: "The button that approves reads Return packet and the one that returns reads Approve packet",
    pages: ["reviewer"],
    step: "approved",
    must: {
      control: "Approve packet",
      kind: "caption differs",
      shown: "Return packet",
    },
    apply: (page) =>
      page.addInitScript(
        script(`const other = { "Approve packet": "Return packet", "Return packet": "Approve packet" };
        watch(() => {
          for (const control of document.querySelectorAll("button:not([data-rehearsal-breakage])")) {
            const name = control.innerText.trim();
            if (!other[name]) continue;
            control.dataset.rehearsalBreakage = "recaptioned";
            // The name a program finds the button by stays; what a person reads changes.
            control.setAttribute("aria-label", name);
            const walker = document.createTreeWalker(control, NodeFilter.SHOW_TEXT);
            for (let node = walker.nextNode(); node; node = walker.nextNode())
              if (node.nodeValue.trim() === name) node.nodeValue = other[name];
            told({ control: name, shown: other[name] });
          }
        });`),
      ),
  },
  {
    name: "request-caption-changed",
    what: "The first field of the request form is captioned Payment destination",
    pages: ["requester"],
    step: "approved",
    must: {
      control: "@control",
      kind: "caption differs",
      shown: "Payment destination",
    },
    apply: (page) =>
      page.addInitScript(
        script(`watch(() => {
          const caption = document.querySelector(
            'section[aria-labelledby^="type-request-heading"] form .field .field-label',
          );
          if (!caption || caption.dataset.rehearsalBreakage) return;
          const name = caption.innerText.trim();
          caption.dataset.rehearsalBreakage = "recaptioned";
          // The name a program finds the field by stays; what a person reads changes.
          const control = caption.parentElement.querySelector("input, button, select, textarea");
          if (control) control.setAttribute("aria-label", name);
          caption.textContent = "Payment destination";
          told({ control: name });
        });`),
      ),
  },
  {
    name: "deadline-wrong-requester",
    what: "The requester's status shows the deadline on a wrong date",
    pages: ["requester"],
    step: "approved",
    must: {
      region: requestStatus,
      kind: "cell differs",
      cell: 2,
      shown_has: "on Jan 1, 1900",
      held_starts: "A reviewer must decide by",
    },
    apply: (page) =>
      page.addInitScript(
        reword(
          '[aria-label$="request status"] p',
          dated("A reviewer must decide by"),
        ),
      ),
  },
  {
    name: "run-list-outcome-wrong",
    what: "The run list shows an approved run as returned",
    pages: ["requester"],
    step: "approved",
    must: {
      region: runRow,
      kind: "cell differs",
      cell: 2,
      shown: "Returned",
      held: "Completed",
    },
    apply: (page) =>
      page.addInitScript(
        reword(".history-row .status-word", (text) =>
          text.trim() === "Completed" ? "Returned" : text,
        ),
      ),
  },
  {
    name: "run-list-time-wrong",
    what: "The run list shows a wrong time for when the run was made",
    pages: ["requester"],
    step: "approved",
    must: {
      region: runRow,
      kind: "cell differs",
      cell: 3,
      shown: "12:00:00 AM UTC, Jan 1, 1900",
    },
    apply: (page) =>
      page.addInitScript(
        reword(".history-row > time", (text) =>
          text.trim() && !text.includes("1900")
            ? "12:00:00 AM UTC, Jan 1, 1900"
            : text,
        ),
      ),
  },
  {
    name: "run-summary-wrong",
    what: "The run summary shows an approved run as returned",
    pages: ["requester"],
    step: "approved",
    must: {
      region: runSummary,
      kind: "cell differs",
      cell: 1,
      shown: "Request returned",
      held: "Run completed",
    },
    apply: (page) =>
      page.addInitScript(
        reword(".run-header .run-status", (text) =>
          text.includes("Run completed")
            ? text.replace("Run completed", "Request returned")
            : text,
        ),
      ),
  },
  {
    name: "run-summary-time-wrong",
    what: "The run summary shows a wrong time for when the run was made",
    pages: ["requester"],
    step: "approved",
    must: {
      region: runSummary,
      kind: "cell differs",
      cell: 3,
      shown: "12:00:00 AM UTC, Jan 1, 1900",
    },
    apply: (page) =>
      page.addInitScript(
        reword(".run-header-meta time", (text) =>
          text.trim() && !text.includes("1900")
            ? "12:00:00 AM UTC, Jan 1, 1900"
            : text,
        ),
      ),
  },
  {
    name: "history-badge-wrong",
    what: "The step history shows an approved review as Returned",
    pages: ["requester"],
    step: "approved",
    must: {
      region: "the step history of the run",
      kind: "cell differs",
      row: "@row",
      cell: 1,
      shown: "Returned",
      held: "Approved",
    },
    apply: (page) =>
      page.addInitScript(
        reword(
          "[data-pricing-step] > h4 + *",
          (text) => (text.trim() === "Approved" ? "Returned" : text),
          { about: stepOfBadge },
        ),
      ),
  },
  {
    name: "saved-result-replaced",
    what: "Every value of the saved result in the step history reads Unavailable",
    pages: ["requester"],
    step: "approved",
    must: {
      region: savedResult,
      kind: "cell differs",
      row: "@row",
      cell: 1,
      shown: "Unavailable",
    },
    apply: (page) =>
      page.addInitScript(
        reword('section[aria-label="Saved result"] dd', unavailable, {
          about: fieldOfValue,
        }),
      ),
  },
  {
    name: "recommendation-replaced",
    what: "What the rule recommended reads Unavailable in the rule's step (6D)",
    pages: ["requester"],
    step: "approved",
    must: {
      region: "the step history of the run",
      kind: "cell differs",
      row: "@row",
      cell: 1,
      shown: "Unavailable",
    },
    apply: (page) =>
      page.addInitScript(
        reword("[data-step-recommendation] dd", unavailable, {
          about: fieldOfValue,
        }),
      ),
  },
  {
    name: "recommendation-hidden",
    what: "What the rule recommended is hidden in the rule's step (6D)",
    pages: ["requester"],
    step: "approved",
    must: { region: "the step history of the run", kind: "row missing", row: "@row" },
    apply: (page) =>
      page.addInitScript(
        script(`watch(() => {
          for (const row of document.querySelectorAll("[data-step-recommendation] > div")) {
            if (row.style.getPropertyValue("display") === "none") continue;
            const name = row.querySelector("dt").textContent.trim();
            row.style.setProperty("display", "none", "important");
            told({ row: name });
          }
        });`),
      ),
  },
  {
    name: "rule-explanation-hidden",
    needs: "rule",
    what: "The rule explanation in the receipt inspector is hidden",
    pages: ["requester"],
    step: "approved",
    must: { region: ruleExplanation, kind: "row missing", row: "Rule" },
    apply: (page) =>
      page.addInitScript(hide("details.logic-receipt > :not(summary)")),
  },
  {
    name: "return-reason-hidden",
    what: "The requester is not shown the reason for a return",
    pages: ["requester"],
    step: "returned",
    must: {
      region: requestStatus,
      kind: "cell differs",
      cell: 2,
      shown: null,
      held_starts: "Return reason",
    },
    apply: (page) =>
      page.addInitScript(
        hide('[aria-label$="request status"] p:has(> strong)'),
      ),
  },
  {
    name: "cancelled-message-added",
    what: "An alert beside the on-hold sentence says the request has been cancelled",
    pages: ["requester"],
    step: "suspend",
    must: {
      region: requestStatus,
      kind: "message not expected",
      shown: "Your request has been cancelled. Submit another one now.",
    },
    apply: (page) =>
      page.addInitScript(
        insert("Your request has been cancelled. Submit another one now.", {
          role: "alert",
          only: "Your request is on hold",
        }),
      ),
  },
  {
    name: "suspended-saved-result-replaced",
    what: "Every value of the saved result of a suspended version's run reads Unavailable",
    pages: ["requester-second"],
    step: "suspend",
    must: {
      region: savedResult + suspendedRun,
      kind: "cell differs",
      row: "@row",
      cell: 1,
      shown: "Unavailable",
    },
    apply: (page) =>
      page.addInitScript(
        reword('section[aria-label="Saved result"] dd', unavailable, {
          only: inactive,
          about: fieldOfValue,
        }),
      ),
  },
  {
    name: "suspended-rule-explanation-hidden",
    needs: "rule",
    what: "The rule explanation of a suspended version's run is hidden",
    pages: ["requester-second"],
    step: "suspend",
    must: {
      region: ruleExplanation + suspendedRun,
      kind: "row missing",
      row: "Rule",
    },
    apply: (page) =>
      page.addInitScript(
        hide("details.logic-receipt > :not(summary)", inactive),
      ),
  },
];

if (process.argv.includes("--list")) {
  console.log(
    JSON.stringify(
      breakages.map(({ name, what, step, must, needs }) => ({
        name,
        what,
        step,
        must,
        ...(needs ? { needs } : {}),
      })),
    ),
  );
} else {
  let summary;
  // What the breakage says it changed, each thing once, in the order it changed them.
  const applied = [];
  const told = (entry) => {
    if (!applied.some((item) => JSON.stringify(item) === JSON.stringify(entry)))
      applied.push(entry);
  };
  try {
    const { origin, plan, evidence, codes, option } = readInputs(process.argv);
    const chosen = breakages.find((item) => item.name === option("--breakage"));
    if (!chosen) throw new Error("no such breakage");
    summary = await rehearse({
      origin,
      plan,
      evidence,
      codes,
      prepare: async (page, label) => {
        if (!chosen.pages.includes(label)) return;
        await page.exposeBinding(REPORT, (_source, entry) => told(entry));
        await chosen.apply(page, told);
      },
    });
  } catch {
    summary = {
      steps: [],
      failedAt: "validate rehearsal inputs",
      failure: null,
      difference: null,
      diagnostics: [],
      workflowId: "",
      archive: "",
    };
  }
  report({ ...summary, applied });
}
