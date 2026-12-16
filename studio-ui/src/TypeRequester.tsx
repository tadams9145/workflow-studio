import { hasEditingFocus } from "./common/editing-focus";
import { useCallback, useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Choice } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import { requesterStatus, sinceOpened } from "./review-status";
import { useActiveVersion, useRequestProgress } from "./request-progress";
import { recoverRequest, STOP_WAITING_NOTE, type KnownRun } from "./request-recovery";
import { cannotOpen } from "./type-refusals";
import {
  createTypeIntent,
  formDefaults,
  requestActions,
  acceptedRun,
  askedValues,
  LOST_ACKNOWLEDGEMENT,
  requestFailure,
  showLookupError,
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
  endAttempt,
  HeldWork,
  holdsAttempt,
  markSeen,
  prepareAttempt,
  retryAttempt,
  sendFor,
  SendStopped,
  startNewFrom,
  takesAnswer,
  settleAttempt,
  startAttempt,
  useHeld,
  type HeldAttempt,
  type HeldSlot,
  type SignIn,
} from "./held-work";
import type { TypesApi, WorkflowType } from "./workflow-types";

/** One typed request from the moment Submit is pressed, held until its outcome is shown. */
export type HeldRequest = HeldAttempt<TypeIntent, KnownRun, RequestFailure, FormValues>;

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
  signIn,
  covered = false,
}: {
  /**
   * True while any dialog or overlay covers the page. An acceptance is marked seen only once its
   * status has been shown with nothing covering it, and a refusal or end is taken only then.
   */
  covered?: boolean;
  api: TypesApi;
  /** Where a request whose outcome is unknown is kept while the person is on another view. */
  held?: HeldSlot<HeldRequest>;
  /**
   * Begins a chain of requests bound to the sign-in it began in. Without it, the form's
   * requests are bound to nothing beyond the form itself.
   */
  signIn?: () => SignIn<TypesApi>;
  workflowId: string;
  type: WorkflowType;
  canSubmit: boolean;
  /** How many times a version was suspended, restored or activated elsewhere on this screen. */
  releaseChanges?: number;
  openRun: (id: string) => void;
}) {
  const { label, noun } = type.definition;
  // Each chain of requests is bound to the sign-in it began in.
  const bind = useCallback(
    () => (signIn ? signIn() : { api, holds: () => true }),
    [signIn, api],
  );
  // Without a place to hold work across views, the form holds its sends for itself.
  const [own] = useState(() => new HeldWork().slot<HeldRequest>("", "request"));
  const slot = held ?? own;
  // The latest attempt, observed while the form is open: preparing, pending or unknown.
  const attempt = useHeld(slot);
  const open = attemptOpen(attempt) ? attempt : undefined;
  // True while the active version is looked up for it, or it has been sent and not answered.
  const busy = open?.state === "preparing" || open?.state === "pending";
  const [values, setValues] = useState<FormValues>(() =>
    attempt ? attempt.values : formDefaults(type.form),
  );
  // A prepared request that was refused, kept on screen until a new one is started.
  const [refusedIntent, setRefusedIntent] = useState<TypeIntent | null>(null);
  const intent = open?.intent ?? refusedIntent;
  // An accepted request stays held, and its form shows it, until a new request is started from
  // it. Its run as last read while the form follows it is kept here; the held run, as accepted,
  // is shown until the first read answers, and again after the form is opened afresh.
  const accepted = attempt?.state === "accepted" ? attempt : undefined;
  const [polled, setPolled] = useState<Run | null>(null);
  const run: KnownRun | null = accepted
    ? polled?.id === accepted.run.id
      ? polled
      : accepted.run
    : null;
  const [localError, setError] = useState("");
  // How the last send was refused; while one is open its outcome is not known.
  const [refusedFailure, setFailed] = useState<RequestFailure | null>(null);
  const failed =
    open?.state === "unknown" ? requestFailure(undefined) : open ? null : refusedFailure;
  const error = open?.state === "unknown" ? open.message : open ? "" : localError;
  const [refresh, setRefresh] = useState(0);
  // The submit button disappears once a request is answered; focus moves to its status.
  const statusHeading = useRef<HTMLHeadingElement>(null);
  // An acceptance is seen once its status has been shown with nothing covering the page. A
  // dialog that is closing, or one a screen opens for itself, still hides the page from
  // assistive technology, so the status must also be outside anything hidden or inert. When
  // that had to be waited for, focus moves after the closing dialog has given focus back.
  // Focus is never taken from a field the person is typing in outside this form.
  useEffect(() => {
    if (!accepted || accepted.seen || covered) return;
    const id = accepted.id;
    let frame = 0;
    let timer = 0;
    const shown = () => {
      const heading = statusHeading.current;
      return !!heading && !heading.closest('[aria-hidden="true"], [inert]');
    };
    const see = () => {
      if (shown() && markSeen(slot, id) && !hasEditingFocus()) {
        statusHeading.current?.focus({ preventScroll: true });
      }
    };
    const look = () => {
      if (shown()) timer = window.setTimeout(see, 0);
      else frame = requestAnimationFrame(look);
    };
    if (shown()) see();
    else frame = requestAnimationFrame(look);
    return () => {
      cancelAnimationFrame(frame);
      window.clearTimeout(timer);
    };
  }, [accepted, covered, slot]);
  const { activeReleaseId, lookupError, setLookupError, lookUpActive } =
    useActiveVersion(
      bind,
      workflowId,
      canSubmit,
      releaseChanges,
      refresh,
      `Unable to check the active ${noun} version.`,
    );
  const { review, reviewStatus, readError, refused, clear } = useRequestProgress(
    bind,
    run?.id,
    refresh,
    setPolled,
  );
  // A request asked for is shown exactly as it was asked for.
  const shown = open
    ? open.values
    : refusedIntent
      ? valuesFromBody(type.form, refusedIntent.body)
      : values;

  // A refusal or end that arrives, here or while the form was closed, is taken once, and only
  // while nothing covers the page, so it is never swallowed unseen.
  useEffect(() => {
    if (!takesAnswer(attempt, covered)) return;
    if (attempt?.state === "refused") {
      slot.drop();
      setError(attempt.message);
      setFailed(attempt.failure);
      setRefusedIntent(attempt.intent);
    } else if (attempt?.state === "ended") {
      // The form is free again, with the values that were asked for.
      slot.drop();
      setValues(attempt.values);
      setError(attempt.message);
    }
  }, [attempt, slot, covered]);

  /**
   * Sends attempt `id`. The send happens only while the attempt is still held for the sign-in
   * it began in, checked as it is sent; its answer is recorded only for that same attempt.
   */
  const send = async (
    id: number,
    request: TypeIntent,
    chain: SignIn<TypesApi>,
    retry = false,
  ) => {
    try {
      // Sent only while both the attempt and the sign-in it began in still hold.
      const answer = await submitTypeIntent(sendFor(slot, id, chain.api), request);
      // Only an answer that is a run is an acceptance; anything else may have been recorded,
      // so only the same request, with its key, may be sent again.
      const run = acceptedRun(answer, request.releaseId);
      settleAttempt(
        slot,
        id,
        run
          ? { state: "accepted", run }
          : { state: "unknown", message: LOST_ACKNOWLEDGEMENT },
      );
    } catch (failure) {
      // Not sent, because the person who asked is no longer signed in here.
      if (failure instanceof SendStopped) return;
      // A refused retry leaves the request unknown: the first send may have been accepted.
      const told = requestFailure(failure, retry);
      settleAttempt(
        slot,
        id,
        told.lost
          ? { state: "unknown", message: told.message }
          : { state: "refused", message: told.message, failure: told },
      );
    }
  };

  const submit = async () => {
    if (!canSubmit || run) return;
    // An unknown outcome: only the same request, with its key, is sent again.
    if (open?.state === "unknown" && open.intent) {
      const id = retryAttempt(slot);
      if (id !== null) await send(id, open.intent, bind(), true);
      return;
    }
    // A refused request is never sent again under its key; a new one is started instead.
    if (open || refusedIntent || requestActions(!!intent, failed).startNew) return;
    if (!activeReleaseId) return;
    // The attempt is held from this moment, before anything is looked up or sent, and every
    // request it makes belongs to the sign-in it began in.
    const chain = bind();
    // Held, and shown, exactly as it will be sent.
    const asked = askedValues(type.form, values);
    const key = crypto.randomUUID();
    const id = startAttempt(slot, asked, key);
    if (id === null) return;
    setError("");
    setFailed(null);
    // A new request goes to the version that is active now; with none, nothing is sent.
    const { active } = await lookUpActive(chain);
    if (!holdsAttempt(slot, id) || !chain.holds()) return;
    if (!active) {
      endAttempt(
        slot,
        id,
        "The active version could not be checked, so nothing was submitted. Try again.",
      );
      return;
    }
    setLookupError("");
    if (!active.id) {
      endAttempt(slot, id, "No version is active, so nothing was submitted.");
      return;
    }
    const request = createTypeIntent(active.id, type.form, asked, key);
    if (!prepareAttempt(slot, id, request)) return;
    await send(id, request, chain);
  };

  const startNew = () => {
    // The accepted request this is started from is let go only now.
    if (accepted && !startNewFrom(slot, accepted.id)) return;
    // The new request starts from the values that were refused, to be corrected.
    setValues((current) => valuesForNewRequest(type.form, intent, current));
    setRefusedIntent(null);
    setPolled(null);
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
                      disabled={!!intent || !!open}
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
                      disabled={!!intent || !!open}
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
                disabled={busy || (!intent && !activeReleaseId)}
              >
                {actions.retry ? "Retry same request" : `Submit ${noun} request`}
              </Button>
            )}
            {actions.startNew && (
              <Button type="button" variant="outline" onClick={startNew}>
                Start a new request
              </Button>
            )}
            {open?.state === "unknown" && (
              <>
                <Button type="button" variant="outline" onClick={() => void recoverRequest(slot, bind().api, false)}>
                  Check request status
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  aria-describedby={`type-request-stop-${type.definition.id}`}
                  onClick={() => void recoverRequest(slot, bind().api, true)}
                >
                  Stop waiting for this request
                </Button>
              </>
            )}
          </div>
          {open?.state === "unknown" && (
            <p
              id={`type-request-stop-${type.definition.id}`}
              className="section-description"
            >
              {STOP_WAITING_NOTE}
            </p>
          )}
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
      {showLookupError(canSubmit, !!run, lookupError) && (
        <p className="review-error" role="alert">
          {lookupError}
        </p>
      )}
      {busy && (
        <p role="status">
          {open?.state === "pending" && open.recovery === "give_up"
            ? "Closing the request key…"
            : open?.state === "pending" && open.recovery === "status"
              ? "Checking request status…"
              : "Submitting the request for review…"}
        </p>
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
