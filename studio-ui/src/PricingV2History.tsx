import { useEffect, useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { LoadMore } from "./common/LoadMore";
import { usePagedList } from "./common/usePagedList";
import { ContentReads } from "./ContentReads";
import { PricingV2Outline } from "./PricingV2Outline";
import {
  pricingV2Root,
  runStatusWords,
  type PricingV2Outline as Outline,
} from "./pricing-v2";

const runId = (row: Outline) => row.id;

export function PricingV2History({
  api,
  canAudit = false,
}: {
  api: <T>(path: string) => Promise<T>;
  canAudit?: boolean;
}) {
  const [requested, setRequested] = useState(false);
  const history = usePagedList(
    api,
    `${pricingV2Root}/runs`,
    "",
    runId,
    requested,
  );
  const heading = useRef<HTMLHeadingElement>(null);

  useEffect(() => {
    if (requested) heading.current?.focus();
  }, [requested]);

  if (!requested)
    return (
      <Button type="button" variant="ghost" onClick={() => setRequested(true)}>
        Show pricing run history
      </Button>
    );
  return (
    <section
      aria-label="Pricing run history, version 2"
      className="space-y-3 py-4"
    >
      <div className="flex items-center justify-between">
        <h2 ref={heading} tabIndex={-1}>
          Pricing run history (version 2)
        </h2>
        <Button
          type="button"
          variant="ghost"
          onClick={() => void history.refresh()}
        >
          Refresh pricing history
        </Button>
      </div>
      {history.error && (
        <p role="alert">Pricing run history could not be read.</p>
      )}
      {history.items.map((run) => (
        <details key={run.id} className="rounded-md border p-3">
          <summary>
            {run.workflow_id} · {runStatusWords(run.status)} · {run.id}
          </summary>
          <PricingV2Outline run={run} />
          {canAudit && <ContentReads api={api} runId={run.id} />}
        </details>
      ))}
      <LoadMore
        label="Load more pricing runs"
        load={history.loadMore}
        disabled={history.loading}
      />
    </section>
  );
}
