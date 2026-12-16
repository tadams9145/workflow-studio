import { useEffect, useId, useState } from "react";
import { Button } from "@/components/ui/button";
import type { SignIn } from "./held-work";
import type { BuilderTrace } from "./type-trace";
import type { TypesApi } from "./workflow-types";
import {
  readComparison,
  type ComparedCase,
  type Comparison,
  type Definition,
  type Rehearsal,
  type Selection,
} from "./compare-active";
import "./compare-active.css";

const words = (value: string) => value.replace(/[-_]/g, " ");
const operators: Record<string, string> = {
  eq: "equals",
  ne: "differs from",
  lt: "is less than",
  le: "is at most",
  gt: "is greater than",
  ge: "is at least",
  in: "is one of",
  not_in: "is outside",
};
const action = (choice: string) =>
  choice === "approve" ? "Approve" : "Return";
const verdict = (passed: boolean | null) =>
  passed == null ? "Does not apply" : passed ? "Passed" : "Failed";

function fields(values: Record<string, unknown>, exactNames = false) {
  return Object.entries(values)
    .map(
      ([name, value]) =>
        `${exactNames ? name : words(name)} = ${value === null ? "unavailable" : typeof value === "object" ? JSON.stringify(value) : String(value)}`,
    )
    .join(", ");
}

function DefinitionView({
  side,
  definition,
}: {
  side: string;
  definition: Definition;
}) {
  return (
    <section>
      <h5>
        {side} · {definition.type_id} v{definition.type_version}
      </h5>
      <strong>Reviewer requirements</strong>
      {Object.entries(definition.reviewers).map(([role, policy]) => (
        <p key={role}>
          {words(role)} · {fields(policy)}
        </p>
      ))}
      <strong>Saved fields and origins</strong>
      {Object.entries(definition.schema).map(([branch, schema]) => (
        <ul key={branch}>
          {Object.entries(schema).map(([name, field]) => (
            <li key={name}>
              <code>
                {branch}.{name}
              </code>{" "}
              · {String(field.type)}
              {field.required === false ? " (optional)" : ""}
              {definition.origins[`${branch}.${name}`] && (
                <>
                  {" "}
                  from <code>{definition.origins[`${branch}.${name}`]}</code>
                </>
              )}
            </li>
          ))}
        </ul>
      ))}
      <details>
        <summary>Full schema and field mappings</summary>
        <pre tabIndex={0}>
          {JSON.stringify(
            { schema: definition.schema, origins: definition.origins },
            null,
            2,
          )}
        </pre>
      </details>
    </section>
  );
}

function Observed({
  side,
  result,
  definition,
  first,
}: {
  side: string;
  result: Rehearsal;
  definition: Definition;
  first: string | null;
}) {
  return (
    <section>
      <h5>{side}</h5>
      <ol className="comparison-path" aria-label={`${side} steps`}>
        {result.steps.map(({ node_id, status }, i) => (
          <li key={i} aria-current={node_id === first ? "step" : undefined}>
            {words(node_id)}
            {status === "completed" ? "" : ` (${status})`}
          </li>
        ))}
      </ol>
      <p>{fields(result.observed)}</p>
      {result.approval_level && <p>Approval level · {result.approval_level}</p>}
      <strong>Rule findings</strong>
      {result.findings.length ? (
        result.findings.map((finding) => {
          const rule = definition.rules[finding.id];
          return (
            <p key={finding.rule_version}>
              {finding.label} ({finding.class}) · {finding.rule_version}
              {finding.lines.length > 0 && <> · {finding.lines.join(", ")}</>}
              {rule && (
                <>
                  {" "}
                  · {words(rule.left)}{" "}
                  {operators[rule.operator] ?? rule.operator}{" "}
                  {rule.right.split("|").join(", ")}
                </>
              )}
              {" → "}
              {words(finding.route)}
            </p>
          );
        })
      ) : (
        <p>None recorded</p>
      )}
      {result.blocked ? (
        <p className="pricing-error">
          {side} blocked · <code>{result.blocked}</code>
        </p>
      ) : (
        <p>Simulated decision · {result.outcome}</p>
      )}
      <p>
        Submitted expectations ·{" "}
        <strong>{verdict(result.passed_submitted)}</strong>
      </p>
      <p>
        Draft expectations · <strong>{verdict(result.passed_draft)}</strong>
      </p>
      <strong>Business result</strong>
      {result.business ? (
        <dl>
          {Object.entries(result.business).map(([name, value]) => (
            <div key={name}>
              <dt>{name}</dt>
              <dd>
                {typeof value === "object"
                  ? JSON.stringify(value)
                  : String(value)}
                {result.origins[name] && <> · from {result.origins[name]}</>}
              </dd>
            </div>
          ))}
        </dl>
      ) : (
        <p>No result saved</p>
      )}
      <details>
        <summary>Run metadata</summary>
        <p>{fields(result.metadata, true)}</p>
      </details>
    </section>
  );
}

