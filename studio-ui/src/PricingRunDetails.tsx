import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { ReviewPacketField } from "./ReviewPacketField";
import { pricingStepHistory } from "./pricing-history";
import type { PricingApi } from "./pricing-request";
import {
  DRAFT_NOTE,
  INACTIVE_NOTE,
  draftLabel,
  historyTitle,
  stepRecommendation,
  requestFields,
  savedFields,
  typedDetails,
} from "./type-run";
import { typeEvidencePath } from "./type-cases";
import { draftType, type TypeCatalog } from "./workflow-types";
import { cannotOpen, readRefused, refusalCode } from "./type-refusals";
import type {
  FrozenRelease,
  JsonValue,
  Receipt,
  ReviewRecord,
  Run,
} from "./types";

type ModelEvidence = {
  status: "candidate" | "refused" | "unavailable";
  requested_model: string;
  served_model: string;
};

type PricingReceipt = Receipt & { model?: ModelEvidence };
type RunEvidence = {
  release?: FrozenRelease;
  /** True when the release's contract read was refused for the person signed in. */
  refused?: boolean;
  /** True when a typed run's version is no longer active, so its contract is not read. */
  inactiveTyped?: boolean;
  receipts: Map<string, PricingReceipt>;
  review?: ReviewRecord;
};

function record(value: JsonValue | undefined) {
  return value !== null && typeof value === "object" && !Array.isArray(value)
    ? value
    : undefined;
}

/**
 * The step history of a pricing review run. Given `typed`, it is the history of a run of
 * another certified type instead: named after the type, with the saved result listed and the
 * AI draft labelled as a draft that was not saved. It shows nothing for a run of any other
 * workflow.
 */
