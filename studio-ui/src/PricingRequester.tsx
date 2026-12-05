import { useEffect, useState } from "react";
import { StudioRequestError } from "../../packages/eva-workflow-client/src/errors";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  createPricingIntent,
  pricingWorkflowId,
  submitPricingIntent,
  type OpaStatus,
  type PricingApi,
} from "./pricing-request";
import { requesterStatus, sinceOpened } from "./review-status";
import { useActiveVersion, useRequestProgress } from "./request-progress";
import type { Run } from "./types";
import {
  attemptOpen,
  endAttempt,
  HeldWork,
  holdsAttempt,
  prepareAttempt,
  retryAttempt,
  sendFor,
  SendStopped,
  settleAttempt,
  startAttempt,
  useHeld,
  type HeldAttempt,
  type HeldSlot,
} from "./held-work";

type PricingIntent = ReturnType<typeof createPricingIntent>;
/** The price and status a requester asked for when Submit was pressed. */
type PricingValues = { requested: string; opaStatus: OpaStatus };
/** One pricing request from the moment Submit is pressed, held until its outcome is shown. */
export type HeldPricingRequest = HeldAttempt<PricingIntent, Run, unknown, PricingValues>;

const statusLabels: Record<Run["status"], string> = {
  queued: "Queued",
  running: "Running checks",
  recovering: "Recovering",
  awaiting_review: "Awaiting review",
  completed: "Completed",
  blocked: "Held",
  rejected: "Returned",
};

