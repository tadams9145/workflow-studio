import { Check } from "lucide-react";

export interface BarStep {
  key: string;
  title: string;
  /** Finished, the one to do now, or waiting on an earlier step. */
  state: "done" | "now" | "later";
  status: string;
}

const stateWords = { done: "done", now: "current step", later: "not yet" };

/**
 * The steps of one piece of work in order, each with a line saying where it stands.
 * A step whose part of the page is on screen is a button that goes there; the others
 * are text. The bar reports; it does not hold anyone to an order.
 */
export function StepBar({
  label,
  steps,
  onGo,
}: {
  label: string;
  steps: readonly BarStep[];
  /** Given for the steps that have somewhere to go. */
  onGo: Partial<Record<string, () => void>>;
}) {
  return (
    <nav className="step-bar" aria-label={label}>
      <ol role="list">
        {steps.map((step, index) => {
          const go = onGo[step.key];
          const body = (
            <>
              <span className="step-mark" aria-hidden="true">
                {step.state === "done" ? <Check size={14} /> : index + 1}
              </span>
              <span className="step-text">
                <strong>
                  <span className="sr-only">
                    Step {index + 1} of {steps.length}, {stateWords[step.state]}
                    :{" "}
                  </span>
                  {step.title}
                </strong>
                <span className="step-status">{step.status}</span>
              </span>
            </>
          );
          return (
            <li
              key={step.key}
              data-step={step.key}
              data-state={step.state}
              aria-current={step.state === "now" ? "step" : undefined}
            >
              {go ? (
                <button type="button" onClick={go}>
                  {body}
                </button>
              ) : (
                <span className="step-still">{body}</span>
              )}
            </li>
          );
        })}
      </ol>
    </nav>
  );
}
