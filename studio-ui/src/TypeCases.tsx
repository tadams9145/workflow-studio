import { useCallback, useEffect, useRef, useState } from "react";
import { CircleCheck, CircleX, Play, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Choice, Field } from "@/components/ui/field";
import { Blockers, SummaryView } from "./PricingCases";
import {
  actionWords,
  caseMode,
  caseProblems,
  caseStateView,
  confirmCases,
  formValue,
  MAX_CASES,
  MIN_CASES,
  newCase,
  outcomeWords,
  CONFIRMED_ANNOUNCEMENT,
  expectationRefusals,
  readCases,
  reloadsCases,
  runAnnouncement,
  resultRows,
  runCases,
  setExpected,
  setFormValue,
  type TypeCaseRun,
  type TypeCaseState,
} from "./type-cases";
import { cannotOpen, readRefused, refusal } from "./type-refusals";
import {
  caseEditGeneration,
  heldCaseEdits,
  holdCaseEdits,
  releaseCaseEdits,
  type HeldCaseEdits,
  type HeldSlot,
} from "./held-work";
import type {
  FormField,
  ObservedField,
  TypeCase,
  TypesApi,
  WorkflowType,
} from "./workflow-types";
import "./pricing-cases.css";
import "./certified-type.css";

/** The server's judgement of each case: what was expected, what was observed, and why it failed. */
export function TypeCaseResults({
  run,
  observed,
}: {
  run: TypeCaseRun;
  observed: readonly ObservedField[];
}) {
  return (
    <div className="pricing-results" role="region" aria-label="Case results">
      <p className="pricing-meta">
        Run by {run.ran_by} at {run.ran_at} in a disposable synthetic rehearsal.
      </p>
      <table>
        <thead>
          <tr>
            <th scope="col">Case</th>
            <th scope="col">Reviewer</th>
            <th scope="col">Outcome</th>
            {observed.map((field) => (
              <th key={field.name} scope="col">
                {field.label}
              </th>
            ))}
            <th scope="col">Result</th>
          </tr>
        </thead>
        <tbody>
          {resultRows(run, observed).map((row) => (
            <tr key={row.name} data-passed={row.passed}>
              <th scope="row">{row.name}</th>
              <td>{row.action}</td>
              <td>
                {row.outcome} (expected {row.expectedOutcome})
              </td>
              {row.values.map((value) => (
                <td key={value.label}>
                  {value.observed} (expected {value.expected})
                </td>
              ))}
              <td>
                {row.passed ? (
                  <span className="pricing-pass">
                    <CircleCheck aria-hidden /> Passed
                  </span>
                ) : (
                  <span className="pricing-fail">
                    <CircleX aria-hidden /> Failed
                    <ul>
                      {row.failures.map((why) => (
                        <li key={why}>{why}</li>
                      ))}
                    </ul>
                  </span>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}


function FormInput({
  id,
  field,
  value,
  disabled,
  onChange,
}: {
  id: string;
  field: FormField | ObservedField;
  value: string;
  disabled: boolean;
  onChange: (value: string) => void;
}) {
  return field.choices.length ? (
    <Choice
      label={field.label}
      value={value}
      disabled={disabled}
      onChange={onChange}
      items={field.choices}
    />
  ) : (
    <Input
      id={id}
      inputMode={"kind" in field && field.kind === "decimal" ? "decimal" : undefined}
      value={value}
      disabled={disabled}
      onChange={(event) => onChange(event.target.value)}
    />
  );
}

export function TypeCaseRow({
  item,
  index,
  type,
  disabled,
  canRemove,
  onChange,
  onRemove,
  refusals,
}: {
  item: TypeCase;
  index: number;
  type: WorkflowType;
  disabled: boolean;
  canRemove: boolean;
  onChange: (next: TypeCase) => void;
  onRemove: () => void;
  /** The server's refusal of a missing expectation, by "case position:field". */
  refusals: Map<string, string>;
}) {
  const id = `type-case-${index}`;
  return (
    <fieldset className="pricing-case" disabled={disabled}>
      <legend>Case {index + 1}</legend>
      <Field label="Name" htmlFor={`${id}-name`}>
        <Input
          id={`${id}-name`}
          value={item.name}
          onChange={(event) => onChange({ ...item, name: event.target.value })}
        />
      </Field>
      {caseMode(item) === "form" ? (
        type.form.map((field) => (
          <Field
            key={field.name}
            label={field.label}
            htmlFor={`${id}-form-${field.name}`}
            hint="Made-up value"
          >
            <FormInput
              id={`${id}-form-${field.name}`}
              field={field}
              value={formValue(item, field)}
              disabled={disabled}
              onChange={(value) => onChange(setFormValue(item, field, value))}
            />
          </Field>
        ))
      ) : (
        <Field label="Request (kept as written)">
          <pre className="type-request-value" tabIndex={0}>
            {JSON.stringify(item.inputs, null, 2)}
          </pre>
        </Field>
      )}
      <Field label="Reviewer's action">
        <Choice
          label="Reviewer's action"
          value={item.action}
          disabled={disabled}
          onChange={(value) =>
            onChange({ ...item, action: value === "reject" ? "reject" : "approve" })
          }
          items={[
            { value: "approve", label: actionWords.approve },
            { value: "reject", label: actionWords.reject },
          ]}
        />
      </Field>
      <Field label="Expected outcome">
        <Choice
          label="Expected outcome"
          value={item.expected_outcome}
          disabled={disabled}
          onChange={(value) =>
            onChange({
              ...item,
              expected_outcome: value === "returned" ? "returned" : "approved",
            })
          }
          items={[
            { value: "approved", label: outcomeWords.approved },
            { value: "returned", label: outcomeWords.returned },
          ]}
        />
      </Field>
      {type.observed.map((field) => {
        const label = `Expected ${field.label.toLowerCase()}`;
        const value = item.expected[field.name] ?? "";
        const told = refusals.get(`${index}:${field.name}`);
        const toldId = `${id}-expected-${field.name}-refusal`;
        return (
          <Field key={field.name} label={label} htmlFor={`${id}-expected-${field.name}`}>
            {field.choices.length ? (
              <Choice
                label={label}
                value={value}
                disabled={disabled}
                required
                invalid={!!told}
                describedBy={told ? toldId : undefined}
                onChange={(next) => onChange(setExpected(item, field.name, next))}
                items={field.choices}
              />
            ) : (
              <Input
                id={`${id}-expected-${field.name}`}
                value={value}
                disabled={disabled}
                required
                aria-required="true"
                aria-invalid={told ? true : undefined}
                aria-describedby={told ? toldId : undefined}
                onChange={(event) =>
                  onChange(setExpected(item, field.name, event.target.value))
                }
              />
            )}
            {told && (
              <p id={toldId} role="alert" className="inline-error">
                {told}
              </p>
            )}
          </Field>
        );
      })}
      {canRemove && (
        <Button type="button" variant="ghost" size="sm" onClick={onRemove}>
          <Trash2 aria-hidden /> Remove case
        </Button>
      )}
    </fieldset>
  );
}

/**
 * Example cases, the plain-language summary and Submit for activation for one revision of a
 * draft of a certified type. The server runs the cases and decides pass, readiness and
 * confirmation; this panel shows its answer.
 */
export function TypeCases({
  api,
  workflowId,
  revision,
  type,
  canAuthor,
  canPublish,
  onSubmit,
  held,
}: {
  api: TypesApi;
  workflowId: string;
  revision: number;
  type: WorkflowType;
  canAuthor: boolean;
  canPublish: boolean;
  /** Submits this revision for activation and answers with the version it became. */
  onSubmit: () => Promise<{ version: number }>;
  /** Where unrun case edits are kept while the person is on another view. */
  held?: HeldSlot<HeldCaseEdits<TypeCase>>;
}) {
  const [state, setState] = useState<TypeCaseState | null>(null);
  const [cases, setCases] = useState<TypeCase[]>([]);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState<"" | "run" | "confirm" | "submit">("");
  const [error, setError] = useState("");
  // True when the cases were refused for the person signed in.
  const [unreadable, setUnreadable] = useState(false);
  const [submitted, setSubmitted] = useState("");
  // The server's refusal of a missing expectation, placed beside each empty field.
  const [placed, setPlaced] = useState<Map<string, string>>(new Map());
  // Announced when results or a confirmation arrive.
  const [announced, setAnnounced] = useState("");
  const sequence = useRef(0);

  const accept = useCallback(
    (next: TypeCaseState) => {
      setState(next);
      setCases(next.cases);
      setDirty(false);
    },
    [],
  );

  useEffect(() => {
    const current = ++sequence.current;
    setState(null);
    setError("");
    readCases(api, workflowId, revision)
      .then((next) => {
        if (current !== sequence.current) return;
        // Edits made before the person left this view come back, still to be run.
        const kept = held && heldCaseEdits(held, revision);
        if (kept) {
          setState(next);
          setCases(kept);
          setDirty(true);
        } else accept(next);
      })
      .catch((failure: unknown) => {
        if (current !== sequence.current) return;
        if (readRefused(failure)) setUnreadable(true);
        else setError(refusal(failure).message);
      });
    // Read once for each revision; the slot is looked at when the answer arrives.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, workflowId, revision]);

  const act = async (kind: "run" | "confirm" | "submit", work: () => Promise<void>) => {
    setBusy(kind);
    setError("");
    setSubmitted("");
    try {
      await work();
    } catch (failure) {
      setError(refusal(failure).message);
    } finally {
      setBusy("");
    }
  };

  const run = () =>
    act("run", async () => {
      const problems = caseProblems(cases);
      if (problems.length) throw new Error(problems.join(" "));
      // The edits this rehearsal runs; later edits, made meanwhile, are kept.
      const generation = held ? caseEditGeneration(held) : undefined;
      let next: TypeCaseState;
      try {
        next = await runCases(api, workflowId, revision, cases);
      } catch (failure) {
        const told = refusal(failure);
        setPlaced(expectationRefusals(told.code, told.message, cases, type.observed));
        throw failure;
      }
      setPlaced(new Map());
      if (held) releaseCaseEdits(held, generation);
      accept(next);
      if (next.run) setAnnounced(runAnnouncement(next.run));
    });
  const confirm = () =>
    act("confirm", async () => {
      if (!state?.run) return;
      try {
        accept(await confirmCases(api, workflowId, state));
        setAnnounced(CONFIRMED_ANNOUNCEMENT);
      } catch (failure) {
        // The results or summary changed elsewhere: show what is now held, to confirm afresh.
        if (reloadsCases(refusal(failure).code))
          accept(await readCases(api, workflowId, revision));
        throw failure;
      }
    });
  const submit = () =>
    act("submit", async () => {
      try {
        const release = await onSubmit();
        setSubmitted(`Version ${release.version} submitted for activation.`);
      } catch (failure) {
        // Something changed elsewhere: read the server's state again, then say why.
        if (reloadsCases(refusal(failure).code))
          accept(await readCases(api, workflowId, revision));
        throw failure;
      }
      accept(await readCases(api, workflowId, revision));
    });

  /** Changes the cases on screen; until they are run they are kept for this revision. */
  const change = (next: TypeCase[]) => {
    setPlaced(new Map());
    setCases(next);
    setDirty(true);
    if (held) holdCaseEdits(held, revision, next);
  };
  const edit = (index: number, next: TypeCase) =>
    change(cases.map((item, i) => (i === index ? next : item)));
  const editable = canAuthor && !busy;
  const view = caseStateView(state, dirty);

  return (
    <section className="pricing-cases" aria-labelledby="type-cases-title">
      <h3 id="type-cases-title">Example cases</h3>
      <p className="pricing-notice" role="note">
        Cases must use made-up data. Never enter real customers, tickets or
        people.
      </p>
      {error && (
        <p className="pricing-error" role="alert">
          {error}
        </p>
      )}
      {unreadable && <p>{cannotOpen("These cases")}</p>}
      {!state && !error && !unreadable && (
        <p className="pricing-meta">Loading cases…</p>
      )}
      <p className="pricing-meta" role="status" aria-live="polite">
        {announced}
      </p>
      {state && (
        <>
          <div className="pricing-case-list">
            {cases.map((item, index) => (
              <TypeCaseRow
                key={index}
                item={item}
                index={index}
                type={type}
                disabled={!editable}
                canRemove={editable && cases.length > MIN_CASES}
                onChange={(next) => edit(index, next)}
                onRemove={() => change(cases.filter((_, i) => i !== index))}
                refusals={placed}
              />
            ))}
          </div>
          {canAuthor && (
            <div className="pricing-actions">
              <Button
                type="button"
                variant="outline"
                disabled={!editable || cases.length >= MAX_CASES}
                onClick={() => change([...cases, newCase(type.form, cases)])}
              >
                <Plus aria-hidden /> Add case
              </Button>
              <Button type="button" disabled={!editable} onClick={run}>
                <Play aria-hidden /> {busy === "run" ? "Running cases…" : "Run cases"}
              </Button>
            </div>
          )}
          {dirty && (
            <p className="pricing-meta">
              Cases changed. Run them again to update results.
            </p>
          )}
          {state.run && !dirty && (
            <TypeCaseResults run={state.run} observed={type.observed} />
          )}
          <SummaryView summary={state.summary} />
          {state.confirmation && !dirty && !view.canConfirm ? (
            <p className="pricing-meta">
              Summary confirmed by {state.confirmation.confirmed_by} at{" "}
              {state.confirmation.confirmed_at}.
            </p>
          ) : (
            canAuthor && (
              <Button
                type="button"
                variant="outline"
                disabled={!!busy || !view.canConfirm}
                onClick={confirm}
              >
                I have read the summary and it does what I meant
              </Button>
            )
          )}
          <Blockers items={view.blockers} />
          {canPublish && (
            <Button
              type="button"
              disabled={!!busy || !view.canSubmit}
              onClick={submit}
            >
              {busy === "submit" ? "Submitting…" : "Submit for activation"}
            </Button>
          )}
          {submitted && (
            <p className="pricing-ready" role="status">
              {submitted}
            </p>
          )}
        </>
      )}
    </section>
  );
}
