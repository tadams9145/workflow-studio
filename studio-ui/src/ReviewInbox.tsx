import { useEffect, useRef, useState } from "react";
import {
  ArrowUpRight,
  ReceiptText,
  FileJson,
  ClipboardList,
  CheckCheck,
  Clock3,
  RefreshCw,
  CircleCheck,
  CircleX,
  TimerOff,
  X,
} from "lucide-react";
import { WorkflowGlyph } from "./workflow-icons";
import {
  AcrBusinessEvidence,
  AcrCaseState,
  acrBusinessWorkflow,
  useAcrCase,
} from "./AcrBusinessEvidence";
import { StudioRequestError } from "../../packages/workflow-studio-client/src/errors";
import { Button } from "@/components/ui/button";
import { Choice } from "@/components/ui/field";
import { PageHeader } from "@/components/PageHeader";
import { Textarea } from "@/components/ui/textarea";
import { badgeVariants } from "@/components/ui/badge";
import { ReviewPacketField } from "./ReviewPacketField";
import { EvidenceChanges } from "./EvidenceChanges";
import { pricingWorkflowId } from "./pricing-request";
import { ReviewPacketPreview } from "./ReviewPacketPreview";
import {
  afterOwnRead,
  afterStatusRead,
  confirmedSince,
  knownStatus,
  nextDeadline,
  nothingHeld,
  packetExpired,
  refusalWords,
  reviewerStatus,
  sinceOpened,
  type ReviewStatuses,
} from "./review-status";
import type { ReviewRecord, Receipt, DecisionRequest } from "./types";
import { missingDraftNote, returnedWords, reviewStateWords } from "./decision-words";
import { LoadMore } from "./common/LoadMore";
import {
  appendListItems,
  listAccessRefused,
  reviewListPath,
  readListPage,
} from "./common/list-paging";

type Api = <T>(path: string, method?: string, body?: unknown) => Promise<T>;
type ReviewAttachment = { attachment_id: string; name: string };

function ReviewAttachments({ api, reviewId }: { api: Api; reviewId: string }) {
  const [files, setFiles] = useState<ReviewAttachment[]>([]);
  const path = `/reviews/${encodeURIComponent(reviewId)}/attachments`;
  useEffect(() => {
    let current = true;
    void api<ReviewAttachment[]>(path).then(
      (attachments) => {
        if (current && Array.isArray(attachments)) setFiles(attachments);
      },
      () => {
        if (current) setFiles([]);
      },
    );
    return () => {
      current = false;
    };
  }, [path]);
  if (!files.length) return null;
  return (
    <section aria-label="Attachments" className="review-evidence">
      <h4>Attachments</h4>
      <ul>
        {files.map((file) => (
          <li key={file.attachment_id}>
            <a
              href={`/api${path}/${encodeURIComponent(file.attachment_id)}`}
              download
            >
              <ReceiptText size={14} aria-hidden="true" /> {file.name}
            </a>
          </li>
        ))}
      </ul>
    </section>
  );
}

const reviewTime = new Intl.DateTimeFormat("en-US", {
  dateStyle: "medium",
  timeStyle: "medium",
  timeZone: "UTC",
});

const reviewStatusLabels: Record<ReviewRecord["status"], string> = {
  pending: reviewStateWords.pending,
  approved: reviewStateWords.approved,
  rejected: reviewStateWords.rejected,
  expired: reviewStateWords.expired,
};
const reviewStatuses = [
  { label: "All statuses", value: "all" },
  { label: "Needs attention", value: "attention" },
  ...(["pending", "approved", "rejected"] as const).map((value) => ({
    value,
    label: reviewStatusLabels[value],
  })),
];
const packetId = (review: ReviewRecord) => review.packet.id;
/**
 * The request's own single values, as the requester gave them, so a reviewer can tell one
 * packet from another in the list. The list holds only packets the reader may read.
 */
const requestValues = (packet: ReviewRecord["packet"]) =>
  Object.entries(packet.fields).filter(
    ([name, value]) =>
      packet.origins[name] === "caller" &&
      (typeof value === "string" ||
        typeof value === "number" ||
        typeof value === "boolean"),
  );

function ReviewStatus({ status }: { status: ReviewRecord["status"] }) {
  const StatusIcon = {
    pending: Clock3,
    approved: CircleCheck,
    rejected: CircleX,
    expired: TimerOff,
  }[status];
  return (
    <span
      className={badgeVariants({
        variant: "outline",
        className: "review-status",
      })}
      data-slot="badge"
      data-status={status}
    >
      <StatusIcon size={12} aria-hidden="true" />
      {reviewStatusLabels[status]}
    </span>
  );
}

