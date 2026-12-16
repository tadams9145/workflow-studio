import { useEffect, useRef, useState } from "react";
import { RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { BinaryDecode } from "./binary-response";
import { LoadMore } from "./common/LoadMore";
import { usePagedList } from "./common/usePagedList";
import { reviewListPath } from "./common/list-paging";
import { PricingV2Packet } from "./PricingV2Packet";
import { pricingV2Root, type PricingV2InboxRow } from "./pricing-v2";

type Waiting = PricingV2InboxRow & { overdue?: boolean };
const rowId = (row: Waiting) => row.id;

type Api = <T>(
  path: string,
  method?: string,
  body?: unknown,
  decode?: BinaryDecode<T>,
) => Promise<T>;

/** What a person is told after choosing Refresh: how many reviews now wait, including none. */
export function refreshWords(count: number): string {
  if (count === 0) return "Refreshed. No pricing review is waiting for you.";
  return count === 1
    ? "Refreshed. 1 pricing review is waiting for you."
    : `Refreshed. ${count} pricing reviews are waiting for you.`;
}

/**
 * Pricing review requests, version 2, waiting for this reviewer (lane 9B). The server lists only
 * runs whose content the reviewer may read; opening one shows its packet.
 */
export function PricingV2Inbox({
  api,
  canReview,
  runId,
  onSelect,
  busy,
  work,
}: {
  api: Api;
  canReview: boolean;
  runId?: string;
  onSelect: (id: string) => void;
  busy: string;
  work: (label: string, fn: () => Promise<void>) => Promise<void>;
}) {
  const [attention, setAttention] = useState(false);
  const [reads, setReads] = useState(0);
  const [refreshes, setRefreshes] = useState(0);
  const inbox = usePagedList(
    api,
    reviewListPath(`${pricingV2Root}/inbox`, attention ? "attention" : "all"),
    `${reads}:${refreshes}`,
    rowId,
    canReview,
  );
  const rows = inbox.items;
  // Lane 10A: only a read the person asked for with Refresh is announced, once, when it lands.
  // Reads after opening a packet or deciding stay silent; the packet announces those itself.
  // Each result is a new node (its key), so the same result read again is still an addition
  // a screen reader speaks; clearing alone was missed by Orca when the read came back quickly.
  const [announcement, setAnnouncement] = useState({ text: "", key: 0 });
  const refreshRequested = useRef(false);

  useEffect(() => {
    if (!canReview || inbox.loading || !refreshRequested.current) return;
    refreshRequested.current = false;
    if (inbox.error) return;
    setAnnouncement((last) => ({
      text:
        inbox.loadMore || attention
          ? `Refreshed. ${rows.length} matching pricing reviews loaded.`
          : refreshWords(rows.length),
      key: last.key + 1,
    }));
  }, [
    canReview,
    inbox.loading,
    inbox.error,
    inbox.loadMore,
    attention,
    rows.length,
  ]);

  if (!canReview && !runId) return null;
  return (
    <section aria-label="Pricing reviews, version 2" className="space-y-3 py-4">
      <div className="flex items-center justify-between">
        <h2>Pricing reviews (version 2)</h2>
        {canReview && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => {
              setAnnouncement((last) => ({ text: "", key: last.key }));
              refreshRequested.current = true;
              setRefreshes((n) => n + 1);
            }}
          >
            <RefreshCw aria-hidden="true" className="size-3.5" /> Refresh
          </Button>
        )}
      </div>
      {canReview && (
        <p role="status" className="sr-only">
          {announcement.text && (
            <span key={announcement.key}>{announcement.text}</span>
          )}
        </p>
      )}
      {canReview && (
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={attention}
            onChange={(event) => {
              refreshRequested.current = false;
              setAttention(event.target.checked);
            }}
          />
          Needs attention
        </label>
      )}
      {inbox.error && (
        <p role="alert">The pricing review inbox could not be read.</p>
      )}
      {canReview && rows && rows.length > 0 && (
        <ul aria-label="Waiting pricing reviews" className="space-y-1">
          {rows.map((row) => (
            <li key={row.id}>
              <button
                type="button"
                aria-current={row.id === runId ? "true" : undefined}
                className="underline-offset-2 hover:underline"
                onClick={() => onSelect(row.id)}
              >
                Request {row.request_id} · resubmission {row.resubmission} ·{" "}
                {row.route.label}
                {row.overdue && (
                  <strong className="ml-2">
                    Overdue · Evidence needs refreshing
                  </strong>
                )}
              </button>
            </li>
          ))}
        </ul>
      )}
      <LoadMore
        label="Load more pricing reviews"
        load={inbox.loadMore}
        disabled={inbox.loading || !!busy}
      />
      {runId && !inbox.refused && (
        <PricingV2Packet
          key={runId}
          api={api}
          runId={runId}
          refreshes={refreshes}
          canReview={canReview}
          busy={busy}
          work={async (label, fn) => {
            await work(label, fn);
            setReads((n) => n + 1);
          }}
        />
      )}
    </section>
  );
}