export function PricingRunDetails({
  api,
  run,
  typed,
}: {
  api: PricingApi;
  run: Run;
  typed?: {
    catalog: TypeCatalog | null;
    /** Asks for the full record of the run's type, which names its blocks. */
    need?: (typeId: string) => void;
  };
}) {
  const [readback, setReadback] = useState<{
    runId: string;
    evidence: RunEvidence;
  }>();
  const evidence = readback?.runId === run.id ? readback.evidence : undefined;
  useEffect(() => {
    let current = true;
    const read = async () => {
      const [contract, receipts, review] = await Promise.all([
        api<{ release: FrozenRelease }>(
          `/releases/${run.release_id}/contract`,
        ).catch((failure: unknown) => ({
          refused: readRefused(failure),
          inactive: refusalCode(failure) === "release_inactive",
        })),
        Promise.all(
          Object.entries(run.receipts).map(async ([node, id]) => {
            const receipt = await api<PricingReceipt>(
              `/runs/${run.id}/evidence/${id}`,
            ).catch(() => undefined);
            return [node, receipt] as const;
          }),
        ),
        run.approval
          ? api<ReviewRecord>(`/reviews/${run.approval.review_id}`).catch(
              () => undefined,
            )
          : Promise.resolve(undefined),
      ]);
      // The contract is not given for a version that is no longer active. For typed run details,
      // the version's stored evidence still says whether the run is of a certified type.
      const inactiveTyped =
        !!typed &&
        !!contract &&
        "inactive" in contract &&
        contract.inactive &&
        (await api<unknown>(typeEvidencePath(run.release_id)).then(
          () => true,
          () => false,
        ));
      if (current) {
        setReadback({
          runId: run.id,
          evidence: {
            release: contract && "release" in contract ? contract.release : undefined,
            refused: !!contract && "refused" in contract && contract.refused,
            inactiveTyped,
            receipts: new Map(
              receipts.filter(
                (entry): entry is readonly [string, PricingReceipt] =>
                  !!entry[1],
              ),
            ),
            review,
          },
        });
      }
    };
    void read();
    return () => {
      current = false;
    };
  }, [api, run.id, run.release_id, run.status, run.steps.length, run.approval?.review_id, run.approval?.status]);

  const release = evidence?.release;
  const spec = release?.material.spec;
  const history = pricingStepHistory(run, spec);
  const review = evidence?.review;
  const dossier = record(run.inputs.dossier);
  const type = typed && spec ? draftType(typed.catalog, spec) : undefined;
  const pinnedType = typed && spec?.certified_type ? spec.certified_type.id : undefined;
  const need = typed?.need;
  useEffect(() => {
    if (pinnedType) need?.(pinnedType);
  }, [pinnedType, need]);
  // A run whose details its type's read rule refuses is said to be unavailable, plainly.
  if (typed && evidence?.refused)
    return <p className="run-empty">{cannotOpen("This run's details")}</p>;
  const shownAs = typed ? typedDetails(spec, !!evidence?.inactiveTyped) : undefined;
  if (typed && shownAs === "none") return null;
  const request = typed ? requestFields(run) : [];
  const title = typed ? historyTitle(type) : "Pricing step history";
  const saved = typed ? savedFields(run) : [];

  return (
    <section className="review-packet" aria-label={title}>
      <header className="review-packet-header">
        <h3>{title}</h3>
        <Badge variant="outline">Workflow version {run.version}</Badge>
        <p className="section-description col-span-full">
          Release <code>{run.release_id}</code> ·{" "}
          <code>{run.release_digest}</code>
        </p>
      </header>
      {run.reason && (
        <p>
          <strong>Hold reason</strong> {run.reason.message}
        </p>
      )}
      {!evidence && <p role="status">Loading recorded evidence…</p>}
      {shownAs === "retained" && <p>{INACTIVE_NOTE}</p>}
      {request.length > 0 && (
        <section aria-label="Request">
          <h4>Request</h4>
          <dl className="acr-evidence-facts">
            {request.map(({ name, value }) => (
              <div key={name}>
                <dt>{name}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}
      {!typed && evidence && !release && (
        <p>
          Frozen workflow unavailable. Showing retained run records and
          evidence.
        </p>
      )}
      {evidence && run.approval && !review && (
        <p>Review decision details are unavailable.</p>
      )}
      <ol className="acr-evidence-findings">
        {history.map(({ id, label, status, step }) => {
          const receipt = evidence?.receipts.get(id);
          const lineage = Object.entries(receipt?.lineage ?? {});
          const route = record(receipt?.payload.route);
          const decision =
            review?.packet.node_id === id ? review.decision : null;
          return (
            <li key={id} data-pricing-step={id}>
              <h4>{label}</h4>
              <Badge variant="outline">{status}</Badge>
              {step && (
                <p>
                  <time dateTime={step.time}>{step.time}</time>
                  {step.code && (
                    <>
                      {" "}
                      · <code>{step.code}</code>
                    </>
                  )}
                  {(step.outcome === "yes" || step.outcome === "no") && (
                    <> · Branch {step.outcome}</>
                  )}
                </p>
              )}
              {receipt && (
                <p className="section-description">
                  <code>{receipt.operation_id}</code> · Receipt{" "}
                  <code>{receipt.id}</code>
                </p>
              )}
              {evidence && !receipt && run.receipts[id] && (
                <p>Recorded receipt is unavailable.</p>
              )}
              {typed && stepRecommendation(receipt, type?.observed, (step as { recommended_route?: unknown } | undefined)?.recommended_route).length > 0 && (
                <dl
                  className="acr-evidence-facts step-recommendation"
                  data-step-recommendation={id}
                  aria-label="What the rule recommended"
                >
                  {stepRecommendation(receipt, type?.observed, (step as { recommended_route?: unknown } | undefined)?.recommended_route).map((item) => (
                    <div key={item.name}>
                      <dt>{item.label}</dt>
                      <dd>{item.value}</dd>
                    </div>
                  ))}
                </dl>
              )}
              {lineage.length > 0 && (
                <details className="review-evidence" open>
                  <summary>Inputs read and source lineage</summary>
                  <dl className="acr-evidence-facts">
                    {lineage.map(([field, source]) => (
                      <div key={field}>
                        <dt>{field}</dt>
                        <dd>
                          <code>
                            {[
                              source.source,
                              source.field,
                              ...(source.path ?? []),
                            ].join(".")}
                          </code>
                          {" · "}
                          {source.origin}
                          {source.receipt_id && (
                            <>
                              {" "}
                              · Receipt <code>{source.receipt_id}</code>
                            </>
                          )}
                          {source.source === "input" &&
                            source.field === "dossier" &&
                            typeof dossier?.revision === "number" && (
                              <> · Source revision {dossier.revision}</>
                            )}
                          {source.source === "input" &&
                            source.field === "dossier" &&
                            typeof run.inputs.generation === "number" && (
                              <> · Case generation {run.inputs.generation}</>
                            )}
                          {source.source === "input" &&
                            source.field === "dossier" &&
                            typeof dossier?.source_as_of === "string" && (
                              <>
                                {" "}
                                · Source as of{" "}
                                <time dateTime={dossier.source_as_of}>
                                  {dossier.source_as_of}
                                </time>
                              </>
                            )}
                        </dd>
                      </div>
                    ))}
                  </dl>
                </details>
              )}
              {route && typeof route.action === "string" && (
                <p>
                  <strong>Rule route</strong>{" "}
                  {route.action === "return"
                    ? "Return for changes"
                    : "Route for approval"}
                  {typeof route.recipient_role === "string" && (
                    <> · {route.recipient_role}</>
                  )}
                </p>
              )}
              {receipt?.model && (
                <p>
                  Model status <strong>{receipt.model.status}</strong>
                  {" · "}Requested model{" "}
                  <code>{receipt.model.requested_model}</code>
                  {" · "}Served model <code>{receipt.model.served_model}</code>
                </p>
              )}
              {receipt?.model?.status === "candidate" &&
                review?.packet.origins.ai_summary === "ai_draft" &&
                typeof review.packet.fields.ai_summary === "string" && (
                  <ReviewPacketField
                    label={typed ? draftLabel(type) : "Request summary"}
                    origin="AI draft"
                    value={review.packet.fields.ai_summary}
                  >
                    {typed && (
                      <p className="section-description">
                        {DRAFT_NOTE}
                      </p>
                    )}
                  </ReviewPacketField>
                )}
              {review?.packet.node_id === id && (
                <details className="review-evidence">
                  <summary>Review packet lineage</summary>
                  <p>
                    Packet <code>{review.packet.id}</code>
                  </p>
                  <p>
                    Packet digest <code>{review.packet_digest}</code>
                  </p>
                  <ul>
                    {Object.entries(review.packet.receipt_digests).map(
                      ([receiptId, digest]) => (
                        <li key={receiptId}>
                          <code>{receiptId}</code> · <code>{digest}</code>
                        </li>
                      ),
                    )}
                  </ul>
                </details>
              )}
              {decision && (
                <div>
                  <p>
                    <strong>Reviewed by</strong> {decision.reviewer} ·{" "}
                    <time dateTime={decision.decided_at}>
                      {decision.decided_at}
                    </time>
                  </p>
                  <p>
                    <strong>
                      {decision.decision === "reject"
                        ? "Return reason"
                        : "Decision reason"}
                    </strong>{" "}
                    {decision.reason}
                  </p>
                </div>
              )}
            </li>
          );
        })}
      </ol>
      {saved.length > 0 && (
        <section aria-label="Saved result">
          <h4>Saved result</h4>
          <p className="section-description">
            Saved after the reviewer approved the request.
          </p>
          <dl className="acr-evidence-facts">
            {saved.map(({ name, value }) => (
              <div key={name}>
                <dt>{name}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
        </section>
      )}
    </section>
  );
}
