import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Button } from "@/components/ui/button";
import type { TypeCaseResult, TypeCaseRun } from "./type-cases";
import type { WorkflowType } from "./workflow-types";
import {
  rehearsalChoices,
  traceWords,
  type BuilderTrace,
  type TraceMark,
} from "./type-trace";
import "./type-trace.css";

/** Keep the choice scoped to this sign-in. The builder separately matches workflow
 * and revision, and an edit hides the trace immediately. */
export function useBuilderTrace(identity: string) {
  const [choice, setChoice] = useState<{
    identity: string;
    trace: BuilderTrace;
  } | null>(null);
  const onTrace = useCallback(
    (trace: BuilderTrace | null) => {
      setChoice(trace ? { identity, trace } : null);
    },
    [identity],
  );
  return {
    trace: choice && choice.identity === identity ? choice.trace : null,
    onTrace,
  };
}

export function RehearsalRequest({
  type,
  id,
  value,
  disabled,
  onChange,
}: {
  type: WorkflowType;
  id: string;
  value: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  const choices = rehearsalChoices(type);
  return (
    <select
      id={id}
      className="input"
      value={value}
      disabled={disabled}
      onChange={(event) => onChange(event.target.value)}
    >
      {!choices.some((item) => item.value === value) && (
        <option value={value} disabled>
          {value ? `${value} · Not recorded` : "Choose a recorded example"}
        </option>
      )}
      {choices.map((item) => (
        <option key={item.value} value={item.value}>
          {item.label}
        </option>
      ))}
    </select>
  );
}

/** Mounted only beside current results. Removing or replacing them clears their highlights. */
export function TraceCaseButtons({
  run,
  workflowId,
  revision,
  onTrace,
}: {
  run: Omit<TypeCaseRun, "results"> & {
    results: (TypeCaseResult & { steps?: BuilderTrace["steps"] })[];
  };
  workflowId: string;
  revision: number;
  onTrace: (trace: BuilderTrace | null) => void;
}) {
  useLayoutEffect(() => () => onTrace(null), [run, onTrace]);
  if (run.revision !== revision) return null;
  return (
    <div
      className="pricing-actions"
      role="group"
      aria-label="Trace simulated cases"
    >
      {run.results.map((result) => {
        const steps = result.steps;
        return steps?.length ? (
          <Button
            key={result.name}
            variant="outline"
            size="sm"
            type="button"
            onClick={(event) =>
              onTrace({
                source: "case",
                name: result.name,
                workflowId,
                revision,
                steps,
                observed: result.observed,
                actualOutcome: result.actual_outcome,
                trigger: event.currentTarget,
              })
            }
          >
            Trace {result.name}
          </Button>
        ) : (
          <span key={result.name}>{result.name} · No steps recorded</span>
        );
      })}
    </div>
  );
}

/** Native buttons provide the same highlights on narrow screens and with the keyboard.
 * The illustration remains inert, with one accessible description. */
export function TypeTrace({
  trace,
  marks,
  unmatched,
  onSelect,
  onClear,
}: {
  trace: BuilderTrace | null;
  marks: ReadonlyMap<string, TraceMark>;
  unmatched: number;
  onSelect: (role: string) => void;
  onClear?: () => void;
}) {
  const note = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (trace) note.current?.focus();
  }, [trace]);
  const selected = [...marks.values()].find((mark) => mark.selected);
  return (
    <div className="type-trace">
      {trace && (
        <div ref={note} tabIndex={-1} className="type-trace-summary">
          <strong>
            {trace.source === "comparison"
              ? "Simulated comparison"
              : "Simulated case"}{" "}
            · {trace.name}
          </strong>
          {Object.entries(trace.observed ?? {}).map(([key, value]) => (
            <span key={key}>
              {key} · {value ?? "No observation"}
            </span>
          ))}
          {trace.actualOutcome && (
            <span>Simulated review · {trace.actualOutcome}</span>
          )}
          {unmatched > 0 && (
            <span>
              {unmatched} recorded {unmatched === 1 ? "step" : "steps"} could
              not be matched.
            </span>
          )}
          {trace.firstDifference && !marks.has(trace.firstDifference) && (
            <span>The first differing step is absent from this draft.</span>
          )}
          <span>Only recorded steps have a status.</span>
          {onClear && (
            <Button
              type="button"
              variant="outline"
              size="sm"
              onClick={() => {
                onClear();
                trace.trigger?.focus();
              }}
            >
              Clear trace
            </Button>
          )}
        </div>
      )}
      <div
        className="type-trace-picks"
        role="group"
        aria-label="Highlight a step in the diagram and list"
      >
        {[...marks.values()].map((mark) => (
          <button
            key={mark.role}
            type="button"
            aria-controls={`type-row-${mark.role}`}
            aria-pressed={mark.selected}
            data-trace-status={mark.status}
            data-first-difference={mark.different || undefined}
            onClick={() => onSelect(mark.role)}
          >
            {mark.label}
            {traceWords(mark) && <span>{traceWords(mark)}</span>}
          </button>
        ))}
      </div>
      {selected && (
        <div className="type-trace-summary">
          <span role="status">
            Role · {selected.role}
            {selected.ruleVersion != null &&
              ` · Rule version ${selected.ruleVersion}`}
            {trace &&
              ` · ${selected.status ? traceWords(selected) : "No step status recorded"}`}
          </span>
          <Button
            variant="outline"
            size="sm"
            type="button"
            onClick={() =>
              document.getElementById(`type-row-${selected.role}`)?.focus()
            }
          >
            Go to {selected.label} in the list
          </Button>
        </div>
      )}
    </div>
  );
}
