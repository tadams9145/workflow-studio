// This file is copied only into a disposable pricing consumer. Compare the generated
// types structurally to an independent six-field contract, including the nested keys.
import type { WorkflowInput, WorkflowOutput } from "./workflow.js";

type Finding = { rule_version: string; label: "source" | "AI-assisted" };
type Result = {
  request_id: string;
  resubmission: number;
  route: "standard-review" | "senior-review" | "return-to-preparer";
  approval_level: "standard" | "senior";
  findings: Finding[];
  packet_digest: string;
};
type Same<A, B> = [A, B, keyof A, keyof B] extends [B, A, keyof B, keyof A]
  ? true
  : false;
type Check<T extends true> = T;
export type InputCheck = Check<Same<WorkflowInput, { request_id: string }>>;
export type OutputCheck = Check<Same<WorkflowOutput, Result>>;
export type FindingCheck = Check<
  Same<WorkflowOutput["findings"][number], Finding>
>;
