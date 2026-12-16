import { useState } from "react";
import { Button } from "@/components/ui/button";
import { utc } from "@/common/run-status";
import { readWords, readsPath, type ContentRead } from "./content-reads";

/**
 * An auditor's view, from a run, of who read its content and when. Read only when asked,
 * and only offered to a person whose role reads evidence; the server decides the scope, and
 * a run outside it reads as unavailable.
 */
export function ContentReads({
  api,
  runId,
}: {
  api: <T>(path: string) => Promise<T>;
  runId: string;
}) {
  const [reads, setReads] = useState<ContentRead[] | null>(null);
  const [failure, setFailure] = useState(false);
  const show = () => {
    setFailure(false);
    api<ContentRead[]>(readsPath(runId)).then(setReads, () => setFailure(true));
  };
  return (
    <section aria-label="Record of reads" className="space-y-2" data-content-reads={runId}>
      <Button type="button" variant="ghost" onClick={show}>
        {reads ? "Refresh the record of reads" : "Show the record of reads"}
      </Button>
      {failure && <p role="alert">The record of reads is not available.</p>}
      {reads && !reads.length && <p>No one has read this request's content.</p>}
      {reads && reads.length > 0 && (
        <ol aria-label="Reads of this request's content">
          {reads.map((read, index) => (
            <li key={`${read.read_at}-${index}`}>
              {readWords(read)} ·{" "}
              <time dateTime={read.read_at}>{utc(read.read_at)}</time>
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
