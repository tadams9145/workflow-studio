import {
  useEffect,
  useId,
  useRef,
  useState,
  useSyncExternalStore,
  type FormEvent,
  type Ref,
} from "react";
import { RefreshCw, Send } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { LoadMore } from "./common/LoadMore";
import { usePagedList } from "./common/usePagedList";
import { useFocusReturn } from "./focus-return";
import { PricingV2History } from "./PricingV2History";
import {
  pricingV2Root,
  requestStateWords,
  sourceRequestId,
  type PricingV2Sent,
  type PricingV2Workflow,
} from "./pricing-v2";
import {
  pricingOffer,
  readPricingRequests,
  readPricingWorkflows,
  unusedKey,
  type PricingApi,
  type PricingCheck,
  type PricingOffer,
  type PricingSubmission,
} from "./pricing-admission";
import type { WorkflowType } from "./workflow-types";

const workflowKey = (item: PricingV2Workflow) => item.workflow_id;
const requestKey = (item: PricingV2Sent) => item.reference;

type Read<T> = T | "failed" | null;

export function PricingReadStatus({
  workflows,
  requests,
}: {
  workflows: Read<PricingV2Workflow[]>;
  requests: Read<PricingV2Sent[]>;
}) {
  return (
    <>
      <div role="status">
        {workflows === null && <p>Loading pricing workflows…</p>}
        {Array.isArray(workflows) && !workflows.length && (
          <p>No active pricing workflow is available here.</p>
        )}
        {requests === null && <p>Loading your pricing requests…</p>}
        {Array.isArray(requests) && !requests.length && (
          <p>No pricing requests in your history yet.</p>
        )}
      </div>
      {workflows === "failed" && (
        <p role="alert">
          Pricing workflows could not be read. Refresh to try again.
        </p>
      )}
      {requests === "failed" && (
        <p role="alert">
          Your pricing requests could not be read. Refresh to try again.
        </p>
      )}
    </>
  );
}

export function PricingRequestForm({
  choices,
  locked,
  workflowId,
  select,
  selected,
  requestId,
  edit,
  busy,
  uncertain,
  submit,
}: {
  choices: PricingV2Workflow[];
  locked: boolean;
  workflowId: string;
  select: (id: string) => void;
  selected: PricingOffer | null;
  requestId: string;
  edit: (value: string) => void;
  busy: boolean;
  uncertain: boolean;
  submit: (event: FormEvent) => void;
}) {
  const hintId = useId();
  const invalid = requestId !== "" && !sourceRequestId.test(requestId);
  const disabled = busy || uncertain;
  return (
    <form onSubmit={submit} className="space-y-2">
      <div className="flex flex-wrap items-end gap-2">
        <label className="grid min-w-0 gap-1 text-sm">
          Workflow
          <select
            className="input"
            value={workflowId}
            onChange={(event) => select(event.target.value)}
            disabled={locked || disabled || !choices.length}
          >
            {!selected &&
              !choices.some((row) => row.workflow_id === workflowId) && (
                <option value={workflowId}>
                  {workflowId || "Choose a workflow"}
                </option>
              )}
            {choices.map((row) => (
              <option key={row.workflow_id} value={row.workflow_id}>
                {row.name || row.workflow_id}
              </option>
            ))}
          </select>
        </label>
        <label className="grid min-w-0 gap-1 text-sm">
          Synthetic example
          <select
            className="input"
            value={
              selected?.examples.some((item) => item.value === requestId)
                ? requestId
                : ""
            }
            disabled={!selected || disabled}
            onChange={(event) => edit(event.target.value)}
          >
            <option value="">Enter an ID or choose an example</option>
            {selected?.examples.map(({ value, label }) => (
              <option key={value} value={value}>
                {label} · {value}
              </option>
            ))}
          </select>
        </label>
        <label className="grid min-w-0 gap-1 text-sm">
          Source request ID
          <Input
            value={requestId}
            onChange={(event) => edit(event.target.value.trim())}
            aria-invalid={invalid || undefined}
            aria-describedby={hintId}
            disabled={disabled}
            required
            autoComplete="off"
          />
        </label>
        <Button
          type="submit"
          disabled={disabled || !selected || !requestId || invalid}
        >
          <Send aria-hidden="true" className="size-3.5" /> Send for review
        </Button>
      </div>
      <p id={hintId} className="field-hint">
        {invalid
          ? "Start with a letter or digit. Use up to 128 letters, digits, dots, underscores, colons or hyphens."
          : "Use synthetic data only. Choosing an example fills the source request ID."}
      </p>
      {selected && (
        <p className="field-hint break-all">
          Pricing type {selected.typeVersion} · Active release{" "}
          <code>{selected.release_id}</code>
        </p>
      )}
    </form>
  );
}

