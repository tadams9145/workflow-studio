import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  caseProgress,
  confirmationKey,
  recordedVersion,
  submissionCheck,
  type CaseProgress,
  type Recorded,
} from "./release-steps";
import { CircleCheck, CircleX, Play, Plus, Trash2 } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Choice, Field } from "@/components/ui/field";
import {
  CASE_RUN_UNKNOWN, CASES_STILL_RUNNING, caseRunUnknown, matchesNewCaseRun,
  observeCaseRun, savedCaseRun,
} from "./case-run";
import {
  beginCaseRun, carryCaseEdits, caseEditGeneration, HeldWork, holdCaseEdits, holdUncertainCaseRun, releaseCaseEdits,
  SendStopped, useRunning, type HeldCaseEdits, type HeldSlot, type SignIn,
} from "./held-work";
import { requestedPrice } from "./pricing-request";
import { CompareWithActive } from "./VersionChanges";
import { PanelChanges } from "./type-cases";
import { cannotOpen, readRefused, refusal } from "./type-refusals";
import "./pricing-cases.css";

export type Api = <T>(
  path: string,
  method?: string,
  body?: unknown,
) => Promise<T>;
export type Action = "approve" | "reject";
export type Route = "route" | "return";
export type Outcome = "approved" | "returned";
type Json = Record<string, unknown>;

export interface PricingCase {
  name: string;
  inputs: Json;
  action: Action;
  expected_route: Route;
  expected_outcome: Outcome;
}
export interface CaseResult {
  name: string;
  passed: boolean;
  action: Action;
  expected_route: Route;
  expected_outcome: Outcome;
  actual_route: Route | null;
  actual_outcome: Outcome | null;
  status: string;
  failures: string[];
  /** The steps the server recorded for this case, in order. */
  steps?: { node_id: string; status: string }[];
}
export interface CaseRun {
  mode: string;
  revision: number;
  results: CaseResult[];
  results_digest: string;
  ran_by: string;
  ran_at: string;
}
export interface Confirmation {
  revision: number;
  results_digest: string;
  summary_digest: string;
  confirmed_by: string;
  confirmed_at: string;
}
export interface PricingSummary {
  name: string;
  description: string;
  reads: string[];
  ai_drafts: string[];
  rules: string[];
  decides: string[];
  saves: string[];
  access: string[];
  blocks: { label: string; kind: string; settings: string[] }[];
  connections: string[];
  digest: string;
}
export interface CaseState {
  workflow_id: string;
  revision: number;
  cases: PricingCase[];
  edited_by: string | null;
  edited_at: string | null;
  run: CaseRun | null;
  confirmation: Confirmation | null;
  summary: PricingSummary;
  /** Server readiness for the S3 threshold: at least three passing, both outcomes passing. */
  can_confirm: boolean;
  ready: boolean;
  blockers: string[];
}

/** An editable row with its saved request, when it has one. */
export interface CaseForm {
  name: string;
  requested: string;
  opa_status: "none" | "in_flight";
  action: Action;
  expected_route: Route;
  expected_outcome: Outcome;
  inputs: Json | null;
}

export const MIN_CASES = 3;
export const MAX_CASES = 12;
const NAME = /^[a-z][a-z0-9_.-]{0,63}$/;

export function caseForm(item: PricingCase): CaseForm {
  const dossier = (item.inputs.dossier ?? {}) as Json;
  const change = ((dossier.changes as Json[] | undefined) ?? [])[0] ?? {};
  return {
    name: item.name,
    requested: String(change.requested ?? "120.00"),
    opa_status: dossier.opa_status === "in_flight" ? "in_flight" : "none",
    action: item.action,
    expected_route: item.expected_route,
    expected_outcome: item.expected_outcome,
    inputs: item.inputs,
  };
}

/** Reuse the saved request while its editable values still represent that request. */
export function savedPricingInputs(form: CaseForm): Json | null {
  if (!form.inputs) return null;
  const original = caseForm({ ...form, inputs: form.inputs });
  return requestedPrice(form.requested) === requestedPrice(original.requested) &&
    form.opa_status === original.opa_status ? form.inputs : null;
}

