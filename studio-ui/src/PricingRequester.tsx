import { useEffect, useRef, useState } from "react";
import { StudioRequestError } from "../../packages/workflow-studio-client/src/errors";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { currentRelease } from "./active-release";
import { readListPage } from "./common/list-paging";
import { recoverRequest, STOP_WAITING_NOTE, type KnownRun } from "./request-recovery";
import {
  attemptOpen,
  endAttempt,
  HeldWork,
  holdsAttempt,
  markSeen,
  prepareAttempt,
  retryAttempt,
  SendStopped,
  sendFor,
  settleAttempt,
  startAttempt,
  startNewFrom,
  takesAnswer,
  useHeld,
  type HeldAttempt,
  type HeldSlot,
} from "./held-work";
import {
  createPricingIntent,
  pricingWorkflowId,
  requestedPrice,
  submitPricingIntent,
  type OpaStatus,
  type PricingApi,
  type PricingIntent,
} from "./pricing-request";
import {
  afterOwnRead,
  afterStatusRead,
  nothingHeld,
  requesterStatus,
  sinceOpened,
  statusNotReported,
  type ReviewStatusEntry,
} from "./review-status";
import type { ReviewRecord, Run } from "./types";
import { acceptedRun } from "./type-request";

const statusLabels: Record<Run["status"], string> = {
  queued: "Queued",
  running: "Running checks",
  recovering: "Recovering",
  awaiting_review: "Awaiting review",
  completed: "Completed",
  blocked: "Held",
  rejected: "Returned",
};

/** What a pricing request is asked for with, before its version and keys are known. */
export type PricingValues = { price: string; opaStatus: OpaStatus };
/** One pricing request from the moment Submit is pressed, held like a typed request. */
export type HeldPricingRequest = HeldAttempt<PricingIntent, KnownRun, unknown, PricingValues>;

const LOST =
  "The request acknowledgement is unavailable. Retry the same request to recover its status.";

/**
 * The pricing request form. It follows the same rules as the typed request forms (BU-13): the
 * request is held from the moment Submit is pressed, so leaving the view and coming back keeps
 * it; a request with no answer is in an identity switch's way; a request that was sent and not
 * answered is kept in the tab's session storage, with its keys, so a reload recovers it; an
 * accepted request stays on its form until a new one is started.
 */