type Props = {
  api: PricingApi & { pricingRequests: PricingSubmission };
  canSubmit: boolean;
  canAudit?: boolean;
  busy: string;
  work: (label: string, fn: () => Promise<void>) => Promise<void>;
  refreshes?: number;
  /** Builder fixes the workflow. Run history lets the requester choose one. */
  workflowId?: string;
  type?: WorkflowType;
};

type Latest = ReturnType<PricingSubmission["snapshot"]>;
type Action = "send" | "check" | "retry" | "close";

function RequestPanel({ api, busy, work, refreshes, workflowId, type }: Props) {
  const book = api.pricingRequests;
  const latest = useSyncExternalStore(
    book.subscribe,
    book.snapshot,
    book.snapshot,
  );
  const uncertain = !!latest && !latest.reference;
  const receipt = useRef<HTMLDivElement>(null);
  const returnFocus = useFocusReturn(busy);
  const [requestId, setRequestId] = useState("");
  const [reads, setReads] = useState(0);
  const [verified, setVerified] = useState<{
    intent: Latest;
    reads: number;
    refreshes?: number;
    check: PricingCheck;
  }>();
  const [message, setMessage] = useState("");
  const generation = JSON.stringify([reads, refreshes, latest?.reference]);
  const filter = workflowId
    ? `?workflow_id=${encodeURIComponent(workflowId)}`
    : "";
  const offers = usePagedList(
    api,
    `${pricingV2Root}/workflows${filter}`,
    generation,
    workflowKey,
    true,
    readPricingWorkflows,
  );
  const history = usePagedList(
    api,
    `${pricingV2Root}/requests${filter}`,
    generation,
    requestKey,
    true,
    readPricingRequests,
  );
  // A refresh (including a submission acknowledgement) restarts discovery
  // from page one. Recheck the selection separately if it was on a later page.
  const [chosen, setChosen] = useState(workflowId ?? "");
  const listed = offers.items.find((item) => item.workflow_id === chosen);
  const needsLookup = !workflowId && !!chosen && !listed && !!offers.loadMore;
  const lookup = usePagedList(
    api,
    `${pricingV2Root}/workflows?workflow_id=${encodeURIComponent(chosen)}`,
    generation,
    workflowKey,
    needsLookup,
    readPricingWorkflows,
  );
  const extra = lookup.items.find((item) => item.workflow_id === chosen);
  const choices = extra ? [...offers.items, extra] : offers.items;
  const workflow = listed ?? extra;
  const workflows: Read<PricingV2Workflow[]> = offers.error
    ? "failed"
    : !choices.length && (offers.loading || (needsLookup && lookup.loading))
      ? null
      : choices;
  const requests: Read<PricingV2Sent[]> = history.error
    ? "failed"
    : history.loading && !history.items.length
      ? null
      : history.items;
  const [offer, setOffer] = useState<Read<PricingOffer>>(null);
  const selected =
    offer &&
    offer !== "failed" &&
    offer.release_id === workflow?.release_id &&
    offer.workflow_id === chosen
      ? offer
      : null;

  useEffect(() => {
    if (!offers.loading && !offers.error)
      setChosen((previous) => previous || offers.items[0]?.workflow_id || "");
  }, [offers.items, offers.loading, offers.error]);

  useEffect(() => {
    let current = true;
    setOffer(null);
    if (workflow)
      pricingOffer(api, workflow, type).then(
        (next) => current && setOffer(next),
        () => current && setOffer("failed"),
      );
    return () => {
      current = false;
    };
  }, [api, workflow, type]);

  // Reconcile a lost acknowledgement once on entry. Navigation and refresh never POST.
  useEffect(() => {
    let current = true;
    if (book.snapshot() && !book.snapshot()?.reference && !busy)
      void book.check(api).then((result) => {
        if (!current) return;
        setMessage(result?.warning ?? "");
      });
    return () => {
      current = false;
    };
  }, [api, book, refreshes]);

  // History omits the actual release of a deduplicated run. Read the saved
  // reference directly, allowing a bounded wait for the admission worker.
  useEffect(() => {
    if (!latest?.reference) return;
    let current = true;
    let timer: ReturnType<typeof setTimeout>;
    async function read(attempt: number) {
      const check = await book.check(api);
      if (!current || !check || book.snapshot() !== latest) return;
      setVerified({ intent: latest, reads, refreshes, check });
      const status = check.status;
      if (
        attempt < 9 &&
        (status?.state === "being_admitted" ||
          (status?.state === "admitted" && status.run_status === "queued"))
      )
        timer = setTimeout(
          () => void read(attempt + 1),
          Math.min(250 * 2 ** attempt, 3000),
        );
    }
    void read(0);
    return () => {
      current = false;
      clearTimeout(timer);
    };
  }, [api, book, latest, reads, refreshes]);

  const act = (action: Action) => {
    if (
      busy ||
      (action === "send" &&
        (uncertain || !selected || !sourceRequestId.test(requestId)))
    )
      return;
    if (action === "check" && latest?.reference) {
      setReads((n) => n + 1);
      return;
    }
    const label =
      action === "close"
        ? "Closing unused key"
        : action === "check"
          ? "Checking request"
          : "Sending";
    void work(label, async () => {
      returnFocus(receipt.current);
      setMessage("");
      const note =
        action === "check" || action === "close"
          ? (await book.check(api, action === "close"))?.warning
          : action === "retry"
            ? await book.retry(api)
            : await book.submit(api, selected!, requestId);
      setMessage(note ?? "");
      if (action !== "check" && book.snapshot()?.reference) setRequestId("");
      if (action === "check" || !book.snapshot()?.reference)
        setReads((n) => n + 1);
    });
  };
  return (
    <section
      aria-label="Pricing requests, version 2"
      className="space-y-3 py-4"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2>Pricing requests (version 2)</h2>
        <Button
          type="button"
          variant="ghost"
          disabled={!!busy}
          onClick={() => setReads((n) => n + 1)}
        >
          <RefreshCw aria-hidden="true" className="size-3.5" />
          {choices.length ? "Refresh" : "Refresh pricing"}
        </Button>
      </div>
      <PricingReadStatus workflows={workflows} requests={requests} />
      <LoadMore
        label="Load more pricing workflows"
        load={offers.loadMore}
        disabled={offers.loading || !!busy}
      />
      {!!choices.length &&
        chosen &&
        !workflow &&
        !lookup.error &&
        (!needsLookup || !lookup.loading) && (
          <p role="alert">
            The selected workflow is no longer active. Choose another workflow.
          </p>
        )}
      {(lookup.error || (workflow && offer === "failed")) && (
        <p role="alert">
          The active release and pricing examples could not be verified. Refresh
          to try again.
        </p>
      )}
      {((workflow && !offer) || (needsLookup && lookup.loading)) && (
        <p role="status">Checking the active pricing release…</p>
      )}
      {choices.length > 0 && (
        <PricingRequestForm
          choices={choices}
          locked={!!workflowId}
          workflowId={chosen}
          select={(id) => {
            setChosen(id);
            setRequestId("");
          }}
          selected={selected}
          requestId={requestId}
          edit={setRequestId}
          busy={!!busy}
          uncertain={uncertain}
          submit={(event) => {
            event.preventDefault();
            act("send");
          }}
        />
      )}
      <PricingRequestRecords
        latest={latest}
        check={
          verified?.intent === latest &&
          verified.reads === reads &&
          verified.refreshes === refreshes
            ? verified.check
            : undefined
        }
        requests={requests}
        busy={!!busy}
        message={message}
        act={act}
        receipt={receipt}
      />
      <LoadMore
        label="Load more requests"
        load={history.loadMore}
        disabled={history.loading || !!busy}
      />
    </section>
  );
}

