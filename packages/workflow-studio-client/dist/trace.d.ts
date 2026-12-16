import type { EvidenceTrace, Receipt } from "./types.js";
export declare function walkEvidence(receiptId: string, maxDepth: number, maxReceipts: number, fetchReceipt: (receiptId: string) => Promise<Receipt>): Promise<EvidenceTrace>;