const membership = {
  added: "Added to draft",
  missing: "Missing from draft",
  matched: "",
  action_changed: "Reviewer action changed",
  input_changed: "Input changed",
};

function headline(item: ComparedCase) {
  return [
    membership[item.membership],
    item.comparable
      ? item.changes.length
        ? item.changes.map(words).join(", ")
        : "No behavior change"
      : ["Not comparable", ...item.changes.map(words)].join(" · "),
    item.expectation_changed && "Expectations changed",
    item.draft?.passed_submitted === false && "Fails submitted expectations",
    item.draft?.passed_draft === false && "Fails draft expectations",
  ]
    .filter(Boolean)
    .join(" · ");
}

export function ComparisonReport({
  report,
  selected,
  onSelect,
  onJump,
}: {
  report: Comparison;
  selected: string | null;
  onSelect: (item: ComparedCase) => void;
  onJump?: () => void;
}) {
  const detail = useId();
  const item = report.cases.find((row) => row.name === selected);
  const warnings = [
    ...report.active.caller_issues.map(
      (issue) => `Active version ${report.active_version} · ${issue}`,
    ),
    ...report.draft.caller_issues.map(
      (issue) => `Draft revision ${report.revision} · ${issue}`,
    ),
  ];
  return (
    <div className="comparison-report">
      <h4>
        Active version {report.active_version} and draft revision{" "}
        {report.revision}
      </h4>
      <p className="pricing-meta">
        Synthetic comparison · {report.active_release_id}
      </p>
      <p>
        Reviewer requirements{" "}
        {report.reviewer_changed ? "changed" : "unchanged"} · Field origins{" "}
        {report.origins_changed ? "changed" : "unchanged"} · Saved schema{" "}
        {report.schema_changed ? "changed" : "unchanged"}
      </p>
      <details>
        <summary>
          Caller compatibility ·{" "}
          {warnings.length && report.compatibility.status === "compatible"
            ? "review required"
            : words(report.compatibility.status)}
        </summary>
        {warnings.length > 0 && (
          <div className="pricing-error">
            <p>Check the generated caller before switching releases.</p>
            {warnings.map((warning) => (
              <p key={warning}>{warning}</p>
            ))}
          </div>
        )}
        {report.compatibility.changes.map((change) => (
          <p key={`${change.path}:${change.code}`}>
            <strong>
              {words(change.kind)} · {words(change.code)}
            </strong>{" "}
            <code>{change.path}</code> · {change.remediation}
          </p>
        ))}
        <div className="comparison-pair">
          <DefinitionView side="Active" definition={report.active} />
          <DefinitionView side="Draft" definition={report.draft} />
        </div>
      </details>
      <p>
        Choose a case to follow both runs. Each uses the draft’s inputs and
        simulated reviewer action.
      </p>
      <ul className="comparison-cases">
        {report.cases.map((row) => (
          <li key={row.name}>
            <button
              type="button"
              aria-pressed={row === item}
              aria-controls={detail}
              onClick={() => onSelect(row)}
            >
              <strong>{row.name}</strong>
              <span>{headline(row)}</span>
              {row.reason && <span>{row.reason}</span>}
            </button>
          </li>
        ))}
      </ul>
      <div id={detail}>
        {item && (
          <>
            <h4>{item.name}</h4>
            {item.first_difference && (
              <p role="status">
                First differing step ·{" "}
                <strong>{words(item.first_difference)}</strong>
              </p>
            )}
            {item.first_difference && onJump && (
              <Button
                type="button"
                variant="outline"
                size="sm"
                onClick={onJump}
              >
                Go to the first differing block
              </Button>
            )}
            {item.action && (
              <p>Simulated reviewer action · {action(item.action)}</p>
            )}
            {item.submitted_expectation && (
              <p>
                Submitted expectations ·{" "}
                {fields(item.submitted_expectation.expected)} ·{" "}
                {item.submitted_expectation.expected_outcome} (
                {action(item.submitted_expectation.action)})
              </p>
            )}
            {item.draft_expectation && (
              <p>
                Draft expectations · {fields(item.draft_expectation.expected)} ·{" "}
                {item.draft_expectation.expected_outcome}
              </p>
            )}
            {item.active && item.draft && (
              <>
                {item.active.source_digest &&
                  item.active.source_digest === item.draft.source_digest &&
                  Object.entries(item.facts).map(([line, facts]) => (
                    <p key={line}>
                      {line === "request"
                        ? "Source request"
                        : `Source line ${line}`}{" "}
                      · {fields(facts)}
                    </p>
                  ))}
                <div className="comparison-pair">
                  <Observed
                    side="Active"
                    result={item.active}
                    definition={report.active}
                    first={item.first_difference}
                  />
                  <Observed
                    side="Draft"
                    result={item.draft}
                    definition={report.draft}
                    first={item.first_difference}
                  />
                </div>
                {item.comparable && (
                  <p className="pricing-meta">
                    Metadata differences ·{" "}
                    {item.metadata_changes.join(", ") || "none"}. These do not
                    count as business changes.
                  </p>
                )}
              </>
            )}
          </>
        )}
      </div>
    </div>
  );
}