export function formProblems(forms: CaseForm[]): string[] {
  const problems: string[] = [];
  if (forms.length < MIN_CASES || forms.length > MAX_CASES)
    problems.push(`Write between ${MIN_CASES} and ${MAX_CASES} cases.`);
  const names = new Set<string>();
  forms.forEach((form, index) => {
    const label = form.name || `Case ${index + 1}`;
    if (!NAME.test(form.name))
      problems.push(
        `${label}: use lower-case letters, digits, dots or dashes for the name.`,
      );
    if (names.has(form.name))
      problems.push(`${label}: give every case its own name.`);
    names.add(form.name);
    if (!requestedPrice(form.requested))
      problems.push(`${label}: enter the requested price like 120.00.`);
  });
  return problems;
}

/** The Submit button follows the server's rule and never runs ahead of unsaved edits. */
export function submitAllowed(
  state: CaseState | null,
  dirty: boolean,
): boolean {
  return !!state && state.ready && state.blockers.length === 0 && !dirty;
}

export function confirmAllowed(
  state: CaseState | null,
  dirty: boolean,
): boolean {
  const run = state?.run;
  return (
    !!run &&
    !dirty &&
    state?.can_confirm === true &&
    state.confirmation?.results_digest !== run.results_digest
  );
}

const outcomeLabel: Record<Outcome, string> = {
  approved: "Approved",
  returned: "Returned",
};
const routeLabel: Record<Route, string> = {
  route: "Send to review",
  return: "Return",
};
const actionLabel: Record<Action, string> = {
  approve: "Approve",
  reject: "Return",
};

