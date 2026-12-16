import { PricingRunDetails } from "@/PricingRunDetails";
import { PricingV2Requests } from "@/PricingV2Requests";
import { historyKind } from "@/type-run";
import { ChevronRight, History, RefreshCw } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import { Choice } from "@/components/ui/field";
import { PageHeader } from "@/components/PageHeader";
import { useState } from "react";
import type { Run } from "@/types";
import { LoadMore } from "@/common/LoadMore";
import { filterList } from "@/common/list-paging";
import { usePagedList } from "@/common/usePagedList";
import { RunInspector } from "@/common/RunInspector";
import { runStates } from "@/common/run-status";
import { utc } from "@/common/run-status";
import type { WorkspaceState } from "@/useStudioWorkspace";
import { RunOutlineView } from "@/RunOutline";
import { ContentReads } from "@/ContentReads";

const runId = (run: Run) => run.id;
const statuses = [
  { label: "All statuses", value: "all" },
  ...Object.entries(runStates).map(([value, status]) => ({
    label: status.label,
    value,
  })),
];

export default function RunHistoryView({
  api,
  busy,
  canAudit,
  canSubmit,
  historyHeading,
  historyRead,
  initialHistory,
  inspect,
  navigate,
  openRunHistory,
  pricingHistoryChecked,
  pricingHistoryRelease,
  receipt,
  receiptStepSelection,
  routeRunId,
  routeStepId,
  routedReceiptId,
  routedStep,
  run,
  reviewIdentity,
  setHistoryType,
  refreshRun,
  typeCatalog,
  unavailableReceipt,
  unavailableRun,
  withheldRun,
  work,
}: WorkspaceState["history"]) {
  const [status, setStatus] = useState("all");
  // Run history's Refresh also reads the version 2 panel again (lane 9B).
  const [pricingRefreshes, setPricingRefreshes] = useState(0);
  const history = usePagedList<Run>(
    api,
    filterList("/runs", status === "all" ? "" : status),
    reviewIdentity,
    runId,
    true,
    undefined,
    historyRead,
  );
  const items =
    history.loading && !history.items.length && status === "all"
      ? initialHistory
      : history.items;
  const emptyMessage =
    status === "all" ? "No runs in this list" : "No runs match this status";
  const listMessage =
    items.length || history.error || history.loadMore
      ? ""
      : history.loading
        ? "Loading runs…"
        : emptyMessage;
  return (
    <>
      <PricingV2Requests
        key={reviewIdentity}
        api={api}
        canSubmit={canSubmit}
        canAudit={canAudit}
        busy={busy}
        work={work}
        refreshes={pricingRefreshes}
      />
      <section className="history-page" aria-labelledby="history-heading">
        <PageHeader
          ref={historyHeading}
          id="history-heading"
          tabIndex={-1}
          title="Run history"
          description="Inspect version 1 pricing runs and runs from other workflow types without querying their sources again."
        />
        <div className="page-toolbar">
          <Choice
            label="Run status"
            value={status}
            onChange={setStatus}
            items={statuses}
          />
          <Button
            variant="outline"
            disabled={!!busy}
            aria-disabled={history.loading}
            className="aria-disabled:opacity-50"
            onClick={() => {
              if (history.loading) return;
              setPricingRefreshes((n) => n + 1);
              void history.refresh();
            }}
          >
            <RefreshCw size={15} aria-hidden="true" /> Refresh
          </Button>
        </div>
        {history.error && (
          <p role="alert" className="run-empty">
            {history.error}
          </p>
        )}
        <div
          role="status"
          aria-atomic="true"
          className={listMessage ? "list-empty" : undefined}
        >
          {listMessage && !history.loading && <History aria-hidden="true" />}
          <span className={history.loading ? undefined : "font-medium"}>
            {listMessage}
          </span>
        </div>
        {items.length > 0 && (
          <div className="history-list">
            {items.map((item) => {
              const displayedStatus =
                run?.id === item.id ? run.status : item.status;
              const current = (routeRunId || run?.id) === item.id;
              const {
                label,
                tone,
                icon: StatusIcon,
              } = runStates[displayedStatus];
              return (
                <button
                  type="button"
                  className={`history-row${current ? " selected" : ""}`}
                  key={item.id}
                  disabled={!!busy}
                  aria-current={current ? "true" : undefined}
                  onClick={() => navigate({ view: "history", runId: item.id })}
                >
                  <span className={`history-status ${displayedStatus}`}>
                    <StatusIcon size={17} aria-hidden="true" />
                  </span>
                  <span className="history-entry">
                    <strong className="history-entry-title">
                      {item.workflow_name}
                    </strong>
                    <code>{item.id}</code>
                  </span>
                  <Badge variant="outline">v{item.version}</Badge>
                  <span className="status-word" data-tone={tone}>{label}</span>
                  <time dateTime={item.created_at}>{utc(item.created_at)}</time>
                  <ChevronRight size={16} aria-hidden="true" />
                </button>
              );
            })}
          </div>
        )}
        <LoadMore load={history.loadMore} disabled={!!busy || history.loading} />
        {run &&
          run.id === routeRunId &&
          pricingHistoryRelease === run.release_id && (
            <PricingRunDetails api={api} run={run} />
          )}
        {run &&
          run.id === routeRunId &&
          historyKind(run, pricingHistoryChecked, pricingHistoryRelease) ===
            "other" && (
            // Shown only once the run's frozen workflow is read and is of a certified type.
            <PricingRunDetails
              api={api}
              run={run}
              typed={{ catalog: typeCatalog, need: setHistoryType }}
            />
          )}
        {history.error ? null : routeRunId && unavailableRun === routeRunId ? (
          <p role="alert" className="run-empty">
            This run could not be opened with the current workspace and
            identity.
          </p>
        ) : routeRunId && withheldRun?.id === routeRunId ? (
          <>
            <RunOutlineView outline={withheldRun} />
            {canAudit && <ContentReads api={api} runId={withheldRun.id} />}
          </>
        ) : routeRunId && run?.id !== routeRunId ? (
          <p role="status" className="run-empty">
            Opening run…
          </p>
        ) : (
          run && (
            <RunInspector
              run={run}
              api={api}
              onRunOpen={openRunHistory}
              selectedStep={routedStep}
              stepUnavailable={!!routeStepId && !routedStep}
              receiptUnavailable={
                !!routedReceiptId && routedReceiptId === unavailableReceipt
              }
              onStepSelect={(stepId) =>
                navigate({ view: "history", runId: run.id, stepId })
              }
              onReviewOpen={(reviewId) =>
                navigate({ view: "reviews", reviewId })
              }
              refresh={() =>
                void work("Refreshing run", () => refreshRun(run.id))
              }
              receipt={
                (routeStepId ?? "") === receiptStepSelection ? receipt : null
              }
              busy={busy}
              inspect={(id) =>
                void work("Inspecting", () => inspect(run.id, id))
              }
            />
          )
        )}
        {canAudit && routeRunId && run?.id === routeRunId && (
          <ContentReads api={api} runId={run.id} />
        )}
      </section>
    </>
  );
}
