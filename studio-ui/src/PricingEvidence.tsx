import { useId, useState } from "react";
import {
  extractedPrice,
  isDifference,
  rowStatusWords,
  sourcePrice,
  whereWords,
  type Finding,
  type PricingV2Packet as Packet,
} from "./pricing-v2";
import "./pricing-evidence.css";

// Order the server's findings for reading. Never calculate a route from prices or
// from a model's text. A rule can recommend return with a standard approval level.
const severity = new Map([
  ["return-to-preparer", "Return to the preparer"],
  ["senior-review", "Senior review"],
  ["standard-review", "Standard review"],
]);
const routes = [...severity.keys()];

function ApprovalFields({
  packet,
  status,
}: {
  packet: Packet;
  status: string;
}) {
  if (
    status === "in_review" &&
    (packet.freshness.state !== "current" || packet.version_refusal)
  )
    return (
      <p>Approval is unavailable. Check the current packet before deciding.</p>
    );
  if (status !== "in_review" && status !== "approved")
    return <p>No approved result for this request.</p>;
  return (
    <section className="pricing-projection" aria-label="Approved result fields">
      <h3>
        {status === "approved"
          ? "Approved result fields"
          : "What approval will save"}
      </h3>
      <dl>
        <dt>request_id</dt>
        <dd>{packet.request.request_id}</dd>
        <dt>route</dt>
        <dd>{packet.route.id}</dd>
        <dt>approval_level</dt>
        <dd>{packet.approval_level}</dd>
        <dt>findings</dt>
        <dd>
          {packet.findings.length ? (
            <ul>
              {packet.findings.map((finding) => (
                <li key={finding.id}>
                  rule_version · {finding.rule_version} · label ·{" "}
                  {finding.class === "ai-assisted" ? "AI-assisted" : "source"}
                </li>
              ))}
            </ul>
          ) : (
            "Empty list"
          )}
        </dd>
        <dt>resubmission</dt>
        <dd>{packet.request.resubmission}</dd>
        <dt>packet_digest</dt>
        <dd>
          <code>{packet.digest}</code>
        </dd>
      </dl>
      <p>
        The result excludes source prices, document values and AI text.
        {status === "in_review" &&
          " Returning the request saves no approved result."}
      </p>
    </section>
  );
}

// Historical extra-item findings listed every requested line. None of those
// lines identifies the proposal. Never infer a document link from an item name.
function extraItem(finding: Finding) {
  return (
    finding.rule_version === "pricing-guideline/document.unrequested-item@1"
  );
}

function proposalIds(finding: Finding): number[] {
  if (
    finding.class !== "ai-assisted" ||
    !("proposal_ids" in finding) ||
    !Array.isArray(finding.proposal_ids) ||
    !finding.proposal_ids.every((id) => Number.isSafeInteger(id) && id >= 0)
  )
    return [];
  return [...new Set<number>(finding.proposal_ids)];
}

/** Use only the current, authorized packet. A line is evidence only when its recorded
 * ID matches uniquely. Item names can repeat. Request-level findings may have no lines. */
