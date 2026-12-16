import { StudioRequestError } from "./errors.js";
import type { EvidenceTrace, Receipt } from "./types.js";

export async function walkEvidence(
  receiptId: string,
  maxDepth: number,
  maxReceipts: number,
  fetchReceipt: (receiptId: string) => Promise<Receipt>,
): Promise<EvidenceTrace> {
  const trace: EvidenceTrace = { receipts: [], truncated: false, cycles: [] };
  const pending = [{ receiptId, depth: 0 }];
  const scheduled = new Set([receiptId]);
  const edges = new Map<string, string[]>();
  for (const entry of pending) {
    const receipt = await fetchReceipt(entry.receiptId);
    if (
      trace.receipts.length &&
      receipt.release_digest !== trace.receipts[0].release_digest
    )
      throw new StudioRequestError(
        "The Studio evidence release did not match the trace.",
        undefined,
        undefined,
        "invalid_response",
        "read_only",
      );
    trace.receipts.push(receipt);
    const sources = new Set<string>();
    for (const lineage of Object.values(receipt.lineage)) {
      const source = lineage.receipt_id;
      if (source === null) continue;
      if (!scheduled.has(source)) {
        if (entry.depth === maxDepth || scheduled.size >= maxReceipts) {
          trace.truncated = true;
          continue;
        }
        scheduled.add(source);
        pending.push({ receiptId: source, depth: entry.depth + 1 });
      }
      sources.add(source);
    }
    edges.set(receipt.id, [...sources].sort());
  }

  const active = new Set<string>();
  const finished = new Set<string>();
  const cycles = new Set<string>();
  function visit(id: string): void {
    if (active.has(id)) {
      cycles.add(id);
      return;
    }
    if (finished.has(id)) return;
    active.add(id);
    for (const source of edges.get(id) ?? []) visit(source);
    active.delete(id);
    finished.add(id);
  }
  for (const id of edges.keys()) visit(id);
  trace.cycles = [...cycles].sort();
  return trace;
}
