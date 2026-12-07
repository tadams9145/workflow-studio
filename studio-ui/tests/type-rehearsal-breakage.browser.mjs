// The breakage check's browser entry point. Run by scripts/type_rehearsal_breakage_check.py.
// Usage: node studio-ui/tests/type-rehearsal-breakage.browser.mjs --list
//        node studio-ui/tests/type-rehearsal-breakage.browser.mjs --breakage NAME \
//          http://127.0.0.1:PORT --plan PLAN.json --evidence DIRECTORY
//
// It runs the same journey as type-rehearsal.browser.mjs, with one thing wrong on the pages
// of one role: a style or a script put into the page, or an answer rewritten on its way to
// the page. The Studio is not touched, and neither are the journey's own reads of the
// Studio, which do not pass through a page. Each breakage names the step that must fail and
// words that the failure must contain. A rehearsal that still passes with one of these in
// place has a step that does not look at what it claims to.
import { readInputs, rehearse, report } from "./type-rehearsal-journey.mjs";

/** A style sheet put into every document the page loads. */
const style = (rules) => ({
  content: `(() => {
    const add = () => {
      const sheet = document.createElement("style");
      sheet.textContent = ${JSON.stringify(rules)};
      document.head.append(sheet);
    };
    if (document.head) add();
    else document.addEventListener("DOMContentLoaded", add);
  })();`,
});
/**
 * Rewrites the text a person reads in every element the selector matches, as it appears,
 * while the page holds the words `only` (always, when none are given). A change must not
 * undo itself: one that did would rewrite the page without end.
 */
const reword = (selector, change, only = "") => ({
  content: `(() => {
    const change = ${change.toString()};
    const apply = () => {
      if (!document.body || !document.body.innerText.includes(${JSON.stringify(only)})) return;
      for (const element of document.querySelectorAll(${JSON.stringify(selector)})) {
        const walker = document.createTreeWalker(element, NodeFilter.SHOW_TEXT);
        for (let node = walker.nextNode(); node; node = walker.nextNode()) {
          const next = change(node.nodeValue);
          if (next !== node.nodeValue) node.nodeValue = next;
        }
      }
    };
    new MutationObserver(apply).observe(document, {
      childList: true,
      subtree: true,
      characterData: true,
    });
  })();`,
});
/** Rewrites the Studio's answers to one page's reads of some routes, before the page gets them. */
const answers = (page, matches, change) =>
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
      if (response.ok()) change(body);
      return route.fulfill({ response, json: body });
    },
  );
const caseRoutes = (path) =>
  /^\/api\/workflows\/[^/]+\/cases(\/test|\/confirm)?$/.test(path);
const eachResult = (change) => (body) => {
  for (const result of body?.run?.results ?? []) change(result);
};
const reviewRoutes = (path) => /^\/api\/reviews(\/[^/]+)?$/.test(path);
const eachPacket = (change) => (body) => {
  for (const record of Array.isArray(body) ? body : [body])
    if (record?.packet?.fields) change(record.packet);
};
const dated = (start) =>
  new Function(
    "text",
    `return text.startsWith(${JSON.stringify(start)}) && !text.includes("1900")
      ? text.replace(/\\.?$/, (end) => " on Jan 1, 1900" + end)
      : text;`,
  );