export function PricingEvidence({
  packet,
  decided,
}: {
  packet: Packet;
  decided?: string;
}) {
  const base = useId();
  const [highlight, setHighlight] = useState<string | null>(null);
  const names = Object.fromEntries(
    packet.attachments.map((a) => [a.attachment_id, a.name]),
  );
  const lines = new Map<string, number | null>();
  const proposals = new Map<
    number,
    { index: number; position: number } | null
  >();
  packet.comparison.forEach((row, index) => {
    if (row.line_id)
      lines.set(row.line_id, lines.has(row.line_id) ? null : index);
    row.extracted.forEach((value, position) => {
      if (!("proposal_id" in value)) return;
      const id = value.proposal_id;
      if (typeof id === "number" && Number.isSafeInteger(id) && id >= 0)
        proposals.set(id, proposals.has(id) ? null : { index, position });
    });
  });
  const ordered = [...packet.findings].sort(
    (a, b) => routes.indexOf(a.route) - routes.indexOf(b.route),
  );
  const known = ordered.every((finding) => severity.has(finding.route));
  const rowId = (index: number) => `${base}-line-${index}`;
  const proposalId = (row: number, position: number) =>
    `${rowId(row)}-proposal-${position}`;
  const focus = (id: string) => {
    setHighlight(id);
    document.getElementById(id)?.focus();
  };
  function documentLinks(finding: Finding) {
    const ids = proposalIds(finding);
    if (!ids.length && extraItem(finding))
      return <span>Document evidence unavailable</span>;
    return ids.map((key) => {
      const target = proposals.get(key);
      const unavailable = <span key={key}>Document evidence unavailable</span>;
      if (!target) return unavailable;
      const { index, position } = target;
      const row = packet.comparison[index];
      if (row.line_id === null) {
        const localAggregate =
          finding.rule_version === "pricing-guideline/document.price-differs@1";
        if (
          !(extraItem(finding) || localAggregate) ||
          row.source != null ||
          row.status !== "not-on-request"
        )
          return unavailable;
      } else if (
        extraItem(finding) ||
        lines.get(row.line_id) !== index ||
        !finding.lines.includes(row.line_id)
      )
        return unavailable;
      const value = row.extracted[position];
      const id = proposalId(index, position);
      return (
        <button
          type="button"
          key={key}
          aria-controls={id}
          onClick={() => focus(id)}
        >
          AI-proposed · {row.item} · {extractedPrice(value)} ·{" "}
          {whereWords(value.where, names)}
        </button>
      );
    });
  }
  return (
    <div className="pricing-evidence">
      <section aria-label="Findings">
        <h3>What I can see</h3>
        {ordered.length === 0 ? (
          <p>No check raised a finding.</p>
        ) : (
          <ol className="pricing-findings">
            {ordered.map((finding) => (
              <li key={finding.id} data-route={finding.route}>
                <div>
                  {known && finding.route === ordered[0].route && (
                    <strong>Strictest finding · </strong>
                  )}
                  {severity.get(finding.route) ?? "Unrecognized route"}
                  {" · "}
                  {finding.class === "ai-assisted" ? "AI-assisted" : "Source"}
                </div>
                <strong>{finding.label}</strong>
                <div>
                  Rule · <code>{finding.rule_version}</code>
                </div>
                <div className="pricing-line-links">
                  {!extraItem(finding) &&
                    finding.lines.map((line) => {
                      const index = lines.get(line);
                      if (index == null)
                        return (
                          <span key={line}>
                            Line {line} · Evidence unavailable
                          </span>
                        );
                      const row = packet.comparison[index];
                      const id = rowId(index);
                      return (
                        <button
                          type="button"
                          key={line}
                          aria-controls={id}
                          onClick={() => focus(id)}
                        >
                          Line {line} · {row.item} · {sourcePrice(row)}
                        </button>
                      );
                    })}
                  {documentLinks(finding)}
                  {!finding.lines.length && !extraItem(finding) && (
                    <span>Request-level finding</span>
                  )}
                  {"source_fields" in finding &&
                  Array.isArray(finding.source_fields) &&
                  finding.source_fields.length > 0 &&
                  finding.source_fields.every(
                    (field) => typeof field === "string",
                  ) ? (
                    <span>
                      Source fields · {finding.source_fields.join(", ")}
                    </span>
                  ) : (
                    <span>Source field not recorded for this rule.</span>
                  )}
                </div>
              </li>
            ))}
          </ol>
        )}
      </section>
      <section aria-label="Source values beside extracted values">
        <h3>Source values beside extracted values</h3>
        <div
          className="overflow-x-auto"
          tabIndex={0}
          role="region"
          aria-label="Line evidence"
        >
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th scope="col">Item</th>
                <th scope="col">Requested (source)</th>
                <th scope="col">Current</th>
                <th scope="col">Floor</th>
                <th scope="col">
                  In the documents (AI-proposed) and where found
                </th>
                <th scope="col">Comparison</th>
              </tr>
            </thead>
            <tbody>
              {packet.comparison.map((row, index) => {
                const id = rowId(index);
                const price = (amount?: string | null) =>
                  amount == null
                    ? "None on file"
                    : `${amount} ${row.source?.currency}`;
                return (
                  <tr
                    id={id}
                    key={id}
                    tabIndex={-1}
                    data-highlighted={id === highlight || undefined}
                    data-difference={isDifference(row) || undefined}
                  >
                    <th scope="row">
                      {row.line_id && `Line ${row.line_id} · `}
                      {row.item}
                    </th>
                    <td>
                      {!row.source && row.status === "not-verified"
                        ? "No unique request line"
                        : sourcePrice(row)}
                    </td>
                    <td>{price(row.source?.current_price)}</td>
                    <td>{price(row.source?.floor_price)}</td>
                    <td>
                      {!row.extracted.length
                        ? "Not verified"
                        : row.extracted.map((value, i) => (
                            <div
                              id={proposalId(index, i)}
                              key={i}
                              tabIndex={-1}
                              data-highlighted={
                                proposalId(index, i) === highlight || undefined
                              }
                            >
                              {extractedPrice(value)} ·{" "}
                              {whereWords(value.where, names)}
                            </div>
                          ))}
                    </td>
                    <td>
                      {isDifference(row) && <span aria-hidden="true">⚠ </span>}
                      {row.status === "matches" && !row.extracted.length
                        ? "Not verified"
                        : rowStatusWords(row.status)}
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      </section>
      <ApprovalFields packet={packet} status={decided || packet.run.status} />
    </div>
  );
}
