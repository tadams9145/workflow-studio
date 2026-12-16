import { useEffect, useId, useRef, useState } from "react";
import { Download, TriangleAlert } from "lucide-react";
import { StudioRequestError } from "../../packages/workflow-studio-client/src/errors";
import { Button } from "@/components/ui/button";
import { badgeVariants } from "@/components/ui/badge";
import { asBlob, type BinaryDecode } from "./binary-response";
import { PricingEvidence } from "./PricingEvidence";
import { pricingPipeline } from "./type-trace";
import { PricingV2Outline } from "./PricingV2Outline";
import {
  attachmentPath,
  checkStatusWords,
  decisionBody,
  downloadPath,
  isContentRefusal,
  needsRaiserConfirmation,
  pricingV2Root,
  saveAttachment,
  type PricingV2Outline as Outline,
  type PricingV2Packet as Packet,
} from "./pricing-v2";

type Api = <T>(
  path: string,
  method?: string,
  body?: unknown,
  decode?: BinaryDecode<T>,
) => Promise<T>;

// UAT-3 could label a v3 review as v2 during a refresh. A changed digest
// alone cannot prove a repair. Confirm the version against the run outline.
function mayBeRebuilt(read: Packet, previous?: Packet | null) {
  return previous?.type.version === 2 &&
    (previous.freshness.state === "reading_again" || previous.freshness.state === "stale") &&
    read.type.version === 3 && read.digest !== previous.digest;
}

export function packetMatches(
  read: Packet,
  runId: string,
  previous?: Packet | null,
  frozen?: Outline,
) {
  if (read.run.id !== runId || !pricingPipeline(read.type) || !/^[0-9a-f]{64}$/.test(read.digest))
    return false;
  if (!previous) return true;
  if (read.request.request_id !== previous.request.request_id ||
      read.request.resubmission !== previous.request.resubmission)
    return false;
  if (read.type.version === previous.type.version) return true;
  return mayBeRebuilt(read, previous) && frozen?.id === runId &&
    frozen.type_id === read.type.id && frozen.version === read.type.version &&
    frozen.resubmission === read.request.resubmission;
}

export function decisionCurrent(packet: Packet) {
  return packet.run.status === "in_review" && packet.freshness.state === "current" &&
    !packet.version_refusal && (packet.decision_eligibility === "eligible" ||
      packet.decision_eligibility === "confirm_not_raiser" || packet.decision_eligibility === undefined);
}

/**
 * The description of the "Source evidence changed" heading: each changed value before and now.
 * Focus moves to that heading after a re-read replaced the packet, so a screen reader speaks it
 * with the heading. A separate live region was dropped by Orca beside the focus move and alert.
 */
function changeWords(packet: Packet, canDecide: boolean): string {
  const values = (packet.source_changes ?? []).map(
    (change) =>
      `${change.item} ${change.field}: ${change.before ?? "none"} before, ${change.after ?? "none"} now`,
  );
  const steps = packet.freshness.changes.join(", ");
  const next = canDecide ? " Review the current packet before you decide." : "";
  return `${values.length ? values.join("; ") : steps}.${next}`;
}

/**
 * The reviewer's packet for a pricing review, version 2 (lane 9B). Source values sit beside
 * the values extracted from the documents, differences are marked, and every extracted value
 * says where it was found. The shell mounts this panel; the server decides every right.
 */
