// Rehearsal of one certified type on a real Studio. Run by scripts/type_demo_rehearsal.py
// against a fresh, already-running loopback --demo.
// Usage: node studio-ui/tests/type-rehearsal.browser.mjs http://127.0.0.1:PORT \
//          --plan PLAN.json --evidence DIRECTORY
// Send the role-to-code JSON object on stdin through the in-memory controller.
//
// This entry point runs the journey as it is. It reads nothing but the three arguments above
// and the access codes: no argument and no environment variable changes what a page shows.
// The breakage check has its own entry point, type-rehearsal-breakage.browser.mjs.
import { readInputs, rehearse, report } from "./type-rehearsal-journey.mjs";

let summary;
try {
  const { origin, plan, evidence, codes } = readInputs(process.argv);
  summary = await rehearse({ origin, plan, evidence, codes });
} catch {
  // The inputs were not usable. The reason is not printed: it could name a code.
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
