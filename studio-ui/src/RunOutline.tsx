import { EyeOff } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import {
  decisionWords,
  outlineStepWords,
  type RunOutline,
} from "./run-outline";

/**
 * The run page for a reader who may open the run but not read its content (ID-14): the same
 * page, with the content panels replaced by one line saying who can see them.
 */
export function RunOutlineView({ outline }: { outline: RunOutline }) {
  return (
    <section
      className="run-outline"
      aria-labelledby={`outline-${outline.id}`}
      data-run-outline={outline.id}
    >
      <div className="page-section-heading">
        <div>
          <h3 id={`outline-${outline.id}`}>
            {outline.workflow_name} · version {outline.version}
          </h3>
          <p>
            <Badge variant="outline">{outline.status.replaceAll("_", " ")}</Badge>{" "}
            Started <time dateTime={outline.created_at}>{outline.created_at}</time>
            {outline.finished_at && (
              <>
                {" "}· finished{" "}
                <time dateTime={outline.finished_at}>{outline.finished_at}</time>
              </>
            )}
          </p>
        </div>
      </div>
      <p role="note" className="run-empty run-outline-notice">
        <EyeOff size={19} aria-hidden="true" />
        <span>{outline.content.who}</span>
      </p>
      {outline.reason && (
        <p role="status" className="run-outline-reason">
          {outline.reason.message}
        </p>
      )}
      <div className="execution-details">
        <div>
          <strong>Decision</strong>
          <p>{decisionWords(outline.decision)}</p>
        </div>
      </div>
      <ol className="run-outline-steps" aria-label="Steps">
        {outline.steps.map((step) => (
          <li key={`${step.sequence}-${step.node_id}`}>
            {outlineStepWords(step)} ·{" "}
            <time dateTime={step.time}>{step.time}</time>
          </li>
        ))}
      </ol>
    </section>
  );
}
