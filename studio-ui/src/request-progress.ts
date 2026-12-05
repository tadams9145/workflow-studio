import { useCallback, useEffect, useRef, useState } from "react";
import { findActiveRelease } from "./active-release";
import {
  afterOwnRead,
  afterStatusRead,
  nothingHeld,
  sinceOpened,
  statusNotReported,
  type ReviewStatusEntry,
} from "./review-status";
import type { ReviewRecord, Run } from "./types";
import { readRefused } from "./type-refusals";

/**
 * Follows a submitted request: reads its run, its review and the review's status until the
 * run stops waiting, and again whenever `refresh` changes. The request forms share it.
 */
export function useRequestProgress(
  api: <T>(path: string) => Promise<T>,
  runId: string | undefined,
  refresh: number,
  setRun: (run: Run) => void,
) {
  const [review, setReview] = useState<ReviewRecord | null>(null);
  const [reviewStatus, setReviewStatus] = useState<ReviewStatusEntry | null>(
    null,
  );
  const [readError, setReadError] = useState("");
  // True once a read was refused for the person signed in, as a type's read rule may do.
  const [refused, setRefused] = useState(false);
  // What the status reads made on this screen have established, and how many have started.
  const statuses = useRef(nothingHeld);
  const statusReads = useRef(0);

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
        setRun(next);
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
            const list = await settled(api<unknown>("/review-status"));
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
        // A read that is answered ends an earlier refusal.
        setRefused(false);
        if (
          ["queued", "running", "recovering", "awaiting_review"].includes(
            next.status,
          )
        ) {
          timer = setTimeout(read, 2000);
        }
      } catch (failure) {
        if (current && readRefused(failure)) setRefused(true);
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

  /** Forgets what was read, for a new request. */
  const clear = useCallback(() => {
    setReview(null);
    setReviewStatus(null);
    setReadError("");
    setRefused(false);
  }, []);

  return { review, reviewStatus, readError, refused, clear };
}

/**
 * The active version of one workflow, for a request form. A new request is prepared only for
 * the version that is active when it is submitted, which is looked up again then with
 * `lookUpActive`. It is also looked up when the form opens, after any version's status is
 * changed on this screen, and when the requester refreshes or starts a new request.
 */
export function useActiveVersion(
  api: <T>(path: string) => Promise<T>,
  workflowId: string,
  canSubmit: boolean,
  releaseChanges: number,
  refresh: number,
  /** What is said when the active version cannot be checked. */
  unchecked: string,
) {
  const [activeReleaseId, setActiveReleaseId] = useState<string>();
  const [lookupError, setLookupError] = useState("");
  const lookups = useRef(0);

  /**
   * Looks the active version up: its ID, none, or null when it could not be checked. What the
   * form shows follows the latest lookup to start, so an older answer never replaces it.
   */
  const lookUpActive = async () => {
    const number = ++lookups.current;
    const active = await findActiveRelease(api, workflowId).then(
      (found) => ({ id: found?.id }),
      () => null,
    );
    if (active && number === lookups.current) setActiveReleaseId(active.id);
    return active;
  };
  useEffect(() => {
    if (!canSubmit) return;
    let current = true;
    void lookUpActive().then((active) => {
      if (current) setLookupError(active ? "" : unchecked);
    });
    return () => {
      current = false;
    };
    // The lookup reads only the values listed here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [api, workflowId, canSubmit, releaseChanges, refresh]);

  return { activeReleaseId, lookupError, setLookupError, lookUpActive };
}
