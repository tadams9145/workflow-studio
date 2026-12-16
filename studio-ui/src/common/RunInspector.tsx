import {
  ArrowRight,
  FileJson,
  Network,
  ListChecks,
  ReceiptText,
  ArrowUpRight,
  CircleCheck,
  CircleHelp,
  Clock3,
  ShieldCheck,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Badge } from "@/components/ui/badge";
import type { Receipt, Run } from "@/types";
import { WorkflowGlyph } from "@/workflow-icons";
import { LogicExplanationView } from "@/LogicExamples";
import {
  AcrBusinessEvidence,
  AcrCaseState,
  useAcrCase,
} from "@/AcrBusinessEvidence";
import { runStates } from "@/common/run-status";
import { utc } from "@/common/run-status";
import { pretty } from "@/common/workflow-json";
import { returnedWords } from "@/decision-words";
export function RunInspector({
  run,
  api,
  refresh,
  receipt,
  inspect,
  busy,
  selectedStep,
  stepUnavailable,
  receiptUnavailable,
  onStepSelect,
  onReviewOpen,
  onRunOpen,
}: {
  run: Run;
  api: <T>(path: string, method?: string, body?: unknown) => Promise<T>;
  selectedStep?: Run["steps"][number];
  stepUnavailable?: boolean;
  receiptUnavailable?: boolean;
  onStepSelect?: (id: string) => void;
  onReviewOpen?: (id: string) => void;
  onRunOpen?: (id: string) => void;
  refresh: () => void;
  receipt: Receipt | null;
  inspect: (id: string) => void;
  busy: string;
}) {
  const dossier = run.inputs.dossier;
  const business =
    run.workflow_name === "ACR Business Assessment" &&
    dossier &&
    typeof dossier === "object" &&
    !Array.isArray(dossier);
  const acrCase = useAcrCase(
    api,
    business ? dossier.acr_id : undefined,
    business ? run : null,
  );
  const completed = run.steps.filter(
    (s) => s.status === "completed" || (s.status === "blocked" && s.receipt_id),
  );
  const logicEvidence = receipt?.logic;
  const active = ["queued", "running", "recovering"].includes(run.status);
  const reviewStatus = run.approval?.status;
  const decisionRecorded =
    reviewStatus === "approved" || reviewStatus === "rejected";
  const { title, icon: StatusIcon } = runStates[run.status];
  const executionDetails = run.execution && (
    <div className="execution-details">
      <Clock3 size={19} aria-hidden="true" />
      <div>
        <strong>
          Durable execution · attempt {run.execution.attempt} of{" "}
          {run.execution.max_attempts}
        </strong>
        <p>
          {active && run.execution.next_node
            ? `Next step: ${run.execution.next_node}. `
            : ""}
          This run stays in history when you leave the page.
          {active && " Restart recovery requires the same saved workspace."}
        </p>
        <Button variant="outline" disabled={!!busy} onClick={refresh}>
          Refresh run status
        </Button>
        <details>
          <summary>
            <ListChecks size={15} aria-hidden="true" /> Execution events
          </summary>
          <ol>
            {run.execution.events.map((event) => (
              <li key={event.sequence}>
                {event.code.replaceAll("_", " ")} ·{" "}
                <time dateTime={event.time}>{utc(event.time)}</time>
              </li>
            ))}
          </ol>
        </details>
      </div>
    </div>
  );
  const approvalDetails = run.approval && (
    <div className="execution-details">
      <ShieldCheck size={19} aria-hidden="true" />
      <div>
        <strong>Review {run.approval.status}</strong>
        <p>
          {run.status === "awaiting_review"
            ? "Open Review inbox to inspect this proposal and record an independent decision. No worker is occupied while waiting."
            : decisionRecorded
              ? "The decision remains in Review inbox. Approval does not override current permissions or evidence requirements."
              : "The proposal and its evidence remain available in Review inbox."}
        </p>
        <code>{run.approval.review_id}</code>
        {onReviewOpen && (
          <Button
            variant="outline"
            onClick={() => onReviewOpen(run.approval!.review_id)}
          >
            Open review packet <ArrowUpRight size={15} aria-hidden="true" />
          </Button>
        )}
      </div>
    </div>
  );
  return (
    <section className="run-inspector" aria-labelledby="run-heading-title">
      <div className="run-header">
        <div className="run-heading">
          <div className="run-heading-line">
            <h2 className="run-heading-title" id="run-heading-title">
              {run.workflow_name}
            </h2>
            <span className={`run-status ${run.status}`}>
              <StatusIcon size={16} aria-hidden="true" /> {title}
            </span>
          </div>
          <code className="run-id">{run.id}</code>
        </div>
        <span className="run-header-meta">
          <Clock3 size={14} aria-hidden="true" />
          <time dateTime={run.created_at}>{utc(run.created_at)}</time>
          <span className="footer-separator" aria-hidden="true">
            ·
          </span>
          <span>Version {run.version}</span>
        </span>
      </div>
      {business && (
        <AcrCaseState
          {...acrCase}
          runId={run.id}
          generation={
            typeof run.inputs.generation === "number"
              ? run.inputs.generation
              : undefined
          }
        />
      )}
      {run.reason && (
        <div className="blocked-reason">
          <ShieldCheck size={19} aria-hidden="true" />
          <div>
            <strong>{run.reason.code.replaceAll("_", " ")}</strong>
            <p>{run.reason.message}</p>
            <p>
              {run.reason.code === "outcome_unknown"
                ? "Inspect the retained evidence before starting another run. The uncertain operation was not replayed."
                : "Correct the source condition and start a new run. This record remains unchanged."}
            </p>
          </div>
        </div>
      )}
      {active && executionDetails}
      {run.status === "awaiting_review" && approvalDetails}
      <section
        className="evidence-section"
        aria-labelledby="executed-steps-heading"
      >
        <h3 className="evidence-heading" id="executed-steps-heading">
          <ListChecks size={16} aria-hidden="true" /> Executed steps
        </h3>
        {completed.length ? (
          <ol
            className="evidence-trail"
            role="list"
            aria-labelledby="executed-steps-heading"
          >
            {completed.map((s, index) => {
              const current = selectedStep
                ? selectedStep.sequence === s.sequence
                : !!s.receipt_id && receipt?.id === s.receipt_id;
              return (
                <li className="trail-item" key={s.sequence}>
                  <button
                    type="button"
                    disabled={!!busy || !s.receipt_id}
                    className={current ? "selected" : ""}
                    aria-current={current ? "true" : undefined}
                    onClick={() => {
                      if (onStepSelect) onStepSelect(s.node_id);
                      else if (s.receipt_id) inspect(s.receipt_id);
                    }}
                  >
                    {s.status === "blocked" ? (
                      <CircleHelp size={15} aria-hidden="true" />
                    ) : (
                      <CircleCheck size={15} aria-hidden="true" />
                    )}
                    <span>
                      {s.label}
                      {s.status === "blocked" ? " · Blocked" : ""}
                    </span>
                    <ArrowUpRight size={13} aria-hidden="true" />
                  </button>
                  {index < completed.length - 1 && (
                    <ArrowRight size={16} aria-hidden="true" />
                  )}
                </li>
              );
            })}
          </ol>
        ) : (
          <p className="section-description evidence-empty">
            No step completed; no result or receipt was published.
          </p>
        )}
      </section>
      {stepUnavailable && (
        <p role="alert" className="run-empty">
          This run has no recorded step at that link.
        </p>
      )}
      {selectedStep && !selectedStep.receipt_id && (
        <p className="run-empty">
          {selectedStep.label} · {selectedStep.status}. No receipt was recorded
          for this step.
        </p>
      )}
      {receiptUnavailable && (
        <p role="alert" className="run-empty">
          The receipt could not be opened with the current workspace and
          identity.
        </p>
      )}
      <div className="run-detail-grid">
        <section
          className="saved-result"
          aria-labelledby="saved-result-heading"
        >
          <div className="result-state">
            <h3 className="eyebrow" id="saved-result-heading">
              <WorkflowGlyph kind="publish" size={16} /> Saved result
            </h3>
            {run.result && (
              <Badge variant="outline" data-review-state={run.result.review}>
                {run.result.review === "approved"
                  ? "Review approved"
                  : "Review pending"}
              </Badge>
            )}
          </div>
          {run.result ? (
            <>
              {business ? (
                <AcrBusinessEvidence fields={run.result.fields} published />
              ) : (
                Object.entries(run.result.fields).map(([key, value]) => (
                  <div className="result-field" key={key}>
                    <div>
                      <span>{key}</span>
                      <Badge variant="secondary">
                        {run.result!.origins[key] === "ai_draft"
                          ? "AI draft"
                          : run.result!.origins[key] === "caller"
                            ? "Run input"
                            : run.result!.origins[key] === "derived"
                              ? "Derived"
                              : "Synthetic source"}
                      </Badge>
                    </div>
                    {value !== null && typeof value === "object" ? (
                      <pre
                        className="code-block"
                        tabIndex={0}
                        aria-label={`Result field ${key} JSON`}
                      >
                        {pretty(value)}
                      </pre>
                    ) : (
                      <p>{String(value)}</p>
                    )}
                  </div>
                ))
              )}
              <p className="result-footnote">
                <ShieldCheck size={14} aria-hidden="true" />{" "}
                {run.result.review === "approved"
                  ? "Saved after independent review."
                  : "Saved for review."}{" "}
                No message or source change was sent.
              </p>
            </>
          ) : (
            <p className="empty-copy">
              {run.status === "blocked"
                ? "A blocked run does not have a saved result."
                : run.status === "rejected"
                  ? returnedWords.noResult
                  : run.status === "awaiting_review"
                    ? "The proposal is awaiting review. No result has been saved yet."
                    : "Execution has not finished. No result has been saved yet."}
            </p>
          )}
        </section>
        <section
          className="receipt-detail"
          aria-labelledby="receipt-inspector-heading"
        >
          {receipt ? (
            <>
              <span className="eyebrow" id="receipt-inspector-heading">
                <ReceiptText size={16} aria-hidden="true" /> Receipt inspector
              </span>
              <div className="receipt-title">
                <h3>{receipt.operation_id}</h3>
                <span>
                  <ShieldCheck size={14} aria-hidden="true" /> Verified
                </span>
              </div>
              <dl>
                <div>
                  <dt>Receipt</dt>
                  <dd>{receipt.id}</dd>
                </div>
                <div>
                  <dt>Invocation</dt>
                  <dd>{receipt.invocation_id}</dd>
                </div>
                <div>
                  <dt>Content digest</dt>
                  <dd>{receipt.content_digest}</dd>
                </div>
                <div>
                  <dt>Release digest</dt>
                  <dd>{receipt.release_digest}</dd>
                </div>
                <div>
                  <dt>Captured</dt>
                  <dd>
                    <time dateTime={receipt.captured_at}>
                      {utc(receipt.captured_at)}
                    </time>
                  </dd>
                </div>
              </dl>
              {logicEvidence && (
                <details className="logic-receipt">
                  <summary>
                    <WorkflowGlyph kind="logic" size={15} /> Rule explanation
                  </summary>
                  <dl className="logic-value-list">
                    <div>
                      <dt>Rule</dt>
                      <dd>
                        {logicEvidence.pin.id} · Version{" "}
                        {logicEvidence.pin.version}
                      </dd>
                    </div>
                    <div>
                      <dt>Digest</dt>
                      <dd>
                        <code>{logicEvidence.pin.digest}</code>
                      </dd>
                    </div>
                    <div>
                      <dt>Evaluator</dt>
                      <dd>{logicEvidence.evaluator}</dd>
                    </div>
                    {logicEvidence.error && (
                      <div>
                        <dt>Failure</dt>
                        <dd>
                          {[
                            logicEvidence.error.code,
                            logicEvidence.error.field,
                            logicEvidence.error.clause_id,
                          ]
                            .filter(Boolean)
                            .join(" · ")}
                        </dd>
                      </div>
                    )}
                  </dl>
                  <LogicExplanationView
                    explanation={logicEvidence.explanation}
                  />
                </details>
              )}
              <details>
                <summary>
                  <FileJson size={15} aria-hidden="true" /> Permitted output
                  fields
                </summary>
                <pre
                  className="code-block"
                  tabIndex={0}
                  aria-label="Receipt output JSON"
                >
                  {pretty(receipt.payload)}
                </pre>
              </details>
              <details>
                <summary>
                  <Network size={15} aria-hidden="true" /> Input provenance
                </summary>
                {Object.entries(receipt.lineage).map(([field, source]) => (
                  <div className="lineage-row" key={field}>
                    <code>{field}</code>
                    <span>
                      {[
                        source.source,
                        source.field,
                        ...(source.path || []),
                      ].join(".")}
                    </span>
                    {source.receipt_id ? (
                      <button
                        type="button"
                        disabled={!!busy}
                        onClick={() => inspect(source.receipt_id!)}
                      >
                        Trace receipt{" "}
                        <ArrowUpRight size={12} aria-hidden="true" />
                      </button>
                    ) : (
                      <span>Run input</span>
                    )}
                  </div>
                ))}
              </details>
            </>
          ) : (
            <>
              <h3 className="eyebrow" id="receipt-inspector-heading">
                <ReceiptText size={16} aria-hidden="true" /> Receipt inspector
              </h3>
              <p className="empty-copy">
                Select a completed step to inspect its receipt and field
                provenance.
              </p>
            </>
          )}
        </section>
      </div>
      {!active && executionDetails}
      {run.status !== "awaiting_review" && approvalDetails}
    </section>
  );
}
