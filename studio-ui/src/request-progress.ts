import { useCallback, useEffect, useRef, useState } from "react";
import { currentRelease } from "./active-release";
import { readListPage } from "./common/list-paging";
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
import { SendStopped, type SignIn } from "./held-work";

type Read = <T>(path: string) => Promise<T>;
/** Begins a chain of reads bound to the sign-in it began in. */
export type BindReads = () => SignIn<Read>;

/**
 * Follows a submitted typed request: reads its run, its review and the review's status until
 * the run stops waiting, and again whenever `refresh` changes. Each round of reads is bound to
 * the sign-in it began in: once that sign-in ends, it reads nothing more and changes nothing.
 */
export function useRequestProgress(
  bind: BindReads,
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
    const chain = bind();
    const api = chain.api;
    // Nothing is changed once the form has closed or the sign-in has ended.
    const live = () => current && chain.holds();
    const read = async () => {
      try {
        const next = await api<Run>(`/runs/${runId}`);
        if (!live()) return;
        setRun(next);
        if (next.approval) {
          const packet = await api<ReviewRecord>(
            `/reviews/${next.approval.review_id}`,
          );
          if (!live()) return;
          setReview(packet);
        }
        const waiting = next.status === "awaiting_review" && next.approval;
        if (!waiting) setReviewStatus(null);
        else if (statusOffered) {
          const id = waiting.review_id;
          const number = ++statusReads.current;
          const own = await settled(api<unknown>(`/review-status/${id}`));
          if (!live()) return;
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
            if (!live()) return;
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
        // A read stopped because the sign-in ended is no failure of this person's to show.
        if (failure instanceof SendStopped || !live()) return;
        if (readRefused(failure)) setRefused(true);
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
  }, [bind, runId, refresh]);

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
  bind: BindReads,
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
   * Looks the active version up with `chain`, so every read it makes, the governance reads
   * after the list included, belongs to the sign-in that began it. Answers its ID, none, or
   * null when it could not be checked, and whether it is still the latest lookup: what the form
   * shows follows the latest lookup only, so an older answer never replaces it.
   */
  const lookUpActive = async (chain: SignIn<Read> = bind()) => {
    const number = ++lookups.current;
    const active = await currentRelease(chain.api, workflowId).then(
      (found) => ({ id: found?.id }),
      () => null,
    );
    const latest = number === lookups.current && chain.holds();
    if (active && latest) setActiveReleaseId(active.id);
    return { active, latest };
  };
  useEffect(() => {
    if (!canSubmit) return;
    let current = true;
    void lookUpActive().then(({ active, latest }) => {
      // An older lookup's answer, or its failure, is never shown over a newer one's.
      if (current && latest) setLookupError(active ? "" : unchecked);
    });
    return () => {
      current = false;
    };
    // The lookup reads only the values listed here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [bind, workflowId, canSubmit, releaseChanges, refresh]);

  return { activeReleaseId, lookupError, setLookupError, lookUpActive };
}
