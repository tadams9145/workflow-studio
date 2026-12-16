import { utc } from "@/common/run-status";
import {
  runStatusWords,
  stepStatusWords,
  type PricingV2Outline as Outline,
} from "./pricing-v2";

/**
 * A pricing v2 run without its content (06-SPECS.md section 14): the version, the route,
 * each step with its status and the time the Studio recorded for it, and who decided and
 * when, under one line saying who can see the content. A step whose time was not recorded
 * shows none.
 */
export function PricingV2Outline({ run }: { run: Outline }) {
  return (
    <div className="space-y-2" data-pricing-v2-outline={run.id}>
      <p>
        Pricing change review v{run.version} · Release {run.release_id} ·{" "}
        {runStatusWords(run.status)}
      </p>
      {run.recommended_route && (
        <p>Recommended route: {run.recommended_route.label}</p>
      )}
      {run.decision && (
        <p>
          Reviewed by {run.decision.reviewer} at{" "}
          <time dateTime={run.decision.at}>{utc(run.decision.at)}</time>
        </p>
      )}
      <ol aria-label="Run steps">
        {run.steps.map((step) => (
          <li key={step.id}>
            {step.label}: {stepStatusWords(step)}
            {step.time && (
              <>
                {" "}
                · <time dateTime={step.time}>{utc(step.time)}</time>
              </>
            )}
          </li>
        ))}
      </ol>
      <p role="note">{run.content.who}</p>
    </div>
  );
}