export function ReviewInbox({
  api,
  subject,
  canReview,
  activeView,
  reviewId,
  onSelect,
  busy,
  work,
  openRun,
  selectFirst = true,
}: {
  api: Api;
  subject: string;
  canReview: boolean;
  activeView: boolean;
  reviewId?: string;
  onSelect: (id: string) => void;
  busy: string;
  work: (label: string, fn: () => Promise<void>) => Promise<void>;
  openRun: (id: string) => void;
  /** Open the first packet when none is chosen. Off while another packet has the page (10A). */
  selectFirst?: boolean;
}) {
  const [items, setItems] = useState<ReviewRecord[]>([]);
  const [filter, setFilter] = useState("all");
  const [cursor, setCursor] = useState<string | null>(null);
  const requestedCursors = useRef(new Set<string>());
  const requestedStatuses = useRef(new Set<string>());
  const loadedList = useRef<string | null>(null);
  const listPath = reviewListPath("/reviews", filter);
  const statusPath = reviewListPath("/review-status", filter);
  const statusCursor = useRef<string | null>(null);
  // What the server last said about each review. A failed read keeps what is held here.
  const [statuses, setStatuses] = useState<ReviewStatuses>(nothingHeld);
  const held = useRef(statuses);
  const hold = (next: ReviewStatuses) => {
    held.current = next;
    setStatuses(next);
  };
  // Every status read is numbered as it starts. What it finds is held against what is held
  // when it completes, and only where no newer read for the same review has completed.
  const statusReads = useRef(0);
  const [deadlinesPassed, setDeadlinesPassed] = useState(0);
  const selected =
    reviewId ?? (selectFirst ? (items[0]?.packet.id ?? "") : "");
  const selectedNow = useRef(selected);
  selectedNow.current = selected;
  const [detail, setDetail] = useState<{
    id: string;
    available: boolean;
    record?: ReviewRecord;
  } | null>(null);
  const [loading, setLoading] = useState(true);
  const [fresh, setFresh] = useState(false);
  const [failure, setFailure] = useState("");
  const [drafts, setDrafts] = useState<
    Record<string, { reason: string; invalid: boolean }>
  >({});
  const { reason = "", invalid = false } = drafts[selected] ?? {};
  const setDraft = (id: string, reason: string, invalid = false) =>
    setDrafts((current) => ({ ...current, [id]: { reason, invalid } }));
  const [openedEvidence, setOpenedEvidence] = useState<{
    packet: string;
    receipt: Receipt;
  } | null>(null);
  const evidence =
    openedEvidence?.packet === selected ? openedEvidence.receipt : null;
  const reasonRef = useRef<HTMLTextAreaElement>(null);
  const recordedDecisionRef = useRef<HTMLHeadingElement>(null);
  // Lane 10A: a packet chosen from the list takes focus once it is shown.
  const packetHeadingRef = useRef<HTMLHeadingElement>(null);
  const focusChosenPacket = useRef(false);
  const acknowledgedDecision = useRef<string | null>(null);
  const sequence = useRef(0);
  const requests = useRef(new Map<string, string>());
  // A decision whose acknowledgement was lost, and the number of the last status read that
  // had started by then: a later one must succeed before the decision is offered again.
  const [decisionReplays, setDecisionReplays] = useState<
    Record<string, { request: DecisionRequest; after: number }>
  >({});
  const detailReady = !reviewId || detail?.id === reviewId;
  const detailUnavailable = reviewId && detailReady && !detail?.available;
  const active =
    detailReady && !detailUnavailable
      ? (items.find((r) => r.packet.id === selected) ??
        (detail?.id === selected ? detail.record : undefined))
      : undefined;
  const pendingCount = items.filter((item) => item.status === "pending").length;
  const activeId = active?.packet.id;
  useEffect(() => {
    if (!activeId || !focusChosenPacket.current) return;
    focusChosenPacket.current = false;
    packetHeadingRef.current?.focus();
  }, [activeId]);
  const business = active?.packet.workflow_id === acrBusinessWorkflow;
  const pricing = active?.packet.workflow_id === pricingWorkflowId;
  const guardedDecision = business || pricing;
  const businessCase = useAcrCase(
    api,
    guardedDecision ? active.packet.fields.acr_id : undefined,
    activeView && fresh && guardedDecision ? active : null,
  );
  const decisionReplay = active && decisionReplays[active.packet_digest];

  const settled = <T,>(reading: Promise<T>) =>
    reading.then(
      (value) => ({ value }),
      (error: unknown) => ({ error }),
    );
  /** Reads the status list and holds the result. */
  const readStatusList = async (requireAccess = false) => {
    const number = ++statusReads.current;
    const read = await settled(readListPage<unknown>(api, statusPath));
    if (number <= held.current.listRead) return;
    if (requireAccess && "error" in read && listAccessRefused(read.error))
      throw read.error;
    requestedStatuses.current.clear();
    statusCursor.current = "value" in read ? read.value.next_cursor : null;
    hold(
      afterStatusRead(
        held.current,
        "value" in read ? { value: read.value.items } : read,
        number,
        sinceOpened,
      ),
    );
  };
  /** Reads one review's own status and holds the result. Returns the read's number. */
  const readOwnStatus = async (id: string, requireAccess = false) => {
    const number = ++statusReads.current;
    const read = await settled(api<unknown>(`/review-status/${id}`));
    if (requireAccess && "error" in read && listAccessRefused(read.error))
      throw read.error;
    hold(afterOwnRead(held.current, id, read, number, sinceOpened));
    return number;
  };
  /** Reads the open review's own status when the latest read of the list did not supply it. */
  const readIfMissing = async (target: string | undefined) => {
    const { reported, current, entries } = held.current;
    if (reported && target && (!current || !entries.has(target)))
      await readOwnStatus(target);
  };

  const clearList = () => {
    loadedList.current = null;
    requestedCursors.current.clear();
    requestedStatuses.current.clear();
    statusCursor.current = null;
    setItems([]);
    setDetail(null);
    setCursor(null);
    setFresh(false);
    setOpenedEvidence(null);
    // Forget the rows and invalidate late reads, retaining whether this Studio
    // requires a live status check before a decision.
    hold({
      ...nothingHeld,
      answered: held.current.answered,
      reported: held.current.reported,
      listRead: ++statusReads.current,
    });
  };

  /** Reads reviews and their status again. Returns the status now held, or nothing on failure. */
  const reload = async (keepPages = false) => {
    const generation = ++sequence.current;
    const superseded = () => generation !== sequence.current;
    setFailure("");
    setFresh(false);
    setOpenedEvidence(null);
    if (keepPages) setDetail(null);
    else {
      loadedList.current = null;
      setCursor(null);
      requestedCursors.current.clear();
    }
    try {
      const [list, packet] = await Promise.all([
        // A changed selection rechecks the chosen packet and keeps both page positions.
        keepPages
          ? { value: { items, next_cursor: cursor } }
          : settled(readListPage<ReviewRecord>(api, listPath)),
        settled(
          reviewId
            ? api<ReviewRecord>(`/reviews/${reviewId}`)
            : Promise.resolve(null),
        ),
        // Held even when a later reload has taken over: its number decides what it replaces.
        keepPages
          ? reviewId && held.current.reported
            ? readOwnStatus(reviewId, true)
            : undefined
          : readStatusList(true),
      ]);
      if (superseded()) return;
      if ("error" in list) throw list.error;
      const results = appendListItems([], list.value.items, packetId);
      if (!keepPages) await readIfMissing(reviewId ?? results[0]?.packet.id);
      if (superseded()) return;
      if (reviewId) {
        if ("value" in packet && packet.value?.packet?.id === reviewId) {
          const record = packet.value;
          const index = results.findIndex((r) => r.packet.id === reviewId);
          // A direct link can identify a packet outside the selected filter or page.
          if (index !== -1) results[index] = record;
          setDetail({ id: reviewId, available: true, record });
        } else {
          if ("error" in packet && listAccessRefused(packet.error)) {
            clearList();
            setDetail({ id: reviewId, available: false });
            return;
          }
          if (keepPages) throw new Error("This review is unavailable.");
          setDetail({ id: reviewId, available: false });
        }
      }
      setItems((previous) => {
        const recorded = new Map(
          previous
            .filter((item) => item.decision)
            .map((item) => [item.packet.id, item]),
        );
        return results.map((item) => {
          const prior = recorded.get(item.packet.id);
          return !item.decision && prior && prior.packet_digest === item.packet_digest
            ? prior
            : item;
        });
      });
      loadedList.current = listPath;
      setCursor(list.value.next_cursor);
      setFresh(true);
      return held.current;
    } catch {
      if (generation === sequence.current) {
        clearList();
        setFailure(
          "Reviews could not be refreshed. Reconnect and refresh before deciding. Your reason is retained.",
        );
      }
    } finally {
      if (generation === sequence.current) setLoading(false);
    }
  };
  const loadMore = cursor
    ? () =>
        work("Loading reviews", async () => {
          const generation = sequence.current;
          try {
            const statusStart = statusCursor.current;
            const number = ++statusReads.current;
            const [page, extra] = await Promise.all([
              readListPage<ReviewRecord>(
                api,
                listPath,
                cursor,
                requestedCursors.current,
              ),
              statusStart
                ? settled(
                    readListPage<{ review_id: string }>(
                      api,
                      statusPath,
                      statusStart,
                      requestedStatuses.current,
                    ),
                  )
                : null,
            ]);
            if (generation !== sequence.current) return;
            if (statusStart && extra && number > held.current.listRead) {
              if ("error" in extra) throw extra.error;
              requestedStatuses.current.add(statusStart);
              statusCursor.current = extra.value.next_cursor;
              let next = held.current;
              for (const entry of extra.value.items) {
                if (typeof entry?.review_id === "string")
                  next = afterOwnRead(
                    next,
                    entry.review_id,
                    { value: entry },
                    number,
                    sinceOpened,
                  );
              }
              hold(next);
            }
            requestedCursors.current.add(cursor);
            setItems((current) =>
              appendListItems(current, page.items, packetId),
            );
            setCursor(page.next_cursor);
          } catch {
            if (generation === sequence.current) {
              clearList();
              setFailure(
                "Reviews could not be loaded. Refresh reviews to start again.",
              );
            }
          }
        })
    : undefined;
  useEffect(() => {
    if (!activeView) {
      loadedList.current = null;
      setFresh(false);
      setLoading(true);
      return;
    }
    void reload(
      !!reviewId &&
        loadedList.current === listPath &&
        items.some((item) => item.packet.id === reviewId),
    );
    return () => {
      sequence.current++;
    };
  }, [activeView, reviewId, listPath]);
  const decisionId = active?.decision?.id;
  useEffect(() => {
    if (acknowledgedDecision.current !== decisionId) return;
    acknowledgedDecision.current = null;
    if (activeView) recordedDecisionRef.current?.focus();
  }, [activeView, decisionId]);

  // When a deadline passes the controls stop offering a decision at once, and the status is
  // read again for the reason. A deadline passes by the server's time, measured from when its
  // entry arrived, whatever the viewer's own clock says.
  const upcoming = nextDeadline(statuses.entries.values(), sinceOpened);
  useEffect(() => {
    if (!activeView || upcoming === null) return;
    const timer = setTimeout(
      () => {
        setDeadlinesPassed((count) => count + 1);
        if (sinceOpened() < upcoming) return;
        void readStatusList().then(() => readIfMissing(selectedNow.current));
      },
      // A delay longer than a timer can hold wakes early and is set again.
      Math.min(upcoming - sinceOpened(), 2 ** 31 - 1),
    );
    return () => clearTimeout(timer);
  }, [activeView, upcoming, deadlinesPassed]);

  const checkedStatus = (item?: ReviewRecord) =>
    item?.status === "pending"
      ? reviewerStatus(knownStatus(statuses, item.packet.id), sinceOpened)
      : null;
  const checked = checkedStatus(active);
  const overdue = (item: ReviewRecord) => {
    const entry = statuses.entries.get(item.packet.id);
    return (
      item.status === "pending" &&
      (filter === "attention" ||
        (entry &&
          packetExpired(
            entry.decide_by ?? item.packet.expires_at,
            entry,
            sinceOpened,
          )))
    );
  };
  /** The list shows a deadline only for a review that can still be decided. */
  const openDeadline = (item: ReviewRecord) => {
    const status = checkedStatus(item);
    return status && !status.blocked ? status.deadline : null;
  };
  // What stops any decision on this review, a replay of an earlier one included.
  const reviewBlocked = !canReview
    ? "This identity can read packets but cannot decide. Use an authorized reviewer fixture."
    : active?.packet.submitter === subject
      ? returnedWords.ownProposal
      : checked?.blocked
        ? checked.blocked
        : active &&
            packetExpired(
              active.packet.expires_at,
              knownStatus(statuses, active.packet.id),
              sinceOpened,
            )
          ? "This packet has expired. Start a new run with current evidence."
          : active &&
              decisionReplay &&
              statuses.reported &&
              !confirmedSince(statuses, active.packet.id, decisionReplay.after)
            ? "This review's status has not been checked since the decision was sent. Refresh reviews before replaying it."
            : !fresh
              ? "Refresh this inbox before deciding."
              : "";
  const blockedReason =
    reviewBlocked ||
    (guardedDecision && !businessCase.snapshot
      ? "Refresh the case to verify current eligibility."
      : guardedDecision &&
          businessCase.snapshot?.current_run?.run_id !== active.packet.run_id
        ? "This assessment is historical. Open the current assessment to record a decision."
        : guardedDecision && !businessCase.snapshot?.source_fresh
          ? "The case source is stale or incomplete. Review requires a current source dossier."
          : "");

  /**
   * Reads one review's status immediately before a decision is sent. Returns why the decision
   * cannot be sent, or nothing. A server that does not report review status is not asked.
   */
  const blockedBeforeSending = async (id: string) => {
    if (!held.current.reported) return null;
    const number = await readOwnStatus(id);
    // Only this read, or a newer one, counts as having checked the review.
    const known = confirmedSince(held.current, id, number - 1)
      ? knownStatus(held.current, id)
      : "unchecked";
    return reviewerStatus(known, sinceOpened).blocked;
  };

  const decide = async (
    decision: "approve" | "reject",
    replay?: DecisionRequest,
  ) => {
    if (
      !activeView ||
      !active ||
      active.status !== "pending" ||
      (!replay && Boolean(blockedReason || decisionReplay)) ||
      (replay && Boolean(reviewBlocked)) ||
      busy
    )
      return;
    if (!replay && !reason.trim()) {
      setDraft(selected, reason, true);
      reasonRef.current?.focus();
      return;
    }
    setDraft(selected, reason);
    const fingerprint = JSON.stringify([
      active.packet.id,
      active.packet_digest,
      decision,
      reason,
    ]);
    const key = requests.current.get(fingerprint) || crypto.randomUUID();
    requests.current.set(fingerprint, key);
    const body: DecisionRequest = replay ?? {
      packet_digest: active.packet_digest,
      decision,
      reason,
      idempotency_key: key,
    };
    await work("Recording decision", async () => {
      const blocked = await blockedBeforeSending(active.packet.id);
      if (blocked) throw new Error(blocked);
      let result: ReviewRecord;
      try {
        result = await api<ReviewRecord>(
          `/reviews/${active.packet.id}/decisions`,
          "POST",
          body,
        );
      } catch (error) {
        const code =
          error instanceof StudioRequestError ? error.code : undefined;
        if (
          guardedDecision &&
          (!(error instanceof StudioRequestError) ||
            error.outcome === "unknown")
        ) {
          // The decision may have been recorded. Its reason and request key are kept, and the
          // replay is offered only once the review's status has been read again.
          const after = statusReads.current;
          setDecisionReplays((current) => ({
            ...current,
            [active.packet_digest]: { request: body, after },
          }));
          void reload();
          throw error;
        }
        if (guardedDecision)
          setDecisionReplays((current) =>
            Object.fromEntries(
              Object.entries(current).filter(
                ([digest]) => digest !== active.packet_digest,
              ),
            ),
          );
        else if (!refusalWords(code)) throw error;
        // A refusal for a version that is not active, old evidence or an expired review is
        // explained in plain words once the status has been read again. The typed reason is kept.
        const after = await reload();
        const explained = refusalWords(
          code,
          after?.entries.get(active.packet.id)?.release_status,
        );
        throw explained ? new Error(explained) : error;
      }
      acknowledgedDecision.current = result.decision?.id ?? null;
      setDetail((previous) =>
        previous?.id === result.packet.id
          ? { ...previous, record: result }
          : previous,
      );
      setItems((old) =>
        old.map((item) =>
          item.packet.id === result.packet.id ? result : item,
        ),
      );
      requests.current.delete(fingerprint);
      if (guardedDecision)
        setDecisionReplays((current) =>
          Object.fromEntries(
            Object.entries(current).filter(
              ([digest]) => digest !== active.packet_digest,
            ),
          ),
        );
      setDraft(active.packet.id, "");
    });
  };
  return (
    <section className="review-workspace" aria-label="Review inbox">
      <PageHeader
        title="Review inbox"
        description="Inspect proposals and source evidence for version 1 pricing reviews and other workflow types."
      />
      <div className="page-toolbar">
        <Choice
          label="Review status"
          value={filter}
          items={reviewStatuses}
          onChange={(next) => {
            if (next === filter) return;
            sequence.current++;
            setLoading(true);
            setFresh(false);
            setCursor(null);
            setItems([]);
            setDetail(null);
            setFilter(next);
            if (reviewId) onSelect("");
          }}
        />
        <Button
          variant="outline"
          aria-disabled={!!busy || loading}
          className="aria-disabled:opacity-50"
          onClick={() => {
            if (busy || loading) return;
            void work("Refreshing reviews", async () => {
              await reload();
            });
          }}
        >
          <RefreshCw size={15} aria-hidden="true" /> Refresh reviews
        </Button>
      </div>
      {activeView && !reviewId && <ReviewPacketPreview />}
      {failure && (
        <p role="alert" className="review-error">
          {failure}
        </p>
      )}
      {detailUnavailable && !loading && !failure && (
        <p role="alert" className="review-error">
          This review could not be opened with the current workspace and
          identity.
        </p>
      )}
      {!loading && !active && items.length === 0 && (
        <LoadMore load={loadMore} disabled={!!busy || !fresh} />
      )}
      {loading ? (
        <p role="status" className="review-empty">
          Loading review packets…
        </p>
      ) : items.length === 0 && !active ? (
        !cursor &&
        !failure &&
        !detailUnavailable && (
          <div className="review-empty list-empty">
            <WorkflowGlyph kind="review" size={24} />
            <h3>
              {filter === "all"
                ? "No review packets in this list"
                : "No matching review packets"}
            </h3>
          </div>
        )
      ) : (
        <div className="review-layout">
          <nav className="review-list" aria-label="Review packets">
            <div className="review-list-header">
              <h3>Packets</h3>
              <span>
                {pendingCount} pending{cursor ? " loaded" : ""}
              </span>
            </div>
            {items.map((item) => (
              <button
                key={item.packet.id}
                type="button"
                disabled={!!busy}
                className={selected === item.packet.id ? "selected" : ""}
                aria-current={selected === item.packet.id ? "true" : undefined}
                onClick={() => {
                  focusChosenPacket.current = true;
                  onSelect(item.packet.id);
                }}
              >
                <span className="review-list-item-title">
                  <strong>{item.packet.workflow_id}</strong>
                  <ReviewStatus status={item.status} />
                </span>
                <span className="review-list-item-meta">
                  <span>{item.packet.submitter}</span>
                  <time
                    dateTime={item.packet.created_at}
                    title={item.packet.created_at}
                  >
                    {reviewTime.format(new Date(item.packet.created_at))} UTC
                  </time>
                </span>
                {overdue(item) && (
                  <strong className="review-list-item-meta">Overdue</strong>
                )}
                {openDeadline(item) && (
                  <span className="review-list-item-meta">
                    {openDeadline(item)}
                  </span>
                )}
                {requestValues(item.packet).length > 0 && (
                  <span
                    className="review-list-item-meta review-list-item-request"
                    aria-label="Request"
                  >
                    {requestValues(item.packet).map(([name, value]) => (
                      <span key={name}>
                        {name} {String(value)}
                      </span>
                    ))}
                  </span>
                )}
                <code title={item.packet.id}>{item.packet.id}</code>
              </button>
            ))}
            <LoadMore load={loadMore} disabled={!!busy || !fresh} />
          </nav>
          {!detailReady && !failure && (
            <p role="status" className="review-empty">
              Opening review packet…
            </p>
          )}
          {active && (
            <article
              className="review-packet"
              aria-label="Selected review packet"
            >
              <header className="review-packet-header">
                <h3 ref={packetHeadingRef} tabIndex={-1}>
                  {active.packet.workflow_id}
                </h3>
                <ReviewStatus status={active.status} />
                <dl className="review-packet-context">
                  <div>
                    <dt>Submitted by</dt>
                    <dd>{active.packet.submitter}</dd>
                  </div>
                  <div>
                    <dt>Expires (UTC)</dt>
                    <dd>
                      <time dateTime={active.packet.expires_at}>
                        {reviewTime.format(new Date(active.packet.expires_at))}
                      </time>
                    </dd>
                  </div>
                </dl>
                {checked?.deadline && (
                  <p className="review-packet-context">
                    <time
                      dateTime={
                        statuses.entries.get(active.packet.id)?.decide_by ?? ""
                      }
                    >
                      {checked.deadline}
                    </time>
                  </p>
                )}
              </header>
              {guardedDecision && (
                <AcrCaseState {...businessCase} runId={active.packet.run_id} />
              )}
              {activeView && fresh && canReview && (
                <EvidenceChanges api={api} reviewId={active.packet.id} />
              )}
              <section
                className="review-proposal"
                aria-labelledby="proposal-title"
              >
                <h4 id="proposal-title">
                  <ClipboardList size={16} aria-hidden="true" /> Exact proposal
                </h4>
                {guardedDecision ? (
                  <>
                    <AcrBusinessEvidence fields={active.packet.fields} />
                    {pricing &&
                      active.packet.origins.ai_summary === "ai_draft" &&
                      typeof active.packet.fields.ai_summary === "string" && (
                        <ReviewPacketField
                          label="Request summary"
                          origin="AI draft"
                          value={active.packet.fields.ai_summary}
                        />
                      )}
                    {missingDraftNote(pricing, active.packet) && (
                      <p className="section-description" role="note">
                        {missingDraftNote(pricing, active.packet)}
                      </p>
                    )}
                    <details className="review-evidence acr-exact-fields">
                      <summary>Exact field values and origins</summary>
                      <pre
                        className="code-block"
                        tabIndex={0}
                        aria-label="Exact packet fields and origins"
                      >
                        {JSON.stringify(
                          {
                            fields: active.packet.fields,
                            origins: active.packet.origins,
                          },
                          null,
                          2,
                        )}
                      </pre>
                    </details>
                  </>
                ) : (
                  <div className="review-proposal-fields">
                    {Object.entries(active.packet.fields).map(
                      ([key, value]) => (
                        <ReviewPacketField
                          key={key}
                          label={key}
                          origin={
                            active.packet.origins[key] === "ai_draft"
                              ? "AI draft"
                              : active.packet.origins[key].replaceAll("_", " ")
                          }
                          value={value}
                        />
                      ),
                    )}
                  </div>
                )}
              </section>
              <div className="review-disclosures" key={active.packet.id}>
                {activeView && fresh && (
                  <ReviewAttachments
                    key={JSON.stringify([subject, active.packet.id])}
                    api={api}
                    reviewId={active.packet.id}
                  />
                )}
                <details className="review-evidence">
                  <summary>
                    <ReceiptText size={15} aria-hidden="true" /> Source receipts
                    ({Object.keys(active.packet.receipt_digests).length})
                  </summary>
                  {Object.entries(active.packet.receipt_digests).map(
                    ([id, hash]) => (
                      <div className="review-evidence-row" key={id}>
                        <Button
                          variant="outline"
                          disabled={!!busy}
                          aria-current={
                            evidence?.id === id ? "true" : undefined
                          }
                          onClick={() =>
                            void work("Loading evidence", async () => {
                              const generation = sequence.current;
                              const receipt = await api<Receipt>(
                                `/runs/${active.packet.run_id}/evidence/${id}`,
                              );
                              if (generation !== sequence.current) return;
                              setOpenedEvidence({
                                packet: active.packet.id,
                                receipt,
                              });
                            })
                          }
                        >
                          {id}
                        </Button>
                        <dl className="review-evidence-digest">
                          <dt>Receipt digest</dt>
                          <dd>
                            <code>{hash}</code>
                          </dd>
                        </dl>
                      </div>
                    ),
                  )}
                  {evidence && (
                    <div className="review-evidence-body">
                      <h4>{evidence.operation_id}</h4>
                      <p className="review-evidence-meta">
                        <span>Verified</span>
                        <time dateTime={evidence.captured_at}>
                          Captured{" "}
                          {reviewTime.format(new Date(evidence.captured_at))}{" "}
                          UTC
                        </time>
                      </p>
                      <pre
                        className="code-block"
                        tabIndex={0}
                        aria-label="Source receipt JSON"
                      >
                        {JSON.stringify(evidence, null, 2)}
                      </pre>
                    </div>
                  )}
                </details>
                <details className="review-packet-details">
                  <summary>
                    <FileJson size={15} aria-hidden="true" /> Packet details
                  </summary>
                  <dl className="review-metadata">
                    <div>
                      <dt>Packet ID</dt>
                      <dd>
                        <code>{active.packet.id}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Run ID</dt>
                      <dd>
                        <code>{active.packet.run_id}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Review step</dt>
                      <dd>
                        <code>{active.packet.node_id}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Submitted (UTC)</dt>
                      <dd>
                        <time dateTime={active.packet.created_at}>
                          {reviewTime.format(
                            new Date(active.packet.created_at),
                          )}
                        </time>
                      </dd>
                    </div>
                    <div>
                      <dt>Published release</dt>
                      <dd>
                        <code>{active.packet.release_id}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Release digest</dt>
                      <dd>
                        <code>{active.packet.release_digest}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Exact expiry (UTC)</dt>
                      <dd>
                        {new Date(active.packet.expires_at).toISOString()}
                      </dd>
                    </div>
                  </dl>
                </details>
              </div>
              {active.decision ? (
                <div
                  className="review-decision"
                  data-status={active.status}
                  role="status"
                >
                  {active.status === "approved" ? (
                    <CheckCheck size={20} aria-hidden="true" />
                  ) : (
                    <X size={20} aria-hidden="true" />
                  )}
                  <div className="review-decision-body">
                    <h4 ref={recordedDecisionRef} tabIndex={-1}>
                      {business
                        ? active.status === "approved"
                          ? active.packet.fields.recommendation === "return"
                            ? "Return for changes approved"
                            : "Continue approved"
                          : returnedWords.recordedAssessment
                        : active.status === "approved"
                          ? "Approval recorded"
                          : returnedWords.recorded}
                    </h4>
                    <dl className="review-decision-meta">
                      <div>
                        <dt>Reviewed by</dt>
                        <dd>{active.decision.reviewer}</dd>
                      </div>
                      <div>
                        <dt>Recorded (UTC)</dt>
                        <dd>
                          <time
                            dateTime={active.decision.decided_at}
                            title={active.decision.decided_at}
                          >
                            {reviewTime.format(
                              new Date(active.decision.decided_at),
                            )}
                          </time>
                        </dd>
                      </div>
                    </dl>
                    <p className="review-decision-reason">
                      {active.decision.reason}
                    </p>
                    <p className="section-description">
                      {guardedDecision && active.status === "rejected"
                        ? "This assessment ended without publishing its proposal."
                        : "Check run history for the execution outcome."}
                    </p>
                    <dl className="review-decision-reference">
                      <dt>Decision ID</dt>
                      <dd>
                        <code>{active.decision.id}</code>
                      </dd>
                    </dl>
                  </div>
                </div>
              ) : active.status === "pending" && pricing && !canReview ? (
                <p className="review-decision-description">{blockedReason}</p>
              ) : active.status === "pending" ? (
                <form
                  className="review-decision-form"
                  aria-labelledby="review-decision-title"
                  noValidate
                  onSubmit={(event) => {
                    event.preventDefault();
                    void decide("approve");
                  }}
                >
                  <h4
                    id="review-decision-title"
                    className="review-decision-heading"
                  >
                    <WorkflowGlyph kind="review" size={16} /> Record a decision
                  </h4>
                  {blockedReason && (
                    <p
                      id="review-decision-access"
                      className="review-decision-description"
                    >
                      {blockedReason}
                    </p>
                  )}
                  <div className="review-decision-label">
                    <label className="field-label" htmlFor="review-reason">
                      Decision reason
                    </label>
                    <span aria-hidden="true">Required</span>
                  </div>
                  <Textarea
                    ref={reasonRef}
                    id="review-reason"
                    className="resize-none disabled:opacity-100"
                    value={reason}
                    maxLength={500}
                    rows={4}
                    disabled={!!busy}
                    readOnly={Boolean(decisionReplay)}
                    aria-required="true"
                    onChange={(event) => setDraft(selected, event.target.value)}
                    aria-invalid={invalid}
                    aria-describedby={
                      blockedReason
                        ? "review-decision-access review-decision-help"
                        : "review-decision-help"
                    }
                  />
                  <p
                    id="review-decision-help"
                    className={invalid ? "review-error" : "section-description"}
                  >
                    {invalid
                      ? "Enter a reason before recording a decision."
                      : "Your decision applies to this exact proposal."}
                  </p>
                  {decisionReplay ? (
                    <div className="review-actions">
                      <p className="section-description">
                        The acknowledgement is unknown. Refresh to check the
                        saved decision or replay the original packet, reason and
                        key.
                      </p>
                      <Button
                        type="button"
                        disabled={!!busy || !!reviewBlocked}
                        onClick={() =>
                          void decide(
                            decisionReplay.request.decision,
                            decisionReplay.request,
                          )
                        }
                      >
                        Replay original decision
                      </Button>
                    </div>
                  ) : (
                    <div className="review-actions">
                      <Button
                        type="submit"
                        disabled={!!busy || !!blockedReason}
                      >
                        <CheckCheck size={16} aria-hidden="true" />{" "}
                        {business
                          ? active.packet.fields.recommendation === "return"
                            ? "Approve return for changes"
                            : "Approve continue"
                          : "Approve packet"}
                      </Button>
                      <Button
                        type="button"
                        variant="outline"
                        disabled={!!busy || !!blockedReason}
                        onClick={() => void decide("reject")}
                      >
                        <X size={16} aria-hidden="true" />{" "}
                        {pricing
                          ? "Return"
                          : business
                            ? returnedWords.pressAssessment
                            : returnedWords.press}
                      </Button>
                    </div>
                  )}
                </form>
              ) : (
                <div className="review-decision" data-status="expired">
                  <Clock3 size={20} aria-hidden="true" />
                  <div className="review-decision-body">
                    <h4>Review expired</h4>
                    <p>
                      Start a new run with current evidence to request another
                      review.
                    </p>
                  </div>
                </div>
              )}
              <footer className="review-packet-footer">
                <dl className="review-packet-digest">
                  <dt>Packet digest</dt>
                  <dd>
                    <code>{active.packet_digest}</code>
                  </dd>
                </dl>
                <Button
                  variant="outline"
                  disabled={!!busy}
                  onClick={() => openRun(active.packet.run_id)}
                >
                  Open run history <ArrowUpRight size={15} aria-hidden="true" />
                </Button>
              </footer>
            </article>
          )}
        </div>
      )}
    </section>
  );
}