export function PricingV2Packet({
  api,
  runId,
  refreshes = 0,
  canReview,
  busy,
  work,
}: {
  api: Api;
  runId: string;
  refreshes?: number;
  canReview: boolean;
  busy: string;
  work: (label: string, fn: () => Promise<void>) => Promise<void>;
}) {
  const [packet, setPacket] = useState<Packet | null>(null);
  const [failure, setFailure] = useState("");
  // The same run without its content, for a reader the packet is refused to.
  const [outline, setOutline] = useState<Outline | null>(null);
  const [downloadFailure, setDownloadFailure] = useState("");
  const [confirmed, setConfirmed] = useState(false);
  const [decided, setDecided] = useState("");
  const [reason, setReason] = useState("");
  const [confirmApproval, setConfirmApproval] = useState(false);
  const [reads, setReads] = useState(0);
  // Lane 10A: where focus goes when the next read lands, set by the action that caused it, and
  // what the live region last said. A re-read keeps the packet on screen while it loads.
  const [announcement, setAnnouncement] = useState("");
  // A list refresh must disable decisions immediately, even before the packet
  // effect starts. Keep a typed return reason while the digest is unchanged.
  const [checked, setChecked] = useState({ reads, refreshes });
  const rereading = checked.reads !== reads || checked.refreshes !== refreshes;
  const [replaced, setReplaced] = useState(false);
  // Lane 10A: a decision in flight, and the decision the server last refused. The packet says
  // its own outcome, so no shell busy label is queued behind the focus move and outlives it.
  const [deciding, setDeciding] = useState(false);
  const [refused, setRefused] = useState<"" | "approve" | "return">("");
  const nextRefusal = useRef<{ action: "approve" | "return"; digest: string } | null>(null);
  const pendingFocus = useRef<"open" | "reread" | "check" | null>("open");
  const previousPacket = useRef<Packet | null>(null);
  const confirmShown = useRef(false);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const changesRef = useRef<HTMLHeadingElement>(null);
  const checkRef = useRef<HTMLButtonElement>(null);
  const reasonRef = useRef<HTMLTextAreaElement>(null);
  const keepEditingRef = useRef<HTMLButtonElement>(null);
  const savedRef = useRef<HTMLParagraphElement>(null);
  const ids = useId();
  const reasonHint = `${ids}-reason-hint`;
  const discardNote = `${ids}-discard-note`;
  const changesNote = `${ids}-changes-note`;
  const staleNote = `${ids}-stale-note`;
  const staleNext = `${ids}-stale-next`;
  const versionNote = `${ids}-version-note`;
  const versionNext = `${ids}-version-next`;
  const closedNote = `${ids}-closed-note`;

  useEffect(() => {
    let current = true;
    const refusal = nextRefusal.current;
    nextRefusal.current = null;
    setRefused("");
    setAnnouncement("");
    setFailure("");
    setOutline(null);
    const run = `${pricingV2Root}/runs/${encodeURIComponent(runId)}`;
    api<Packet>(`${run}/packet`)
      .then(async (read) => {
        if (!current) return;
        const previous = previousPacket.current;
        const frozen = mayBeRebuilt(read, previous) ? await api<Outline>(run) : undefined;
        if (!current) return;
        if (!packetMatches(read, runId, previous, frozen))
          throw new Error("The packet does not match this request and type version. Reopen the request to check it.");
        const changed = previous !== null && previous.digest !== read.digest;
        setReplaced(changed);
        if (changed) {
          setConfirmed(false);
          setConfirmApproval(false);
          setReason("");
        }
        previousPacket.current = read;
        setChecked({ reads, refreshes });
        if (refusal && read.run.status === "in_review" && read.digest !== refusal.digest)
          setRefused(refusal.action);
        setPacket(read);
      })
      .catch((error: unknown) => {
        if (!current) return;
        setChecked({ reads, refreshes });
        setPacket(null);
        previousPacket.current = null;
        setReason("");
        setConfirmed(false);
        setConfirmApproval(false);
        setFailure(
          error instanceof Error ? error.message : "The packet could not be read.",
        );
        // Only a refusal of content leads to the outline; any other failure says no more.
        if (isContentRefusal(error))
          api<Outline>(run).then(
            (read) => current && read?.id === runId && setOutline(read),
            () => undefined,
          );
      });
    return () => {
      current = false;
    };
  }, [api, runId, reads, refreshes]);

  useEffect(() => {
    if (!packet) return;
    const target = pendingFocus.current;
    pendingFocus.current = null;
    const reading = packet.freshness.state === "reading_again" || packet.freshness.state === "stale";
    const canDecide =
      packet.run.status === "in_review" &&
      packet.freshness.state !== "closed" &&
      !packet.version_refusal;
    // A Check may return after the version is suspended or the request closes. Announce an
    // unchanged current packet only when it can still take a decision.
    if (target === "check" && canDecide && packet.freshness.state === "current" && !replaced)
      setAnnouncement("The source evidence is current.");
    if (target === "open") headingRef.current?.focus();
    else if (target === "reread" || target === "check") {
      if (canDecide && reading) checkRef.current?.focus();
      else if (canDecide && replaced) changesRef.current?.focus();
      else headingRef.current?.focus();
    }
  }, [packet, replaced]);

  useEffect(() => {
    if (confirmApproval) {
      confirmShown.current = true;
      keepEditingRef.current?.focus();
    } else if (confirmShown.current) {
      confirmShown.current = false;
      reasonRef.current?.focus();
    }
  }, [confirmApproval]);

  useEffect(() => {
    if (decided) savedRef.current?.focus();
  }, [decided]);

  if (failure)
    return (
      <section aria-label="Pricing review packet" className="space-y-3">
        <p role="alert">{failure}</p>
        {outline && <PricingV2Outline run={outline} />}
      </section>
    );
  if (!packet || packet.run.id !== runId) return <p aria-busy="true">Reading the packet…</p>;
  const confirmation = needsRaiserConfirmation(packet);
  const notIndependent = packet.decision_eligibility === "not_independent";
  const inReview = packet.run.status === "in_review" && packet.freshness.state !== "closed";
  // The server explains the version's restriction while the review is open.
  const versionRefusal = inReview ? (packet.version_refusal ?? null) : null;
  const readingAgain = inReview && !versionRefusal &&
    (packet.freshness.state === "reading_again" || packet.freshness.state === "stale");
  const decisionDisabled =
    Boolean(busy) || rereading || !decisionCurrent(packet) || (confirmation && !confirmed);
  const waiting = canReview && inReview && !decided;
  const sourceChanges = packet.source_changes ?? [];
  const decide = (action: "approve" | "return") => {
    if (deciding || decisionDisabled || !waiting) return;
    setAnnouncement("");
    setRefused("");
    // An empty label keeps the shared busy text silent; `deciding` guards the controls instead.
    return work("", async () => {
      setDeciding(true);
      try {
        const result = await api<{ status: string }>(
          `${pricingV2Root}/runs/${encodeURIComponent(runId)}/decision`,
          "POST",
          {
            ...decisionBody(action, packet, confirmed, reason),
            packet_digest: packet.digest,
          },
        );
        setDecided(result.status);
        setReason("");
        setConfirmApproval(false);
      } catch (error) {
        pendingFocus.current = "reread";
        if (error instanceof StudioRequestError && error.code === "review_superseded")
          nextRefusal.current = { action, digest: packet.digest };
        setReads((n) => n + 1);
        setConfirmed(false);
        setConfirmApproval(false);
        throw error;
      } finally {
        setDeciding(false);
      }
    });
  };

  return (
    <section
      aria-label="Pricing review packet"
      aria-busy={rereading || undefined}
      className="space-y-5"
    >
      <p role="status" className="sr-only">
        {announcement}
      </p>
      {packet.evidence.synthetic && (
        <p role="note" className={badgeVariants({ variant: "outline" })}>
          <TriangleAlert aria-hidden="true" className="size-3.5" /> Synthetic
          source data
        </p>
      )}
      <header className="space-y-1">
        <h2
          ref={headingRef}
          tabIndex={-1}
          aria-describedby={
            readingAgain
              ? `${staleNote} ${staleNext}`
              : versionRefusal
                ? `${versionNote} ${versionNext}`
                : packet.run.status === "closed"
                  ? closedNote
                  : undefined
          }
        >
          Request {packet.request.request_id}
        </h2>
        <p className="text-sm text-muted-foreground">
          Pricing type v{packet.type.version} · Resubmission {packet.request.resubmission} · Agreement{" "}
          {packet.request.agreement_id} · Division{" "}
          {packet.request.division ?? "not given"} · Source as of{" "}
          {packet.freshness.as_of}
        </p>
        <p>
          Route: <strong>{packet.route.label}</strong> · Approval level{" "}
          {packet.approval_level}
        </p>
      </header>

      {versionRefusal && (
        // Not a live region: the heading's description says it on focus, and a refused
        // decision is already announced by the shared alert.
        <div className="space-y-1">
          <p id={versionNote}>{versionRefusal.message}</p>
          <p id={versionNext}>
            {packet.freshness.state === "stale" &&
              "The source evidence is too old and is not read again while this version cannot take a decision. "}
            {versionRefusal.code === "release_inactive"
              ? "Approve and Return are unavailable until a release owner activates this version again."
              : "Approve and Return are unavailable for this request."}
          </p>
        </div>
      )}
      {readingAgain && (
        <div role="status">
          <p id={staleNote}>
            {packet.freshness.state === "reading_again"
              ? "The source evidence is too old. Reading the source again."
              : "The source evidence is too old. Check for current evidence before deciding."}
          </p>
          <span id={staleNext} hidden>
            Approve and Return are unavailable until the evidence is current.
            Choose Check for refreshed evidence.
          </span>
          <Button
            ref={checkRef}
            aria-disabled={rereading || undefined}
            variant="outline"
            onClick={() => {
              if (rereading) return;
              pendingFocus.current = "check";
              setAnnouncement("");
              setRefused("");
              setConfirmed(false);
              setConfirmApproval(false);
              setReads((n) => n + 1);
            }}
          >
            Check for refreshed evidence
          </Button>
        </div>
      )}
      {packet.run.status === "expired" && (
        <p role="status">This review expired before a decision.</p>
      )}
      {packet.run.status === "closed" && (
        <p id={closedNote}>
          This review was closed because its version was retired. No decision can be made on it.
        </p>
      )}
      {replaced && !packet.freshness.changes.length && !sourceChanges.length && (
        <h3 ref={changesRef} tabIndex={-1} className="font-medium">
          {refused && "The previous decision was not saved. "}
          The packet changed. No field changes were recorded. Review the current evidence.
        </h3>
      )}
      {(packet.freshness.changes.length > 0 || sourceChanges.length > 0) && (
        <section aria-label="Source evidence changes">
          <h3
            ref={changesRef}
            tabIndex={-1}
            aria-describedby={changesNote}
            className="font-medium"
          >
            Source evidence changed
          </h3>
          <span id={changesNote} hidden>
            {refused &&
              `Your ${refused === "approve" ? "approval" : "return"} was not saved. `}
            {changeWords(packet, inReview && !versionRefusal)}
          </span>
          {waiting && !versionRefusal && (
            <p>{refused && "The previous decision was not saved. "}
              Review the changed evidence before making a new decision.
            </p>
          )}
          <ul>
            {packet.freshness.changes.map((change) => (
              <li key={change}>{change}</li>
            ))}
          </ul>
          {sourceChanges.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <caption className="text-left">Changed source values</caption>
                <thead>
                  <tr>
                    <th scope="col" className="text-left">
                      Item and field
                    </th>
                    <th scope="col" className="text-left">
                      Before
                    </th>
                    <th scope="col" className="text-left">
                      Current
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {sourceChanges.map((change, index) => (
                    <tr key={`${change.item}:${change.field}:${index}`}>
                      <th scope="row" className="text-left">
                        {change.item} · {change.field}
                      </th>
                      <td>{change.before ?? "—"}</td>
                      <td>{change.after ?? "—"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      <PricingEvidence key={packet.digest} packet={packet} decided={decided} />

      <section aria-label="Checks">
        <h3 className="font-medium">Checks</h3>
        <ul className="grid gap-1 sm:grid-cols-2">
          {packet.checks.map((check) => (
            <li key={check.rule}>
              {check.rule}: {checkStatusWords(check)}
            </li>
          ))}
        </ul>
      </section>

      {packet.notes.length > 0 && (
        <section aria-label="Notes">
          <h3 className="font-medium">Notes</h3>
          <ul className="list-disc pl-5">
            {packet.notes.map((note) => (
              <li key={note}>{note}</li>
            ))}
          </ul>
        </section>
      )}

      <section aria-label={packet.draft ? packet.draft.label : "No AI draft"}>
        <h3 className="font-medium">
          {packet.draft ? packet.draft.label : "No AI draft"}
        </h3>
        {packet.draft?.model && <p>Model: {packet.draft.model}</p>}
        {packet.draft && (
          <ul className="list-disc pl-5">
            {packet.draft.sentences.map((sentence, index) => (
              <li key={`${sentence.finding}-${index}`}>{sentence.text}</li>
            ))}
          </ul>
        )}
      </section>

      <section aria-label="Attachments">
        <h3 className="font-medium">Attachments</h3>
        {packet.attachments.length === 0 ? (
          <p>No attachments.</p>
        ) : (
          <ul>
            {packet.attachments.map((attachment) => (
              <li key={attachment.attachment_id}>
                <a
                  href={downloadPath(runId, attachment.attachment_id)}
                  download={attachment.name}
                  onClick={(event) => {
                    event.preventDefault();
                    setDownloadFailure("");
                    const path = attachmentPath(
                      runId,
                      attachment.attachment_id,
                    );
                    void saveAttachment(
                      () => api<Blob>(path, "GET", undefined, asBlob),
                      attachment.name,
                    ).catch(() =>
                      setDownloadFailure(
                        `${attachment.name} could not be downloaded.`,
                      ),
                    );
                  }}
                >
                  <Download aria-hidden="true" className="inline size-3.5" />{" "}
                  {attachment.name}
                </a>
                {!attachment.read && " (not read by the extraction)"}
              </li>
            ))}
          </ul>
        )}
        {downloadFailure && <p role="alert">{downloadFailure}</p>}
      </section>

      {waiting && !versionRefusal && notIndependent && (
        <p role="status">Another reviewer must decide this request.</p>
      )}
      {waiting &&
        !versionRefusal &&
        !notIndependent &&
        packet.decision_eligibility !== "not_reviewer" && (
          <section aria-label="Decision" className="space-y-2">
            {confirmation && (
              <label className="flex items-center gap-2">
                <input
                  type="checkbox"
                  checked={confirmed}
                  onChange={(event) => setConfirmed(event.target.checked)}
                />
                I confirm that I did not raise this request.
              </label>
            )}
            <label className="grid gap-1 text-sm">
              Reason for return
              <textarea
                ref={reasonRef}
                className="rounded-md border p-2"
                maxLength={500}
                aria-describedby={reasonHint}
                value={reason}
                onChange={(event) => setReason(event.target.value)}
              />
            </label>
            <p id={reasonHint} className="text-xs text-muted-foreground">
              Required to return the request. Approve does not send it.
            </p>
            <div className="flex gap-2">
              <Button
                disabled={decisionDisabled || confirmApproval}
                onClick={() => {
                  if (deciding) return;
                  if (reason.trim()) setConfirmApproval(true);
                  else void decide("approve");
                }}
                aria-disabled={deciding || undefined}
              >
                Approve
              </Button>
              <Button
                variant="outline"
                disabled={decisionDisabled || !reason.trim()}
                onClick={() => void decide("return")}
                aria-disabled={deciding || undefined}
              >
                Return
              </Button>
            </div>
            {confirmApproval && (
              <div
                role="group"
                aria-label="Confirm approval"
                aria-describedby={discardNote}
                className="space-y-2"
                onKeyDown={(event) => {
                  if (event.key === "Escape") {
                    event.preventDefault();
                    if (!deciding) setConfirmApproval(false);
                  }
                }}
              >
                <p id={discardNote}>Approving will discard the return reason.</p>
                <div className="flex flex-wrap gap-2">
                  <Button
                    ref={keepEditingRef}
                    type="button"
                    variant="outline"
                    aria-disabled={deciding || undefined}
                    onClick={() => {
                      if (!deciding) setConfirmApproval(false);
                    }}
                  >
                    Keep editing
                  </Button>
                  <Button
                    type="button"
                    disabled={decisionDisabled}
                    aria-disabled={deciding || undefined}
                    onClick={() => void decide("approve")}
                  >
                    Approve and discard reason
                  </Button>
                </div>
              </div>
            )}
          </section>
        )}
      {decided && (
        <p ref={savedRef} role="status" tabIndex={-1}>
          Decision saved: {decided}.
        </p>
      )}
    </section>
  );
}