export function PricingRequestRecords({
  latest,
  check,
  requests,
  busy,
  message,
  act,
  receipt,
}: {
  latest: Latest;
  check?: PricingCheck;
  requests: Read<PricingV2Sent[]>;
  busy: boolean;
  message: string;
  act: (action: Action) => void;
  receipt?: Ref<HTMLDivElement>;
}) {
  const uncertain = !!latest && !latest.reference;
  const status = check?.status;
  const rows = Array.isArray(requests) ? requests : [];
  const returned =
    status?.state === "admitted" && status.run_status === "returned"
      ? rows.find(
          (row) =>
            row.reference === status.reference &&
            row.request_id === status.request_id &&
            row.run_id === status.run_id &&
            row.run_status === "returned",
        )
      : undefined;
  const history = rows.filter(
    (row) =>
      row.reference !== latest?.reference &&
      !(uncertain && row.request_id === latest.request_id),
  );
  return (
    <>
      <div
        ref={receipt}
        tabIndex={-1}
        role="status"
        className="space-y-1 break-all text-sm"
      >
        {latest && (
          <>
            <p>
              {latest.reference ? "Received" : "Awaiting acknowledgement"} ·{" "}
              {latest.workflow_id} · {latest.request_id}
            </p>
            <p>
              Submitted release <code>{latest.release_id}</code>
            </p>
            <p>
              Request key <code>{latest.key}</code>
            </p>
            {latest.reference && (
              <p>
                Reference <code>{latest.reference}</code>
              </p>
            )}
            {latest.reference && !check && (
              <p>Checking this request’s release and status…</p>
            )}
            {status && (
              <p>
                Request {status.request_id}: {requestStateWords(status)}
              </p>
            )}
            {status?.state === "admitted" && status.existing && (
              <p>Studio found an existing request on this release.</p>
            )}
            {returned?.reason && <p>Return reason: {returned.reason}</p>}
            {check?.warning && <p>{check.warning}</p>}
          </>
        )}
        {message && <p>{message}</p>}
      </div>
      {latest && (
        <div className="flex flex-wrap gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={!!busy}
            onClick={() => act("check")}
          >
            Check request status
          </Button>
          {uncertain && (
            <Button
              type="button"
              variant="outline"
              disabled={!!busy}
              onClick={() => act("retry")}
            >
              Retry same request
            </Button>
          )}
          {uncertain && message === unusedKey && (
            <Button
              type="button"
              variant="outline"
              disabled={!!busy}
              onClick={() => act("close")}
            >
              Close key only if unused
            </Button>
          )}
        </div>
      )}
      {history.length > 0 && (
        <>
          <h3>Your pricing requests across workflows</h3>
          <ul aria-label="Your pricing requests" className="space-y-2 text-sm">
            {history.map((row) => (
              <li key={row.reference}>
                <p>
                  {row.request_id === latest?.request_id
                    ? "Earlier request"
                    : "Request"}{" "}
                  {row.request_id}:{" "}
                  {row.existing
                    ? "matched an existing request. Its release has not been verified."
                    : requestStateWords(row)}
                </p>
                <p className="field-hint break-all">
                  Reference <code>{row.reference}</code>
                </p>
                {!row.existing &&
                  row.run_status === "returned" &&
                  row.reason && <p>Return reason: {row.reason}</p>}
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  );
}

export function PricingV2Requests(props: Props) {
  return (
    <>
      {props.canSubmit && <RequestPanel {...props} />}
      {!props.workflowId && (
        <PricingV2History api={props.api} canAudit={props.canAudit} />
      )}
    </>
  );
}