export function CaseResults({
  run,
  path,
}: {
  run: CaseRun;
  /** Where a canvas can draw a case's path: which case is shown, and how to change it. */
  path?: {
    shown: string | null;
    onShow: (result: CaseResult | null) => void;
  };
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
            <th scope="col">Rules chose</th>
            <th scope="col">Outcome</th>
            <th scope="col">Result</th>
            {path && <th scope="col">On the canvas</th>}
          </tr>
        </thead>
        <tbody>
          {run.results.map((r) => (
            <tr key={r.name} data-passed={r.passed}>
              <th scope="row">{r.name}</th>
              <td>{actionLabel[r.action]}</td>
              <td>
                {r.actual_route ? routeLabel[r.actual_route] : "None"} (expected{" "}
                {routeLabel[r.expected_route]})
              </td>
              <td>
                {r.actual_outcome ? outcomeLabel[r.actual_outcome] : r.status}{" "}
                (expected {outcomeLabel[r.expected_outcome]})
              </td>
              <td>
                {r.passed ? (
                  <span className="pricing-pass">
                    <CircleCheck aria-hidden /> Passed
                  </span>
                ) : (
                  <span className="pricing-fail">
                    <CircleX aria-hidden /> Failed
                    <ul>
                      {r.failures.map((why) => (
                        <li key={why}>{why}</li>
                      ))}
                    </ul>
                  </span>
                )}
              </td>
              {path && (
                <td>
                  {r.steps?.length ? (
                    <Button
                      type="button"
                      variant="outline"
                      size="sm"
                      aria-pressed={path.shown === r.name}
                      aria-label={`Show the path of ${r.name}`}
                      onClick={() =>
                        path.onShow(path.shown === r.name ? null : r)
                      }
                    >
                      Show path
                    </Button>
                  ) : (
                    "No steps recorded"
                  )}
                </td>
              )}
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const sections: [keyof PricingSummary, string][] = [
  ["reads", "What it reads"],
  ["ai_drafts", "What AI drafts"],
  ["rules", "Which rules apply"],
  ["decides", "Who decides"],
  ["saves", "What is saved"],
  ["access", "Access it needs"],
  ["connections", "How the blocks connect"],
];

export function SummaryView({
  summary,
  id,
}: {
  summary: PricingSummary;
  /** Given where something on the page moves focus to the summary. */
  id?: string;
}) {
  return (
    <div
      className="pricing-summary"
      role="region"
      aria-label="Plain-language summary"
      id={id}
      tabIndex={id ? -1 : undefined}
    >
      <h4>{summary.name}</h4>
      {summary.description && <p>{summary.description}</p>}
      {sections.map(([key, title]) => (
        <section key={key}>
          <h5>{title}</h5>
          <ul>
            {(summary[key] as string[]).map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </section>
      ))}
      <section>
        <h5>Every block and setting</h5>
        {summary.blocks.map((block, index) => (
          <details key={`${index}:${block.label}`} open>
            <summary>{block.label}</summary>
            <ul>
              {block.settings.map((line) => (
                <li key={line}>{line}</li>
              ))}
            </ul>
          </details>
        ))}
      </section>
      <p className="pricing-meta">
        Written by code from the workflow definition. No model wrote it.
      </p>
    </div>
  );
}

export function Blockers({
  items,
  readiness = "Ready to submit for activation.",
}: {
  items: string[];
  readiness?: string;
}) {
  if (!items.length) return <p className="pricing-ready">{readiness}</p>;
  return (
    <ul className="pricing-blockers" aria-label="Before you can submit">
      {items.map((item) => (
        <li key={item}>{item}</li>
      ))}
    </ul>
  );
}

function CaseFormRow({
  form,
  index,
  disabled,
  canRemove,
  onChange,
  onRemove,
}: {
  form: CaseForm;
  index: number;
  disabled: boolean;
  canRemove: boolean;
  onChange: (next: CaseForm) => void;
  onRemove: () => void;
}) {
  const id = `pricing-case-${index}`;
  const request = (patch: Partial<CaseForm>) =>
    onChange({ ...form, ...patch });
  return (
    <fieldset className="pricing-case" disabled={disabled}>
      <legend>Case {index + 1}</legend>
      <Field label="Name" htmlFor={`${id}-name`}>
        <Input
          id={`${id}-name`}
          value={form.name}
          onChange={(e) => onChange({ ...form, name: e.target.value })}
        />
      </Field>
      <Field
        label="Requested price"
        htmlFor={`${id}-price`}
        hint="Made-up value, like 120.00"
      >
        <Input
          id={`${id}-price`}
          inputMode="decimal"
          value={form.requested}
          onChange={(e) => request({ requested: e.target.value })}
        />
      </Field>
      <Field label="Price agreement change in flight">
        <Choice
          label="Price agreement change in flight"
          value={form.opa_status}
          disabled={disabled}
          onChange={(v) =>
            request({ opa_status: v === "in_flight" ? "in_flight" : "none" })
          }
          items={[
            { value: "none", label: "No" },
            { value: "in_flight", label: "Yes" },
          ]}
        />
      </Field>
      <Field label="Reviewer's action">
        <Choice
          label="Reviewer's action"
          value={form.action}
          disabled={disabled}
          onChange={(v) =>
            onChange({ ...form, action: v === "reject" ? "reject" : "approve" })
          }
          items={[
            { value: "approve", label: actionLabel.approve },
            { value: "reject", label: actionLabel.reject },
          ]}
        />
      </Field>
      <Field label="Expected route">
        <Choice
          label="Expected route"
          value={form.expected_route}
          disabled={disabled}
          onChange={(v) =>
            onChange({
              ...form,
              expected_route: v === "return" ? "return" : "route",
            })
          }
          items={[
            { value: "route", label: routeLabel.route },
            { value: "return", label: routeLabel.return },
          ]}
        />
      </Field>
      <Field label="Expected outcome">
        <Choice
          label="Expected outcome"
          value={form.expected_outcome}
          disabled={disabled}
          onChange={(v) =>
            onChange({
              ...form,
              expected_outcome: v === "returned" ? "returned" : "approved",
            })
          }
          items={[
            { value: "approved", label: outcomeLabel.approved },
            { value: "returned", label: outcomeLabel.returned },
          ]}
        />
      </Field>
      {canRemove && (
        <Button type="button" variant="ghost" size="sm" onClick={onRemove}>
          <Trash2 aria-hidden /> Remove case
        </Button>
      )}
    </fieldset>
  );
}

/**
 * Example cases, the plain-language summary and Submit for activation for one draft revision.
 * The server decides pass, readiness and confirmation; this panel only shows its answer.
 */
export function PricingCases({
  api,
  signIn,
  held,
  workflowId,
  revision,
  canAuthor,
  canPublish,
  onSubmit,
  shownPath,
  onShowPath,
  onHighlight,
  onProgress,
  recorded = "none",
}: {
  api: Api;
  signIn?: () => SignIn<Api>;
  held?: HeldSlot<HeldCaseEdits<CaseForm>>;
  workflowId: string;
  revision: number;
  canAuthor: boolean;
  canPublish: boolean;
  onSubmit: (api: Api) => Promise<{ version: number }>;
  /** The case whose path the canvas is drawing, and how to change it. */
  shownPath?: string | null;
  onShowPath?: (result: CaseResult | null) => void;
  onHighlight?: (role: string | null) => void;
  /**
   * Told where the cases stand each time that changes: null while they are being read,
   * "unread" when they cannot be shown.
   */
  onProgress?: (progress: CaseProgress | "unread" | null) => void;
  /**
   * The workflow's newest version as the server recorded it. Left out where the panel is
   * not told: it then says nothing about earlier submissions, as before.
   */
  recorded?: Recorded;
}) {
  const [state, setState] = useState<CaseState | null>(null);
  // A drawn path belongs to one run of the cases: a new run clears whichever was shown.
  // A run read back from the server is new when its time or its digest differs. A run
  // started from this panel also clears the path itself, because running the same cases
  // again gives the same digest and can finish within the same second.
  const showPath = useRef(onShowPath);
  showPath.current = onShowPath;
  const shown = useRef(shownPath);
  shown.current = shownPath;
  // A run takes the keyboard away twice over: Run cases is disabled while it runs, and
  // taking a drawing away removes its note. Whichever of them held the keyboard is kept
  // here, and when the panel is free again the keyboard goes back to Run cases.
  const runButton = useRef<HTMLButtonElement>(null);
  const heldFocus = useRef<Element | null>(null);
  const clearPath = useCallback(() => {
    const active = document.activeElement;
    if (shown.current && active && active !== document.body) heldFocus.current = active;
    showPath.current?.(null);
  }, []);
  const ranRun = savedCaseRun(state?.run ?? null);
  useEffect(() => {
    clearPath();
  }, [clearPath, ranRun]);
  const [forms, setForms] = useState<CaseForm[]>([]);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState<"" | "run" | "confirm" | "submit">("");
  const [error, setError] = useState("");
  const [submitted, setSubmitted] = useState<number | null>(null);
  const [caseNotice, setCaseNotice] = useState("");
  const [reading, setReading] = useState(false);
  const [readFailed, setReadFailed] = useState(false);
  const [unreadable, setUnreadable] = useState(false);
  const [changes] = useState(() => new PanelChanges());
  const [own] = useState(() => new HeldWork().slot<HeldCaseEdits<CaseForm>>("", "cases"));
  const slot = held ?? own;
  const currentSlot = useRef(slot);
  currentSlot.current = slot;
  const running = useRunning(slot);
  const watched = useRef(false);
  const mounted = useRef(false);
  const base = `/workflows/${encodeURIComponent(workflowId)}/pricing-cases`;
  const bind = useCallback(() => signIn ? signIn() : { api, holds: () => true }, [api, signIn]);
  const readState = useCallback(async (send: Api) => {
    const next = await send<CaseState>(`${base}?revision=${revision}`);
    if (next.workflow_id !== workflowId || next.revision !== revision)
      throw new Error("Studio returned cases for a different draft.");
    return next;
  }, [base, revision, workflowId]);

  const accept = useCallback((next: CaseState) => {
    setState(next);
    setForms(next.cases.map(caseForm));
    setDirty(false);
    setCaseNotice("");
  }, []);

  const read = useCallback(async (discard = false) => {
    const chain = bind();
    const slot = currentSlot.current;
    const generation = caseEditGeneration(slot);
    const fresh = changes.begin();
    const live = () => mounted.current && fresh() && chain.holds();
    setReading(true);
    setError("");
    setReadFailed(false);
    setUnreadable(false);
    try {
      const next = await readState(chain.api);
      if (!live()) return;
      const held = slot.get();
      const pending = held?.revision === revision ? held.uncertainRun : undefined;
      const recovered = pending && matchesNewCaseRun(pending.before, next.run, pending.submitted, next.cases);
      if ((discard || recovered) && releaseCaseEdits(slot, generation, revision)) {
        accept(next);
        return;
      }
      const kept = carryCaseEdits(slot, revision);
      if (kept) {
        setState(next);
        setForms(kept);
        setDirty(true);
        setCaseNotice(pending ? CASE_RUN_UNKNOWN : "");
      } else accept(next);
    } catch (failure) {
      if (!live() || failure instanceof SendStopped) return;
      setState(null);
      if (readRefused(failure)) setUnreadable(true);
      else {
        setReadFailed(true);
        setError(refusal(failure).message);
      }
    } finally {
      if (live()) setReading(false);
    }
  }, [accept, bind, changes, readState, revision]);

  useEffect(() => {
    mounted.current = true;
    setState(null);
    void read();
    return () => {
      mounted.current = false;
      changes.change();
    };
  }, [changes, read]);

  useEffect(() => {
    if (running && busy !== "run") watched.current = true;
    else if (!running && watched.current) {
      watched.current = false;
      void read();
    }
  }, [busy, read, running]);

  const act = async (
    kind: "run" | "confirm" | "submit",
    work: (chain: SignIn<Api>, live: () => boolean) => Promise<void>,
  ) => {
    const chain = bind();
    const fresh = changes.begin();
    const live = () => mounted.current && fresh() && chain.holds();
    setBusy(kind);
    setError("");
    setSubmitted(null);
    try {
      await work(chain, live);
    } catch (e) {
      if (live() && !(e instanceof SendStopped)) setError(refusal(e).message);
    } finally {
      if (mounted.current && chain.holds()) setBusy("");
    }
  };

  const run = () => {
    if (document.activeElement === runButton.current)
      heldFocus.current = runButton.current;
    return act("run", async (chain, live) => {
      const problems = formProblems(forms);
      if (problems.length) throw new Error(problems.join(" "));
      const previous = caseEditGeneration(slot);
      const generation = beginCaseRun(slot, revision, forms);
      const before = savedCaseRun(state?.run ?? null);
      setCaseNotice("");
      await slot.during((async () => {
        const cases: PricingCase[] = [];
        let dispatched = false;
        try {
          for (const form of forms) {
            if (!live()) throw new SendStopped();
            const inputs = savedPricingInputs(form) ?? await chain.api<Json>(
              "/pricing-review/example-input", "POST",
              { requested: requestedPrice(form.requested), opa_status: form.opa_status },
            );
            cases.push({
              name: form.name, inputs, action: form.action,
              expected_route: form.expected_route, expected_outcome: form.expected_outcome,
            });
          }
          if (!live()) throw new SendStopped();
          dispatched = true;
          const next = await observeCaseRun(
            chain.api<CaseState>(`${base}/test`, "POST", { revision, cases }),
            () => { if (live()) setCaseNotice(CASES_STILL_RUNNING); },
          );
          if (next.workflow_id !== workflowId || next.revision !== revision || !next.run)
            throw new Error("Studio returned cases for a different draft or no result.");
          if (generation !== caseEditGeneration(slot)) return;
          releaseCaseEdits(slot, generation, revision);
          if (live()) {
            accept(next);
            clearPath();
          }
        } catch (failure) {
          if (dispatched && !(failure instanceof SendStopped) && caseRunUnknown(failure)) {
            holdUncertainCaseRun(slot, generation, before, cases);
            if (live()) {
              setDirty(true);
              setCaseNotice(CASE_RUN_UNKNOWN);
            }
            return;
          }
          if (previous === undefined) releaseCaseEdits(slot, generation, revision);
          if (live()) {
            setCaseNotice(slot.get()?.uncertainRun ? CASE_RUN_UNKNOWN : "");
            if (refusal(failure).code === "pricing_results_changed") {
              const next = await readState(chain.api);
              if (live()) {
                if (previous !== undefined) setState(next);
                else accept(next);
              }
            }
          }
          throw failure;
        }
      })());
    });
  };

  const confirm = () =>
    act("confirm", async (chain, live) => {
      if (!state?.run) return;
      const next = await slot.acting(
        chain.api<CaseState>(`${base}/confirm`, "POST", {
          revision,
          results_digest: state.run.results_digest,
          summary_digest: state.summary.digest,
        }),
      );
      if (live()) accept(next);
    });

  const submit = () =>
    act("submit", async (chain, live) => {
      const release = await slot.acting(onSubmit(chain.api));
      if (!live()) return;
      setSubmitted(release.version);
      const next = await readState(chain.api);
      if (live()) accept(next);
    });

  const edit = (next: CaseForm[]) => {
    changes.change();
    setForms(next);
    setDirty(true);
    setCaseNotice("");
    holdCaseEdits(slot, revision, next);
  };
  const locked = !!busy || reading || running > 0;
  const editable = canAuthor && !locked;
  const report = useRef(onProgress);
  report.current = onProgress;
  const unread = unreadable || readFailed;
  // The version this exact draft and confirmation were submitted as before this visit.
  const already =
    state?.confirmation && !dirty
      ? recordedVersion(recorded, {
          workflow: workflowId,
          revision,
          confirmation: confirmationKey(state.confirmation),
        })
      : null;
  const versions =
    recorded === "checking" || recorded === "unknown" ? recorded : "known";
  const readiness = state?.confirmation && !dirty ? submissionCheck(versions) : undefined;
  const progress = useMemo(
    () =>
      state
        ? caseProgress(state, dirty, submitted ?? already, versions)
        : unread
          ? "unread"
          : null,
    [state, dirty, submitted, already, versions, unread],
  );
  useEffect(() => {
    report.current?.(progress);
  }, [progress]);
  useEffect(() => () => report.current?.(null), []);
  useEffect(() => {
    const held = heldFocus.current;
    if (!held || locked) return;
    // A note that is about to go still holds the keyboard until its drawing is cleared.
    if (shownPath && held !== runButton.current) return;
    heldFocus.current = null;
    if (
      document.activeElement === document.body &&
      (held === runButton.current || !held.isConnected)
    )
      runButton.current?.focus();
  }, [locked, shownPath]);

  return (
    <section className="pricing-cases" aria-labelledby="pricing-cases-title">
      <h3 id="pricing-cases-title" tabIndex={-1}>
        Example cases
      </h3>
      <p className="pricing-notice" role="note">
        Cases must use made-up data. Never enter real customers, prices or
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
      {!state && !error && !unreadable && <p className="pricing-meta">Loading cases…</p>}
      {caseNotice && <p role="status">{caseNotice}</p>}
      {state && (
        <>
          <div className="pricing-case-list">
            {forms.map((form, index) => (
              <CaseFormRow
                key={index}
                form={form}
                index={index}
                disabled={!editable}
                canRemove={editable && forms.length > MIN_CASES}
                onChange={(next) => edit(forms.map((form, i) => i === index ? next : form))}
                onRemove={() => edit(forms.filter((_, i) => i !== index))}
              />
            ))}
          </div>
          {canAuthor && (
            <div className="pricing-actions">
              <Button
                type="button"
                variant="outline"
                disabled={!editable || forms.length >= MAX_CASES}
                onClick={() => {
                  const names = new Set(forms.map((form) => form.name));
                  let number = forms.length + 1;
                  while (names.has(`case-${number}`)) number += 1;
                  edit([
                    ...forms,
                    {
                      name: `case-${number}`,
                      requested: "120.00",
                      opa_status: "none",
                      action: "approve",
                      expected_route: "route",
                      expected_outcome: "approved",
                      inputs: null,
                    },
                  ]);
                }}
              >
                <Plus aria-hidden /> Add case
              </Button>
              <Button ref={runButton} type="button" disabled={!editable} onClick={run}>
                <Play aria-hidden />{" "}
                {busy === "run" || running > 0 ? "Running cases…" : "Run cases"}
              </Button>
            </div>
          )}
          {canAuthor && (
            <CompareWithActive
              key={JSON.stringify(forms)}
              workflowId={workflowId}
              revision={revision}
              bind={bind}
              onHighlight={onHighlight}
              disabled={!editable || !!formProblems(forms).length}
              cases={forms.map((form) => {
                const inputs = savedPricingInputs(form);
                return {
                  name: form.name,
                  action: form.action,
                  expected_outcome: form.expected_outcome,
                  expected: { route: form.expected_route },
                  ...(inputs
                    ? { inputs }
                    : { form: { requested: requestedPrice(form.requested) ?? "", opa_status: form.opa_status } }),
                };
              })}
            />
          )}
          {dirty && (
            <p className="pricing-meta">
              Cases changed. Run them again to update results.
            </p>
          )}
          {caseNotice === CASE_RUN_UNKNOWN && (
            <Button type="button" variant="outline" disabled={locked} onClick={() => void read()}>
              Check saved results
            </Button>
          )}
          {dirty && canAuthor && (
            <Button
              type="button"
              variant="outline"
              disabled={!editable}
              onClick={() => {
                if (slot.get()?.uncertainRun) {
                  void read(true);
                  return;
                }
                changes.change();
                releaseCaseEdits(slot, caseEditGeneration(slot), revision);
                setError("");
                accept(state);
              }}
            >
              Discard case changes
            </Button>
          )}
          {state.run && !dirty && (
            <CaseResults
              run={state.run}
              path={
                onShowPath
                  ? { shown: shownPath ?? null, onShow: onShowPath }
                  : undefined
              }
            />
          )}
          <SummaryView summary={state.summary} id="pricing-summary" />
          {state.confirmation && !dirty ? (
            <p className="pricing-meta">
              Summary confirmed by {state.confirmation.confirmed_by} at{" "}
              {state.confirmation.confirmed_at}.
            </p>
          ) : (
            canAuthor && (
              <Button
                type="button"
                variant="outline"
                disabled={locked || !confirmAllowed(state, dirty)}
                onClick={confirm}
              >
                I have read the summary and it does what I meant
              </Button>
            )
          )}
          {/* A draft found already submitted is not also called ready to submit. */}
          {((canAuthor && submitted === null && already === null) ||
            dirty ||
            state.blockers.length > 0) && (
            <Blockers
              items={dirty ? ["Run the changed cases."] : state.blockers}
              readiness={readiness ?? (canPublish ? undefined : "Ready for a person who may publish.")}
            />
          )}
          {canPublish && (
            <Button
              type="button"
              disabled={locked || !submitAllowed(state, dirty)}
              onClick={submit}
            >
              {busy === "submit" ? "Submitting…" : "Submit for activation"}
            </Button>
          )}
          {submitted !== null && (
            <p className="pricing-ready" role="status">
              {`Version ${submitted} submitted for activation.`}
            </p>
          )}
          {submitted === null && already !== null && (
            <p className="pricing-ready" data-already-submitted>
              {`Version ${already} was submitted for activation from this draft and these results.`}
            </p>
          )}
        </>
      )}
    </section>
  );
}
