import type { WorkflowInput, WorkflowOutput } from "./workflow.js";

type Invoice = {
  invoice_id: string;
  po_id: string;
  department: "OPS" | "LAB";
  invoice_unit_cents: number;
  invoice_units: number;
  po_unit_cents: number;
  ordered_units: number;
  receipt_id: string;
  receipt_present: boolean;
  received_units: number;
  finding:
    | "exact_match"
    | "within_tolerance"
    | "price_variance"
    | "excess_quantity"
    | "missing_receipt";
  route: "standard_review" | "return_to_preparer";
};
type Same<A, B> = [A, B, keyof A, keyof B] extends [B, A, keyof B, keyof A]
  ? true
  : false;
type Check<T extends true> = T;
export type InputCheck = Check<Same<WorkflowInput, { invoice_id: string }>>;
export type OutputCheck = Check<Same<WorkflowOutput, Invoice>>;
