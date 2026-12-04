import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Choice } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { requesterStatus, sinceOpened } from "./review-status";
import { useActiveVersion, useRequestProgress } from "./request-progress";
import { cannotOpen } from "./type-refusals";
import {
  createTypeIntent,
  formDefaults,
  requestActions,
  requestFailure,
  submitTypeIntent,
  valuesForNewRequest,
  valuesFromBody,
  type FormValues,
  type RequestFailure,
  type TypeIntent,
} from "./type-request";
import type { Run } from "./types";
import {
  attemptOpen,
  beginAttempt,
  HeldWork,
  settleAttempt,
  useHeld,
  type HeldAttempt,
  type HeldSlot,
} from "./held-work";
import type { TypesApi, WorkflowType } from "./workflow-types";

/** One send of a prepared typed request, held across views until its outcome is shown. */
export type HeldRequest = HeldAttempt<TypeIntent, Run, RequestFailure>;

const statusLabels: Record<Run["status"], string> = {
  queued: "Queued",
  running: "Running checks",
  recovering: "Recovering",
  awaiting_review: "Awaiting review",
  completed: "Completed",
  blocked: "Held",
  rejected: "Returned",
};

/**
 * The request form of a typed workflow, built from its type's form fields and sent to the
 * active version. It handles a retry, a lost acknowledgement and a version that is no longer
 * active as the pricing request form does, and follows the waiting review the same way.
 */