// Each breakage: the pages it is put on, the step that must fail, and words its failure holds.
export const breakages = [
  {
    name: "summary-replaced",
    what: "The analyst's summary is replaced by the words Summary unavailable",
    pages: ["analyst"],
    step: "rehearse",
    reason: "the summary shown to the analyst",
    apply: (page) =>
      page.addInitScript(
        style(
          '[aria-label="Plain-language summary"] > * { display: none !important; } [aria-label="Plain-language summary"]::before { content: "Summary unavailable"; }',
        ),
      ),
  },
  {
    name: "summary-items-hidden",
    what: "Every line of the analyst's summary is hidden and its headings are left",
    pages: ["analyst"],
    step: "rehearse",
    reason: "the summary shown to the analyst",
    apply: (page) =>
      page.addInitScript(
        style(
          '[aria-label="Plain-language summary"] li { display: none !important; }',
        ),
      ),
  },
  {
    name: "case-outcome-wrong",
    what: "The analyst's case evidence shows the opposite outcome for every case",
    pages: ["analyst"],
    step: "rehearse",
    reason: "the case evidence shown to the analyst",
    apply: (page) =>
      answers(
        page,
        caseRoutes,
        eachResult((result) => {
          if (result.actual_outcome)
            result.actual_outcome =
              result.actual_outcome === "approved" ? "returned" : "approved";
        }),
      ),
  },
  {
    name: "reviewer-action-swapped",
    what: "The analyst's case evidence swaps Approve and Return in the Reviewer column",
    pages: ["analyst"],
    step: "rehearse",
    reason: "the case evidence shown to the analyst",
    apply: (page) =>
      answers(
        page,
        caseRoutes,
        eachResult((result) => {
          result.action = result.action === "approve" ? "reject" : "approve";
        }),
      ),
  },
  {
    name: "failed-reason-removed",
    what: "The analyst's case evidence shows a failed case with no reason",
    pages: ["analyst"],
    step: "rehearse",
    reason: "the case evidence shown to the analyst",
    apply: (page) =>
      answers(
        page,
        caseRoutes,
        eachResult((result) => {
          result.failures = [];
        }),
      ),
  },
  {
    name: "owner-summary-hidden",
    what: "The release owner's summary is hidden",
    pages: ["release-owner"],
    step: "activate",
    reason: "the summary shown to the release owner",
    apply: (page) =>
      page.addInitScript(
        style(
          '[aria-label="Plain-language summary"] { display: none !important; }',
        ),
      ),
  },
  {
    name: "owner-reviewer-action-swapped",
    what: "The release owner's case evidence swaps Approve and Return in the Reviewer column",
    pages: ["release-owner"],
    step: "activate",
    reason: "the case evidence shown to the release owner",
    apply: (page) =>
      answers(
        page,
        (path) => /^\/api\/releases\/[^/]+\/evidence$/.test(path),
        eachResult((result) => {
          result.action = result.action === "approve" ? "reject" : "approve";
        }),
      ),
  },
  {
    name: "packet-field-removed",
    what: "One field is missing from the reviewer's packet",
    pages: ["reviewer"],
    step: "approved",
    reason: "the review packet shown to the reviewer",
    apply: (page) =>
      answers(
        page,
        reviewRoutes,
        eachPacket((packet) => {
          const names = Object.keys(packet.fields).filter(
            (name) => name !== "ai_summary",
          );
          delete packet.fields[names.at(-1)];
        }),
      ),
  },
  {
    name: "draft-blank",
    what: "The AI draft in the reviewer's packet is blank",
    pages: ["reviewer"],
    step: "approved",
    reason: "the review packet shown to the reviewer",
    apply: (page) =>
      answers(
        page,
        reviewRoutes,
        eachPacket((packet) => {
          if ("ai_summary" in packet.fields) packet.fields.ai_summary = "";
        }),
      ),
  },
  {
    name: "draft-unlabelled",
    what: "The draft in the reviewer's packet is shown without its AI draft label",
    pages: ["reviewer"],
    step: "approved",
    reason: "the review packet shown to the reviewer",
    apply: (page) =>
      answers(
        page,
        reviewRoutes,
        eachPacket((packet) => {
          if (packet.origins?.ai_summary) packet.origins.ai_summary = "derived";
        }),
      ),
  },
  {
    name: "deadline-wrong-requester",
    what: "The requester's status shows the deadline on a wrong date",
    pages: ["requester"],
    step: "approved",
    reason: "the request status shown to the requester",
    apply: (page) =>
      page.addInitScript(
        reword(
          '[aria-label$="request status"] p',
          dated("A reviewer must decide by"),
        ),
      ),
  },
  {
    name: "deadline-wrong-inbox",
    what: "The reviewer's inbox row shows the deadline on a wrong date",
    pages: ["reviewer"],
    step: "approved",
    reason: "the deadline on the reviewer's inbox row",
    apply: (page) =>
      page.addInitScript(
        reword("span.review-list-item-meta", dated("Decide by")),
      ),
  },
  {
    name: "deadline-wrong-packet",
    what: "The reviewer's packet shows the deadline on a wrong date",
    pages: ["reviewer"],
    step: "approved",
    reason: "the deadline in the reviewer's packet",
    apply: (page) =>
      page.addInitScript(
        reword("header.review-packet-header time", dated("Decide by")),
      ),
  },
  {
    name: "run-list-outcome-wrong",
    what: "The run list shows an approved run as rejected",
    pages: ["requester"],
    step: "approved",
    reason: "the run's row in the run list",
    apply: (page) =>
      page.addInitScript(
        reword(".history-row .status-word", (text) =>
          text.trim() === "Completed" ? "Rejected" : text,
        ),
      ),
  },
  {
    name: "run-summary-wrong",
    what: "The run summary shows an approved run as rejected",
    pages: ["requester"],
    step: "approved",
    reason: "the run summary",
    apply: (page) =>
      page.addInitScript(
        reword(".run-header .run-status", (text) =>
          text.includes("Run completed")
            ? text.replace("Run completed", "Review rejected")
            : text,
        ),
      ),
  },
  {
    name: "history-badge-wrong",
    what: "The step history shows an approved review as Returned",
    pages: ["requester"],
    step: "approved",
    reason: "the step history of the run",
    apply: (page) =>
      page.addInitScript(
        // One way only: a change that undid itself would rewrite the page without end.
        reword("[data-pricing-step] > h4 + *", (text) =>
          text.trim() === "Approved" ? "Returned" : text,
        ),
      ),
  },
  {
    name: "saved-result-replaced",
    what: "Every value of the saved result in the step history reads Unavailable",
    pages: ["requester"],
    step: "approved",
    reason: "the saved result in the step history",
    apply: (page) =>
      page.addInitScript(
        reword('section[aria-label="Saved result"] dd', (text) =>
          text.trim() ? "Unavailable" : text,
        ),
      ),
  },
  {
    name: "rule-explanation-hidden",
    what: "The rule explanation in the receipt inspector is hidden",
    pages: ["requester"],
    step: "approved",
    reason: "the rule explanation in the receipt inspector",
    apply: (page) =>
      page.addInitScript(
        style(
          "details.logic-receipt > :not(summary) { display: none !important; }",
        ),
      ),
  },
  {
    name: "return-reason-hidden",
    what: "The requester is not shown the reason for a return",
    pages: ["requester"],
    step: "returned",
    reason: "the request status shown to the requester",
    apply: (page) =>
      page.addInitScript(
        style(
          '[aria-label$="request status"] p:has(> strong) { display: none !important; }',
        ),
      ),
  },
  {
    name: "suspended-saved-result-replaced",
    what: "Every value of the saved result of a suspended version's run reads Unavailable",
    pages: ["requester-second"],
    step: "suspend",
    reason: "the saved result in a suspended version's step history",
    apply: (page) =>
      page.addInitScript(
        reword(
          'section[aria-label="Saved result"] dd',
          (text) => (text.trim() ? "Unavailable" : text),
          // Only on the page of a run whose version is not active.
          "This version is no longer active",
        ),
      ),
  },
];

if (process.argv.includes("--list")) {
  console.log(
    JSON.stringify(
      breakages.map(({ name, what, step, reason }) => ({
        name,
        what,
        step,
        reason,
      })),
    ),
  );
} else {
  let summary;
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
        if (chosen.pages.includes(label)) await chosen.apply(page);
      },
    });
  } catch {
    summary = {
      steps: [],
      failedAt: "validate rehearsal inputs",
      failure: null,
      diagnostics: [],
      workflowId: "",
      archive: "",
    };
  }
  report(summary);
}
