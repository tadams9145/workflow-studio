import { useCallback, useEffect, useRef, useState } from "react";
import { CircleCheck, CircleX, Play, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Choice, Field } from "@/components/ui/field";
import { CompareWithActive } from "./CompareWithActive";
import { RehearsalRequest, TraceCaseButtons } from "./TypeTrace";
import { pricingPipeline, type BuilderTrace } from "./type-trace";
import { Blockers, SummaryView } from "./PricingCases";
import {
  actionWords,
  caseMode,
  caseProblems,
  caseStateView,
  casesBody,
  confirmCases,
  formValue,
  MAX_CASES,
  MIN_CASES,
  newCase,
  outcomeWords,
  PanelChanges,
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
import {
  CASE_RUN_UNKNOWN, CASES_STILL_RUNNING, caseRunUnknown, matchesNewCaseRun,
  observeCaseRun, savedCaseRun,
} from "./case-run";
import { cannotOpen, readRefused, refusal } from "./type-refusals";
import { SendStopped, type SignIn } from "./held-work";
import {
  beginCaseRun,
  carryCaseEdits,
  caseEditGeneration,
  HeldWork,
  holdCaseEdits,
  holdUncertainCaseRun,
  releaseCaseEdits,
  useRunning,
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
            {field.name === "request_id" && pricingPipeline(type.definition) ? (
              <RehearsalRequest
                id={`${id}-form-${field.name}`}
                type={type}
                value={formValue(item, field)}
                disabled={disabled}
                onChange={(value) => onChange(setFormValue(item, field, value))}
              />
            ) : (
              <FormInput
                id={`${id}-form-${field.name}`}
                field={field}
                value={formValue(item, field)}
                disabled={disabled}
                onChange={(value) => onChange(setFormValue(item, field, value))}
              />
            )}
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
  onTrace,
  api,
  workflowId,
  revision,
  type,
  canAuthor,
  canPublish,
  onSubmit,
  held,
  signIn,
}: {
  onTrace?: (trace: BuilderTrace | null) => void;
  api: TypesApi;
  /** Begins a chain of requests bound to the sign-in it began in. */
  signIn?: () => SignIn<TypesApi>;
  workflowId: string;
  revision: number;
  type: WorkflowType;
  canAuthor: boolean;
  canPublish: boolean;
  /**
   * Submits this revision for activation with the given request function, which belongs to the
   * sign-in the action began in, and answers with the version it became.
   */
  onSubmit: (api: TypesApi) => Promise<{ version: number }>;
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
  const [readFailed, setReadFailed] = useState(false);
  const [caseNotice, setCaseNotice] = useState("");
  const [submitted, setSubmitted] = useState("");
  // The server's refusal of a missing expectation, placed beside each empty field.
  const [placed, setPlaced] = useState<Map<string, string>>(new Map());
  // Announced when results or a confirmation arrive.
  const [announced, setAnnounced] = useState("");
  // Every answer is applied only if nothing on this panel changed since its request began.
  const [changes] = useState(() => new PanelChanges());
  // Each chain of requests is bound to the sign-in it began in.
  const bind = useCallback(
    () => (signIn ? signIn() : { api, holds: () => true }),
    [signIn, api],
  );

  const accept = useCallback(
    (next: TypeCaseState) => {
      setState(next);
      setCases(next.cases);
      setDirty(false);
      setCaseNotice("");
    },
    [],
  );
  /**
   * What this panel showed may no longer be what the Studio holds, and it could not be read
   * again. None of it is offered, so nothing older can be restored, edited or run; edits still
   * held come back with the next read that answers.
   */
  const forget = useCallback(() => {
    setState(null);
    setCases([]);
    setDirty(false);
    setPlaced(new Map());
  }, []);
  // True while this panel is on screen: an action that outlives it reads nothing more.
  const mounted = useRef(true);
  useEffect(() => {
    mounted.current = true;
    return () => {
      mounted.current = false;
    };
  }, []);
  // Without a place to hold edits across views, there is nothing to watch.
  const [none] = useState(() => new HeldWork().slot<HeldCaseEdits<TypeCase>>("", "cases"));
  // Rehearsals of this workflow in flight, from this panel or from one closed since. One runs
  // at a time: while another panel's is in flight, this one runs, edits and discards nothing.
  const slot = held ?? none;
  const currentSlot = useRef(slot);
  currentSlot.current = slot;
  const running = useRunning(slot);
  // From the moment that rehearsal answers until the read it starts here has answered, too.
  const [rereading, setRereading] = useState(false);
  const elsewhere = (running > 0 && busy !== "run") || rereading;

  /**
   * Reads this revision's cases. The read belongs to this panel and this revision only. A panel
   * is made afresh for each revision, and a late answer to a closed panel changes nothing.
   */
  const read = useCallback((discard = false) => {
    const chain = bind();
    const slot = currentSlot.current;
    const generation = caseEditGeneration(slot);
    const fresh = changes.begin();
    const live = () => mounted.current && fresh() && chain.holds();
    setRereading(true);
    setReadFailed(false);
    setUnreadable(false);
    setError("");
    return readCases(chain.api, workflowId, revision)
      .then((next) => {
        if (!live()) return;
        if (next.workflow_id !== workflowId || next.revision !== revision)
          throw new Error("Studio returned cases for a different draft.");
        const held = slot.get();
        const pending = held?.revision === revision ? held.uncertainRun : undefined;
        const recovered = pending && matchesNewCaseRun(
          pending.before, next.run, pending.submitted, casesBody(revision, next.cases, type.form),
        );
        if ((discard || recovered) && releaseCaseEdits(slot, generation, revision)) {
          accept(next);
          setPlaced(new Map());
          if (next.run) setAnnounced(runAnnouncement(next.run));
          return;
        }
        // Edits made before the person left this view come back, still to be run; edits made
        // to an earlier revision, before the draft was saved again, are carried to this one.
        const kept = carryCaseEdits(slot, revision);
        if (kept) {
          setState(next);
          setCases(kept);
          setDirty(true);
          setCaseNotice(pending ? CASE_RUN_UNKNOWN : "");
        } else accept(next);
      })
      .catch((failure: unknown) => {
        if (!live() || failure instanceof SendStopped) return;
        // A rehearsal begun on a panel since closed may have saved over what this one showed.
        forget();
        if (readRefused(failure)) setUnreadable(true);
        else {
          setReadFailed(true);
          setError(refusal(failure).message);
        }
      })
      .finally(() => {
        if (live()) setRereading(false);
      });
  }, [bind, workflowId, revision, accept, changes, forget, type.form]);

  useEffect(() => {
    setState(null);
    setError("");
    void read();
  }, [read]);

  // A rehearsal another panel started has answered, either way: what it left is read and shown.
  const watched = useRef(false);
  useEffect(() => {
    if (running > 0 && busy !== "run") watched.current = true;
    else if (running === 0 && watched.current) {
      watched.current = false;
      // Nothing is offered until that read has answered, either way.
      void read();
    }
  }, [busy, running, read]);

  /**
   * Runs one action with a chain of requests bound to the sign-in it began in. Once that sign-in
   * ends, the action sends nothing more and changes nothing on this panel.
   */
  const act = async (
    kind: "run" | "confirm" | "submit",
    work: (chain: SignIn<TypesApi>, live: () => boolean) => Promise<void>,
  ) => {
    const chain = bind();
    const fresh = changes.begin();
    const live = () => mounted.current && fresh() && chain.holds();
    setBusy(kind);
    setError("");
    setSubmitted("");
    try {
      await work(chain, live);
    } catch (failure) {
      if (live() && !(failure instanceof SendStopped)) setError(refusal(failure).message);
    } finally {
      // This action's own mark is cleared while its sign-in holds, whatever changed since.
      if (mounted.current && chain.holds()) setBusy("");
    }
  };

  const run = () =>
    act("run", async (chain, live) => {
      const problems = caseProblems(cases);
      if (problems.length) throw new Error(problems.join(" "));
      // The edits this rehearsal runs; later edits, made meanwhile, are kept.
      const previous = caseEditGeneration(slot);
      const generation = beginCaseRun(slot, revision, cases);
      const before = savedCaseRun(state?.run ?? null);
      const submittedCases = casesBody(revision, cases, type.form);
      setCaseNotice("");
      let next: TypeCaseState;
      try {
        // Counted as in flight until answered, so no identity switch begins meanwhile.
        next = await slot.during(
          observeCaseRun(
            runCases(chain.api, workflowId, revision, cases, type.form),
            () => { if (live()) setCaseNotice(CASES_STILL_RUNNING); },
          ).then((answer) => {
            if (answer.workflow_id !== workflowId || answer.revision !== revision || !answer.run)
              throw new Error("Studio returned cases for a different draft or no result.");
            return answer;
          }).catch((failure: unknown) => {
            if (!(failure instanceof SendStopped) && caseRunUnknown(failure))
              holdUncertainCaseRun(slot, generation, before, submittedCases);
            throw failure;
          }),
        );
      } catch (failure) {
        const told = refusal(failure);
        const unknown = !(failure instanceof SendStopped) && caseRunUnknown(failure);
        if (!unknown && previous === undefined) releaseCaseEdits(slot, generation, revision);
        if (live()) {
          setPlaced(expectationRefusals(told.code, told.message, cases, type.observed));
          if (unknown) {
            setDirty(true);
            setCaseNotice(CASE_RUN_UNKNOWN);
            return;
          }
          setCaseNotice(slot.get()?.uncertainRun ? CASE_RUN_UNKNOWN : "");
          if (reloadsCases(told.code)) {
            const now = await readCases(chain.api, workflowId, revision);
            if (live()) {
              if (previous !== undefined) setState(now);
              else accept(now);
            }
          }
        }
        throw failure;
      }
      if (caseEditGeneration(slot) !== generation) return;
      releaseCaseEdits(slot, generation, revision);
      if (!live()) return;
      setPlaced(new Map());
      accept(next);
      if (next.run) setAnnounced(runAnnouncement(next.run));
    });
  const confirm = () =>
    act("confirm", async (chain, live) => {
      if (!state?.run) return;
      try {
        // Counted as in flight until answered, so no identity switch begins meanwhile.
        const confirming = confirmCases(chain.api, workflowId, state);
        const next = await (held ? held.acting(confirming) : confirming);
        if (!live()) return;
        accept(next);
        setAnnounced(CONFIRMED_ANNOUNCEMENT);
      } catch (failure) {
        // The results or summary changed elsewhere: show what is now held, to confirm afresh.
        if (live() && reloadsCases(refusal(failure).code)) {
          const reread = await readCases(chain.api, workflowId, revision);
          if (live()) accept(reread);
        }
        throw failure;
      }
    });
  const submit = () =>
    act("submit", async (chain, live) => {
      try {
        // Counted as in flight until answered, so no identity switch begins meanwhile.
        const submitting = onSubmit(chain.api);
        const release = await (held ? held.acting(submitting) : submitting);
        if (live()) setSubmitted(`Version ${release.version} submitted for activation.`);
      } catch (failure) {
        // Something changed elsewhere: read the server's state again, then say why.
        if (live() && reloadsCases(refusal(failure).code)) {
          const reread = await readCases(chain.api, workflowId, revision);
          if (live()) accept(reread);
        }
        throw failure;
      }
      if (!live()) return;
      const reread = await readCases(chain.api, workflowId, revision);
      if (live()) accept(reread);
    });

  /** Sets aside the unrun edits and shows the cases as the server holds them. */
  const discard = () => {
    if (slot.get()?.uncertainRun) {
      void read(true);
      return;
    }
    changes.change();
    releaseCaseEdits(slot, caseEditGeneration(slot), revision);
    setPlaced(new Map());
    setError("");
    if (state) accept(state);
  };

  /** Changes the cases on screen; until they are run they are kept for this revision. */
  const change = (next: TypeCase[]) => {
    changes.change();
    setPlaced(new Map());
    setCases(next);
    setDirty(true);
    setCaseNotice("");
    holdCaseEdits(slot, revision, next);
  };
  const edit = (index: number, next: TypeCase) =>
    change(cases.map((item, i) => (i === index ? next : item)));
  const editable = canAuthor && !busy && !elsewhere;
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
      {readFailed && (
        <Button type="button" variant="outline" onClick={() => void read()}>
          Retry loading cases
        </Button>
      )}
      {!state && !error && !unreadable && (
        <p className="pricing-meta">Loading cases…</p>
      )}
      <p className="pricing-meta" role="status" aria-live="polite">
        {caseNotice || announced}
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
                <Play aria-hidden /> {busy === "run" || elsewhere ? "Running cases…" : "Run cases"}
              </Button>
            </div>
          )}
          {canAuthor && (
            <CompareWithActive
              key={JSON.stringify(cases)}
              workflowId={workflowId}
              {...casesBody(revision, cases, type.form)}
              bind={bind}
              disabled={!editable}
              onTrace={onTrace}
            />
          )}
          {dirty && (
            <p className="pricing-meta">
              Cases changed. Run them again to update results.
            </p>
          )}
          {caseNotice === CASE_RUN_UNKNOWN && (
            <Button type="button" variant="outline" disabled={!!busy || elsewhere} onClick={() => void read()}>
              Check saved results
            </Button>
          )}
          {dirty && canAuthor && (
            <Button type="button" variant="outline" disabled={!editable} onClick={discard}>
              Discard case changes
            </Button>
          )}
          {state.run && !dirty && (
            <TypeCaseResults run={state.run} observed={type.observed} />
          )}
          {onTrace && state.workflow_id === workflowId && state.revision === revision &&
            state.run && !dirty && !elsewhere && busy !== "run" && !readFailed && !unreadable && (
              <TraceCaseButtons
                run={state.run}
                workflowId={workflowId}
                revision={revision}
                onTrace={onTrace}
              />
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
                disabled={!!busy || elsewhere || !view.canConfirm}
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
              disabled={!!busy || elsewhere || !view.canSubmit}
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
