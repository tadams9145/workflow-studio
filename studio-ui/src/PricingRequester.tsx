import { useEffect, useRef, useState } from "react";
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
  beginAttempt,
  HeldWork,
  settleAttempt,
  useHeld,
  type HeldAttempt,
  type HeldSlot,
} from "./held-work";

type PricingIntent = ReturnType<typeof createPricingIntent>;
/** One send of a prepared pricing request, held across views until its outcome is shown. */
export type HeldPricingRequest = HeldAttempt<PricingIntent, Run>;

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
  // The latest send, pending or with its outcome unknown, observed while the form is open.
  const attempt = useHeld(slot);
  const open = attemptOpen(attempt) ? attempt : undefined;
  const pending = open?.state === "pending";
  const [price, setPrice] = useState(attempt?.intent.requested ?? "120.00");
  const [opaStatus, setOpaStatus] = useState<OpaStatus>(
    attempt?.intent.opaStatus ?? "none",
  );
  const [ownIntent, setIntent] = useState<PricingIntent | null>(null);
  const intent = open?.intent ?? ownIntent;
  const [run, setRun] = useState<Run | null>(null);
  const [ownProgress, setProgress] = useState("");
  // A send still in flight from an earlier visit is shown as being submitted.
  const progress = ownProgress || (pending ? "Submitting the case for review…" : "");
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
  const submitting = useRef(false);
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
    }
  }, [attempt, slot]);

  const submit = async () => {
    if (
      submitting.current ||
      pending ||
      !canSubmit ||
      run ||
      (!intent && !activeReleaseId)
    )
      return;
    const requested = price.trim();
    const normalized = requested.includes(".") ? requested : `${requested}.00`;
    if (!intent && !/^(0|[1-9][0-9]{0,17})\.[0-9]{1,6}$/.test(normalized)) {
      setError("Enter a nonnegative price with up to six decimal places.");
      return;
    }
    submitting.current = true;
    setError("");
    setCanRestart(false);
    // A retry sends the request as it was prepared, with its keys. A new request is prepared
    // for the version that is active now; with none, nothing is prepared or registered.
    let current = intent;
    try {
      if (!current) {
        setProgress("Checking the active version…");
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
        current = createPricingIntent(active.id, normalized, opaStatus);
        setIntent(current);
      }
      // The send is held as pending; only its own answer may settle it.
      const id = beginAttempt(slot, current);
      try {
        const answer = await submitPricingIntent(api, current, setProgress);
        settleAttempt(slot, id, { state: "accepted", run: answer });
      } catch (failure) {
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
      }
    } finally {
      submitting.current = false;
      setProgress("");
    }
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