/** Remount this control on case edits so a late response cannot describe the edited list. */
export function CompareWithActive({
  workflowId,
  revision,
  cases,
  bind,
  disabled,
  onHighlight,
  onTrace,
}: Selection & {
  workflowId: string;
  bind: () => SignIn<TypesApi>;
  disabled: boolean;
  onHighlight?: (role: string | null) => void;
  onTrace?: (trace: BuilderTrace | null) => void;
}) {
  const [report, setReport] = useState<Comparison | null>(null);
  const [selected, setSelected] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const current = report?.cases.find((item) => item.name === selected);
  useEffect(() => {
    onHighlight?.(current?.first_difference ?? null);
    if (current) {
      onTrace?.({
        workflowId,
        revision,
        name: current.name,
        source: "comparison",
        firstDifference: current.first_difference ?? undefined,
        steps: current.draft?.steps ?? [],
        observed: current.draft?.observed,
        actualOutcome: current.draft?.outcome,
      });
    }
    return () => {
      onHighlight?.(null);
      if (current) onTrace?.(null);
    };
  }, [current, onHighlight, onTrace, workflowId, revision]);

  async function compare() {
    const chain = bind();
    setReport(null);
    setSelected(null);
    setBusy(true);
    setError("");
    try {
      const next = await readComparison(chain.api, workflowId, {
        revision,
        cases,
      });
      if (!chain.holds()) return;
      setReport(next);
      setSelected(
        next.cases.find((item) => item.first_difference)?.name ??
          next.cases[0]?.name ??
          null,
      );
    } catch (failure) {
      if (chain.holds())
        setError(
          failure instanceof Error
            ? failure.message
            : "The comparison could not run. Try again.",
        );
    } finally {
      if (chain.holds()) setBusy(false);
    }
  }

  return (
    <section className="version-changes" aria-label="Compare draft examples">
      <Button
        type="button"
        variant="outline"
        disabled={disabled || busy}
        onClick={compare}
      >
        {busy ? "Comparing examples…" : "Compare with active"}
      </Button>
      <p className="pricing-meta">
        <span role="status">
          {busy && "Running both versions on the same synthetic examples…"}
        </span>
        {!busy &&
          "Optional synthetic rehearsal. It leaves submission and activation checks unchanged."}
      </p>
      {error && (
        <p className="pricing-error" role="alert">
          {error}
        </p>
      )}
      {report && (
        <ComparisonReport
          report={report}
          selected={selected}
          onSelect={(row) => setSelected(row.name)}
          onJump={
            (onHighlight || onTrace) && current?.first_difference
              ? () =>
                  document
                    .getElementById(
                      `${onTrace ? "type-row" : "comparison-block"}-${current.first_difference}`,
                    )
                    ?.focus()
              : undefined
          }
        />
      )}
    </section>
  );
}