export function PricingRequester({
  api,
  canSubmit,
  releaseChanges = 0,
  openRun,
  held,
  covered = false,
}: {
  api: PricingApi;
  canSubmit: boolean;
  /** How many times a version was suspended, restored or activated elsewhere on this screen. */
  releaseChanges?: number;
  openRun: (id: string) => void;
  /** Where the request is held while the person is on another view. */
  held?: HeldSlot<HeldPricingRequest>;
  /** True while a dialog covers the page; an answer is taken only once nothing does. */
  covered?: boolean;
}) {
  const [own] = useState(() =>
    new HeldWork().slot<HeldPricingRequest>("", "request:pricing"),
  );
  const slot = held ?? own;
  const attempt = useHeld(slot);
  const open = attemptOpen(attempt) ? attempt : undefined;
  const accepted = attempt?.state === "accepted" ? attempt : undefined;
  const [price, setPrice] = useState(attempt?.values.price ?? "120.00");
  const [opaStatus, setOpaStatus] = useState<OpaStatus>(
    attempt?.values.opaStatus ?? "none",
  );
  // A request that was refused stays on screen, with its values, until a new one is started.
  const [refusedIntent, setRefusedIntent] = useState<PricingIntent | null>(null);
  const intent = open?.intent ?? accepted?.intent ?? refusedIntent;
  const [polled, setPolled] = useState<Run | null>(null);
  const run: KnownRun | null = accepted
    ? polled?.id === accepted.run.id
      ? polled
      : accepted.run
    : null;
  const [review, setReview] = useState<ReviewRecord | null>(null);
  const [reviewStatus, setReviewStatus] = useState<ReviewStatusEntry | null>(
    null,
  );
  const [stage, setProgress] = useState("");
  const progress =
    open?.state === "preparing"
      ? "Checking the active version…"
      : open?.state === "pending"
        ? open.recovery === "give_up"
          ? "Closing the request key…"
          : open.recovery === "status"
            ? "Checking request status…"
            : stage || "Submitting the case for review…"
        : "";
  const [localError, setError] = useState("");
  const error = open?.state === "unknown" ? open.message : open ? "" : localError;
  const [readError, setReadError] = useState("");
  const [canRestart, setCanRestart] = useState(false);
  const [refresh, setRefresh] = useState(0);
  // The active version as last looked up. A new request is prepared only for the version
  // that is active when it is submitted, which is looked up again then.
  const [activeReleaseId, setActiveReleaseId] = useState<string>();
  const [lookupError, setLookupError] = useState("");
  const lookups = useRef(0);
  // What the status reads made on this screen have established, and how many have started.
  const statuses = useRef(nothingHeld);
  const statusReads = useRef(0);
  const runId = run?.id;

  /**
   * Looks the active version up: its ID, none, or null when it could not be checked. What the
   * form shows follows the latest lookup to start, so an older answer never replaces it.
   */
  const lookUpActive = async () => {
    const number = ++lookups.current;
    const active = await currentRelease(api, pricingWorkflowId).then(
      (found) => ({ id: found?.id }),
      () => null,
    );
    if (active && number === lookups.current) setActiveReleaseId(active.id);
    return active;
  };
  // The active version is looked up when the form opens, after any version's status is changed
  // on this screen, and when the requester refreshes or starts a new request.
  useEffect(() => {
    if (!canSubmit) return;
    let current = true;
    void lookUpActive().then((active) => {
      if (current)
        setLookupError(
          active ? "" : "Unable to check the active pricing review version.",
        );
    });
    return () => {
      current = false;
    };
  }, [api, canSubmit, releaseChanges, refresh]);

  // An acceptance is seen once its status is shown with nothing covering the page.
  useEffect(() => {
    if (accepted && !accepted.seen && !covered) markSeen(slot, accepted.id);
  }, [accepted, covered, slot]);
  // A refusal or end that arrives, here or while the form was closed, is taken once, and only
  // while nothing covers the page, so it is never swallowed unseen.
  useEffect(() => {
    if (!takesAnswer(attempt, covered)) return;
    if (attempt?.state === "refused") {
      slot.drop();
      setError(attempt.message);
      setRefusedIntent(attempt.intent);
      setCanRestart(true);
    } else if (attempt?.state === "ended") {
      slot.drop();
      setPrice(attempt.values.price);
      setOpaStatus(attempt.values.opaStatus);
      setError(attempt.message);
    }
  }, [attempt, slot, covered]);

  useEffect(() => {
    if (!runId) return;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    // Review status is optional. A server without it is not asked again until the requester
    // refreshes. Any other failed read keeps what was last shown and is tried again on the
    // next poll.
    let statusOffered = true;
    const settled = (reading: Promise<unknown>) =>
      reading.then(
        (value) => ({ value }),
        (error: unknown) => ({ error }),
      );
    const read = async () => {
      try {
        const next = await api<Run>(`/runs/${runId}`);
        if (!current) return;
        setPolled(next);
        if (next.approval) {
          const packet = await api<ReviewRecord>(
            `/reviews/${next.approval.review_id}`,
          );
          if (!current) return;
          setReview(packet);
        }
        const waiting = next.status === "awaiting_review" && next.approval;
        if (!waiting) setReviewStatus(null);
        else if (statusOffered) {
          const id = waiting.review_id;
          const number = ++statusReads.current;
          const own = await settled(api<unknown>(`/review-status/${id}`));
          if (!current) return;
          statuses.current = afterOwnRead(
            statuses.current,
            id,
            own,
            number,
            sinceOpened,
          );
          // Before any status read has succeeded, a review that is not found may mean a server
          // without review status. Only the list tells: it is missing there too.
          if (
            "error" in own &&
            statusNotReported(own.error) &&
            !statuses.current.answered
          ) {
            const number = ++statusReads.current;
            const list = await settled(
              readListPage(api, "/review-status").then((page) => page.items),
            );
            if (!current) return;
            statuses.current = afterStatusRead(
              statuses.current,
              list,
              number,
              sinceOpened,
            );
            statusOffered = statuses.current.reported;
          }
          setReviewStatus(statuses.current.entries.get(id) ?? null);
        }
        setReadError("");
        if (
          ["queued", "running", "recovering", "awaiting_review"].includes(
            next.status,
          )
        ) {
          timer = setTimeout(read, 2000);
        }
      } catch {
        if (current)
          setReadError(
            "Status could not be refreshed. Your submitted run remains available in Run history.",
          );
      }
    };
    void read();
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [api, runId, refresh]);

  /**
   * Sends attempt `id`: the example, the case and the submission, each under the request's own
   * keys. What each stage records is held at once, so a reload part way through retries the
   * same stages and never prepares a second case.
   */
  const send = async (id: number, request: PricingIntent, retry = false) => {
    try {
      const answer = await submitPricingIntent(
        sendFor(slot, id, api),
        request,
        (message) => {
          setProgress(message);
          const now = slot.get();
          if (holdsAttempt(slot, id) && now?.state === "pending")
            slot.hold({ ...now, intent: { ...request } });
        },
      );
      const run = acceptedRun(answer, request.releaseId);
      settleAttempt(slot, id, run ? { state: "accepted", run } : { state: "unknown", message: LOST });
    } catch (failure) {
      if (failure instanceof SendStopped) return;
      const refused =
        failure instanceof StudioRequestError && failure.outcome === "rejected";
      // A refused retry settles nothing: the first send may have been recorded.
      settleAttempt(
        slot,
        id,
        refused && !retry
          ? { state: "refused", message: failure.message, failure }
          : {
              state: "unknown",
              message: refused ? failure.message : LOST,
            },
      );
    } finally {
      setProgress("");
    }
  };

  const submit = async () => {
    if (!canSubmit || run) return;
    // An unknown outcome: only the same request, with its keys, is sent again.
    if (open?.state === "unknown" && open.intent) {
      const id = retryAttempt(slot);
      if (id !== null) await send(id, open.intent, true);
      return;
    }
    if (open || refusedIntent || !activeReleaseId) return;
    const requested = price.trim();
    const normalized = requestedPrice(requested);
    if (!normalized) {
      setError("Enter a nonnegative price with up to six decimal places.");
      return;
    }
    // Held from this moment, before anything is looked up or sent.
    const key = crypto.randomUUID();
    const id = startAttempt(slot, { price: requested, opaStatus }, key);
    if (id === null) return;
    setError("");
    setCanRestart(false);
    // A new request goes to the version that is active now; with none, nothing is prepared.
    const active = await lookUpActive();
    if (!holdsAttempt(slot, id)) return;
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
    // An accepted request is let go only now, once it has been seen.
    if (accepted && !startNewFrom(slot, accepted.id)) return;
    if (refusedIntent) {
      setPrice(refusedIntent.requested);
      setOpaStatus(refusedIntent.opaStatus);
    }
    setRefusedIntent(null);
    setPolled(null);
    setReview(null);
    setReviewStatus(null);
    setReadError("");
    setError("");
    setCanRestart(false);
    // The active version is looked up again for the new request.
    setRefresh((value) => value + 1);
  };

  // What the form shows while a request is held: exactly what was asked for.
  const shownPrice = open ? open.values.price : refusedIntent ? refusedIntent.requested : price;
  const shownOpa = open ? open.values.opaStatus : refusedIntent ? refusedIntent.opaStatus : opaStatus;
  const locked = !!open || !!refusedIntent;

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
            value={shownPrice}
            disabled={locked}
            onChange={(event) => setPrice(event.target.value)}
            required
          />
          <label className="field-label" htmlFor="pricing-opa-status">
            OPA status
          </label>
          <select
            className="input"
            id="pricing-opa-status"
            value={shownOpa}
            disabled={locked}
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
            {!canRestart && (
              <Button
                type="submit"
                disabled={!!progress || (!open && !activeReleaseId)}
              >
                {open ? "Retry same request" : "Submit pricing request"}
              </Button>
            )}
            {canRestart && (
              <Button type="button" variant="outline" onClick={startNew}>
                Start a new request
              </Button>
            )}
            {open?.state === "unknown" && (
              <>
                <Button type="button" variant="outline" onClick={() => void recoverRequest(slot, api, false)}>
                  Check request status
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  aria-describedby="pricing-request-stop"
                  onClick={() => void recoverRequest(slot, api, true)}
                >
                  Stop waiting for this request
                </Button>
              </>
            )}
          </div>
          {open?.state === "unknown" && (
            <p id="pricing-request-stop" className="section-description">
              {STOP_WAITING_NOTE}
            </p>
          )}
        </form>
      )}
      {!canSubmit && (
        <p>This identity needs submit permission to start a pricing request.</p>
      )}
      {canSubmit && !open && !run && !activeReleaseId && (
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
