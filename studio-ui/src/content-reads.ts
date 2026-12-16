/**
 * The record of who read a request's content (06-SPECS.md section 14, OBS-6). It is a
 * business record, apart from the audit record, and only an auditor in scope can list it.
 */
export type ContentRead = {
  reader: string;
  request_id: string;
  content: "request" | "packet" | "evidence" | "draft" | "attachment" | "result";
  read_at: string;
};

const kinds: Record<ContentRead["content"], string> = {
  request: "the request",
  packet: "the review packet",
  evidence: "evidence",
  draft: "an AI draft",
  attachment: "an attachment",
  result: "the saved result",
};

/** "reviewer read the review packet", for one record. */
export function readWords(read: ContentRead): string {
  return `${read.reader} read ${kinds[read.content] ?? read.content}`;
}

/** The path of one run's record of reads, for either store. */
export function readsPath(runId: string): string {
  return `/runs/${encodeURIComponent(runId)}/access-records`;
}
