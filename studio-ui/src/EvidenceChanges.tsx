/**
 * What changed when a request's source was read again (lane 9D, BU-11). Shown to the reviewer
 * of the packet that replaced a superseded one, before they decide. A first packet shows
 * nothing.
 */
import { useEffect, useState } from "react";
import { shownValue } from "./release-lifecycle";

type Api = <T>(path: string, method?: string, body?: unknown) => Promise<T>;

export type EvidenceChangeSet = {
  review_id: string;
  superseded_run_id: string;
  superseded_review_id: string;
  sources: { operation_id: string; before: string; after: string }[];
  fields: { field: string; before: unknown; after: unknown }[];
};

export function EvidenceChanges({
  api,
  reviewId,
}: {
  api: Api;
  reviewId: string;
}) {
  const [changes, setChanges] = useState<EvidenceChangeSet | null>(null);
  useEffect(() => {
    let shown = true;
    setChanges(null);
    api<{ changes: EvidenceChangeSet | null }>(
      `/reviews/${encodeURIComponent(reviewId)}/changes`,
    ).then(
      (read) => shown && setChanges(read.changes),
      () => shown && setChanges(null),
    );
    return () => {
      shown = false;
    };
  }, [api, reviewId]);
  if (!changes) return null;
  return (
    <section
      className="review-evidence-changes"
      aria-labelledby="evidence-changes-title"
    >
      <h4 id="evidence-changes-title">
        What changed when the source was read again
      </h4>
      <p>
        The earlier proposal ({changes.superseded_review_id}) was superseded.
        Every step ran again on the new evidence; decide this proposal.
      </p>
      <ul>
        {changes.sources.map((source) => (
          <li key={source.operation_id}>
            {source.operation_id}: source version {source.before} →{" "}
            {source.after}
          </li>
        ))}
      </ul>
      {changes.fields.length === 0 ? (
        <p>No field in the proposal changed.</p>
      ) : (
        <table>
          <thead>
            <tr>
              <th scope="col">Field</th>
              <th scope="col">Before</th>
              <th scope="col">Now</th>
            </tr>
          </thead>
          <tbody>
            {changes.fields.map((change) => (
              <tr key={change.field}>
                <th scope="row">{change.field}</th>
                <td>{shownValue(change.before)}</td>
                <td>{shownValue(change.after)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