export function TypeRequester({
  api,
  workflowId,
  type,
  canSubmit,
  releaseChanges = 0,
  openRun,
  held,
}: {
  api: TypesApi;
  /** Where a request whose outcome is unknown is kept while the person is on another view. */
  held?: HeldSlot<HeldRequest>;
  workflowId: string;
  type: WorkflowType;
  canSubmit: boolean;
  /** How many times a version was suspended, restored or activated elsewhere on this screen. */
  releaseChanges?: number;
  openRun: (id: string) => void;
}) {
  const { label, noun } = type.definition;
  // Without a place to hold work across views, the form holds its sends for itself.
  const [own] = useState(() => new HeldWork().slot<HeldRequest>("", "request"));
  const slot = held ?? own;
  // The latest send, pending or with its outcome unknown, observed while the form is open.
  const attempt = useHeld(slot);
  const open = attemptOpen(attempt) ? attempt : undefined;
  const pending = open?.state === "pending";
  const [values, setValues] = useState<FormValues>(() =>
    attempt ? valuesFromBody(type.form, attempt.intent.body) : formDefaults(type.form),
  );
  // A prepared request that was refused, kept on screen until a new one is started.
  const [refusedIntent, setRefusedIntent] = useState<TypeIntent | null>(null);
  const intent = open?.intent ?? refusedIntent;
  const [run, setRun] = useState<Run | null>(null);
  // True while the active version is looked up for a new request, before it is sent.
  const [sending, setSending] = useState(false);
  const [localError, setError] = useState("");
  // How the last send was refused; while one is open its outcome is not known.
  const [refusedFailure, setFailed] = useState<RequestFailure | null>(null);
  const failed =
    open?.state === "unknown" ? requestFailure(undefined) : open ? null : refusedFailure;
  const error = open?.state === "unknown" ? open.message : open ? "" : localError;
  const [refresh, setRefresh] = useState(0);
  const submitting = useRef(false);
  // The submit button disappears once a request is answered; focus moves to its status.
  const statusHeading = useRef<HTMLHeadingElement>(null);
  const focusStatus = useRef(false);
  useEffect(() => {
    if (run && focusStatus.current) {
      focusStatus.current = false;
      statusHeading.current?.focus();
    }
  }, [run]);
  const { activeReleaseId, lookupError, setLookupError, lookUpActive } =
    useActiveVersion(
      api,
      workflowId,
      canSubmit,
      releaseChanges,
      refresh,
      `Unable to check the active ${noun} version.`,
    );
  const { review, reviewStatus, readError, refused, clear } = useRequestProgress(
    api,
    run?.id,
    refresh,
    setRun,
  );
  // A prepared request is shown exactly as it was sent.
  const shown = intent ? valuesFromBody(type.form, intent.body) : values;

  // An answer that arrives, here or while the form was closed, is shown once and then dropped.
  useEffect(() => {
    if (attempt?.state === "accepted") {
      slot.drop();
      setRefusedIntent(null);
      focusStatus.current = true;
      setRun(attempt.run);
    } else if (attempt?.state === "refused") {
      slot.drop();
      setError(attempt.message);
      setFailed(attempt.failure);
      setRefusedIntent(attempt.intent);
    }
  }, [attempt, slot]);

  const submit = async () => {
    if (submitting.current || pending || !canSubmit || run || (!intent && !activeReleaseId))
      return;
    // A refused request is never sent again under its key.
    if (requestActions(!!intent, failed).startNew) return;
    submitting.current = true;
    setSending(true);
    setError("");
    setFailed(null);
    // A retry sends the request as it was prepared, with its key. A new request is prepared
    // for the version that is active now; with none, nothing is sent.
    let current = intent;
    try {
      if (!current) {
        const active = await lookUpActive();
        if (!active) {
          setError(
            "The active version could not be checked, so nothing was submitted. Try again.",
          );
          return;
        }
        setLookupError("");
        if (!active.id) {
          setError("No version is active, so nothing was submitted.");
          return;
        }
        current = createTypeIntent(active.id, type.form, values);
      }
    } finally {
      setSending(false);
      // Nothing was prepared, so nothing is in flight.
      if (!current) submitting.current = false;
    }
    if (!current) return;
    // The send is held as pending; only its own answer may settle it.
    const id = beginAttempt(slot, current);
    setRefusedIntent(null);
    try {
      const answer = await submitTypeIntent(api, current);
      settleAttempt(slot, id, { state: "accepted", run: answer });
    } catch (failure) {
      const told = requestFailure(failure);
      settleAttempt(
        slot,
        id,
        told.lost
          ? { state: "unknown", message: told.message }
          : { state: "refused", message: told.message, failure: told },
      );
    } finally {
      submitting.current = false;
      setSending(false);
    }
  };

  const startNew = () => {
    // The new request starts from the values that were refused, to be corrected.
    setValues((current) => valuesForNewRequest(type.form, intent, current));
    setRefusedIntent(null);
    setRun(null);
    clear();
    setError("");
    setFailed(null);
    // The active version is looked up again for the new request.
    setRefresh((value) => value + 1);
  };

  const actions = requestActions(!!intent, failed);
  const waiting =
    run?.status === "awaiting_review"
      ? requesterStatus(reviewStatus, sinceOpened)
      : null;
  const headingId = `type-request-heading-${type.definition.id}`;

  return (
    <section className="review-workspace" aria-labelledby={headingId}>
      <div className="review-toolbar">
        <div>
          <h2 id={headingId}>{label} request</h2>
          <p>Submit a synthetic {noun} for independent review.</p>
        </div>
      </div>
      {canSubmit && !run && (
        <form
          className="review-decision-form"
          noValidate
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          {type.form.map((field) => {
            const id = `type-request-${field.name}`;
            const value = shown[field.name] ?? "";
            const change = (next: string) =>
              setValues((all) => ({ ...all, [field.name]: next }));
            return (
              <div key={field.name} className="field">
                {field.kind === "choice" ? (
                  <>
                    <div className="field-label">{field.label}</div>
                    <Choice
                      label={field.label}
                      value={value}
                      disabled={!!intent || sending || pending}
                      onChange={change}
                      items={field.choices}
                    />
                  </>
                ) : (
                  <>
                    <label className="field-label" htmlFor={id}>
                      {field.label}
                    </label>
                    <Input
                      id={id}
                      inputMode={field.kind === "decimal" ? "decimal" : undefined}
                      value={value}
                      disabled={!!intent || sending || pending}
                      onChange={(event) => change(event.target.value)}
                    />
                  </>
                )}
              </div>
            );
          })}
          <div className="review-actions">
            {!actions.startNew && (
              <Button
                type="submit"
                disabled={sending || pending || (!intent && !activeReleaseId)}
              >
                {actions.retry ? "Retry same request" : `Submit ${noun} request`}
              </Button>
            )}
            {actions.startNew && (
              <Button type="button" variant="outline" onClick={startNew}>
                Start a new request
              </Button>
            )}
          </div>
        </form>
      )}
      {!canSubmit && (
        <p>This identity needs submit permission to start a {noun} request.</p>
      )}
      {canSubmit && !intent && !activeReleaseId && (
        <p>
          A release owner must activate a {noun} version before you can submit.
        </p>
      )}
      {canSubmit && lookupError && (
        <p className="review-error" role="alert">
          {lookupError}
        </p>
      )}
      {(sending || pending) && (
        <p role="status">Submitting the request for review…</p>
      )}
      {error && (
        <p className="review-error" role="alert">
          {error}
        </p>
      )}
      {run && (
        <section
          className="review-decision"
          aria-label={`${label} request status`}
        >
          <div className="review-decision-body">
            <h3
              id={`type-request-status-${type.definition.id}`}
              ref={statusHeading}
              tabIndex={-1}
              aria-live="polite"
            >
              {run.status === "completed" && review?.status === "approved"
                ? "Approved"
                : statusLabels[run.status]}
            </h3>
            <p className="section-description">Run {run.id}</p>
            {run.reason && <p>{run.reason.message}</p>}
            {waiting?.deadline && <p>{waiting.deadline}</p>}
            {waiting?.blocked && (
              <p
                className={waiting.startNew ? "review-error" : undefined}
                role="status"
              >
                {waiting.blocked}
              </p>
            )}
            {review?.status === "rejected" && review.decision && (
              <p>
                <strong>Return reason</strong> {review.decision.reason}
              </p>
            )}
            {refused ? (
              <p>{cannotOpen("This request's status")}</p>
            ) : (
              readError && (
                <p className="review-error" role="alert">
                  {readError}
                </p>
              )
            )}
            <div className="review-actions">
              <Button
                variant="outline"
                onClick={() => setRefresh((value) => value + 1)}
              >
                Refresh status
              </Button>
              <Button variant="outline" onClick={() => openRun(run.id)}>
                Open run history
              </Button>
              {canSubmit && (
                <Button onClick={startNew}>Start a new request</Button>
              )}
            </div>
          </div>
        </section>
      )}
    </section>
  );
}