export function PricingRequester({
  api,
  canSubmit,
  releaseChanges = 0,
  openRun,
  held,
}: {
  api: PricingApi;
  canSubmit: boolean;
  /** How many times a version was suspended, restored or activated elsewhere on this screen. */
  releaseChanges?: number;
  openRun: (id: string) => void;
  /** Where a request whose outcome is unknown is kept while the person is on another view. */
  held?: HeldSlot<HeldPricingRequest>;
}) {
  // Without a place to hold work across views, the form holds its sends for itself.
  const [own] = useState(() => new HeldWork().slot<HeldPricingRequest>("", "request"));
  const slot = held ?? own;
  // The latest attempt, observed while the form is open: preparing, pending or unknown.
  const attempt = useHeld(slot);
  const open = attemptOpen(attempt) ? attempt : undefined;
  const preparing = open?.state === "preparing";
  const pending = open?.state === "pending";
  const [price, setPrice] = useState(attempt?.values.requested ?? "120.00");
  const [opaStatus, setOpaStatus] = useState<OpaStatus>(
    attempt?.values.opaStatus ?? "none",
  );
  const [ownIntent, setIntent] = useState<PricingIntent | null>(null);
  const intent = open?.intent ?? ownIntent;
  const [run, setRun] = useState<Run | null>(null);
  const [ownProgress, setProgress] = useState("");
  // An attempt still in flight from an earlier visit is shown at the step it has reached.
  const progress =
    ownProgress ||
    (preparing
      ? "Checking the active version…"
      : pending
        ? "Submitting the case for review…"
        : "");
  const [ownError, setError] = useState("");
  const error = open?.state === "unknown" ? open.message : ownError;
  const [canRestart, setCanRestart] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const { activeReleaseId, lookupError, setLookupError, lookUpActive } =
    useActiveVersion(
      api,
      pricingWorkflowId,
      canSubmit,
      releaseChanges,
      refresh,
      "Unable to check the active pricing review version.",
    );
  const runId = run?.id;
  const { review, reviewStatus, readError, clear } = useRequestProgress(
    api,
    runId,
    refresh,
    setRun,
  );

  // An answer that arrives, here or while the form was closed, is shown once and then dropped.
  useEffect(() => {
    if (attempt?.state === "accepted") {
      slot.drop();
      setRun(attempt.run);
    } else if (attempt?.state === "refused") {
      slot.drop();
      setIntent(attempt.intent);
      setCanRestart(true);
      setError(attempt.message);
    } else if (attempt?.state === "ended") {
      // Nothing was sent; the form is free again.
      slot.drop();
      setError(attempt.message);
    }
  }, [attempt, slot]);

  /**
   * Sends attempt `id`. Each request it makes goes out only while the attempt is still held for
   * the sign-in it began in, checked as it is sent; its answer is recorded only for that attempt.
   */
  const send = async (id: number, request: PricingIntent) => {
    const report = (message: string) => {
      if (holdsAttempt(slot, id)) setProgress(message);
    };
    try {
      const answer = await submitPricingIntent(sendFor(slot, id, api), request, report);
      settleAttempt(slot, id, { state: "accepted", run: answer });
    } catch (failure) {
      // Not sent, because the person who asked is no longer signed in here.
      if (failure instanceof SendStopped) return;
      const refused =
        failure instanceof StudioRequestError && failure.outcome === "rejected";
      const message = refused
        ? failure.message
        : "The request acknowledgement is unavailable. Retry the same request to recover its status.";
      settleAttempt(
        slot,
        id,
        refused
          ? { state: "refused", message, failure }
          : { state: "unknown", message },
      );
    } finally {
      if (slot.isCurrent()) setProgress("");
    }
  };

  const submit = async () => {
    if (open?.state === "unknown" && open.intent && canSubmit && !run) {
      // An unknown outcome: only the same request, with its keys, is sent again.
      setError("");
      const id = retryAttempt(slot);
      if (id !== null) await send(id, open.intent);
      return;
    }
    if (open || !canSubmit || run || (!intent && !activeReleaseId)) return;
    if (intent) {
      // A refused request offered again is sent exactly as it was prepared.
      setError("");
      setCanRestart(false);
      const values = { requested: intent.requested, opaStatus: intent.opaStatus };
      const id = startAttempt(slot, values, intent.submissionKey, intent);
      if (id !== null) await send(id, intent);
      return;
    }
    const requested = price.trim();
    const normalized = requested.includes(".") ? requested : `${requested}.00`;
    if (!/^(0|[1-9][0-9]{0,17})\.[0-9]{1,6}$/.test(normalized)) {
      setError("Enter a nonnegative price with up to six decimal places.");
      return;
    }
    // The attempt is held from this moment, before anything is looked up or sent.
    const asked = { requested: normalized, opaStatus };
    const key = crypto.randomUUID();
    const id = startAttempt(slot, asked, key);
    if (id === null) return;
    setError("");
    setCanRestart(false);
    // A new request is prepared for the version that is active now; with none, nothing is
    // prepared or registered.
    setProgress("Checking the active version…");
    const active = await lookUpActive();
    if (!holdsAttempt(slot, id)) return;
    setProgress("");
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
    const request = createPricingIntent(active.id, normalized, opaStatus, key);
    if (!prepareAttempt(slot, id, request)) return;
    await send(id, request);
  };

  const startNew = () => {
    setIntent(null);
    setRun(null);
    clear();
    setError("");
    setCanRestart(false);
    // The active version is looked up again for the new request.
    setRefresh((value) => value + 1);
  };

  const waiting =
    run?.status === "awaiting_review"
      ? requesterStatus(reviewStatus, sinceOpened)
      : null;

  return (
    <section
      className="review-workspace"
      aria-labelledby="pricing-request-heading"
    >
      <div className="review-toolbar">
        <div>
          <h2 id="pricing-request-heading">Pricing request</h2>
          <p>Submit a synthetic price change for independent review.</p>
        </div>
      </div>
      {canSubmit && !run && (
        <form
          className="review-decision-form"
          onSubmit={(event) => {
            event.preventDefault();
            void submit();
          }}
        >
          <label className="field-label" htmlFor="pricing-requested">
            Requested price (USD)
          </label>
          <Input
            id="pricing-requested"
            inputMode="decimal"
            value={price}
            disabled={!!intent}
            onChange={(event) => setPrice(event.target.value)}
            required
          />
          <label className="field-label" htmlFor="pricing-opa-status">
            OPA status
          </label>
          <select
            className="input"
            id="pricing-opa-status"
            value={opaStatus}
            disabled={!!intent}
            onChange={(event) =>
              setOpaStatus(
                event.target.value === "in_flight" ? "in_flight" : "none",
              )
            }
          >
            <option value="none">None</option>
            <option value="in_flight">In flight</option>
          </select>
          <div className="review-actions">
            <Button
              type="submit"
              disabled={!!progress || (!intent && !activeReleaseId)}
            >
              {intent ? "Retry same request" : "Submit pricing request"}
            </Button>
            {canRestart && (
              <Button type="button" variant="outline" onClick={startNew}>
                Start a new request
              </Button>
            )}
          </div>
        </form>
      )}
      {!canSubmit && (
        <p>This identity needs submit permission to start a pricing request.</p>
      )}
      {canSubmit && !intent && !activeReleaseId && (
        <p>
          A release owner must activate a pricing review release before you can
          submit.
        </p>
      )}
      {canSubmit && lookupError && (
        <p className="review-error" role="alert">
          {lookupError}
        </p>
      )}
      {progress && <p role="status">{progress}</p>}
      {error && (
        <p className="review-error" role="alert">
          {error}
        </p>
      )}
      {run && (
        <section
          className="review-decision"
          aria-label="Pricing request status"
        >
          <div className="review-decision-body">
            <h3 aria-live="polite">
              {run.status === "completed" && review?.status === "approved"
                ? "Approved"
                : statusLabels[run.status]}
            </h3>
            <p className="section-description">
              Case {intent?.example?.dossier.acr_id} · Run {run.id}
            </p>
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
            {readError && (
              <p className="review-error" role="alert">
                {readError}
              </p>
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
