// Run against recorded local API reads from test_invoice_journey.py, with no network.
import { Client, StudioRequestError } from "@workflow-studio/client";
import { bind, type WorkflowOutput } from "./workflow.js";
import captures from "./captures.json" with { type: "json" };

async function consume(which: keyof typeof captures, malformed = false) {
  const { runId, responses } = captures[which];
  const client = new Client(async (path, { method }) => {
    const raw = (responses as Record<string, string>)[path];
    if (method !== "GET" || !raw) throw new Error("Unexpected operation");
    const body = JSON.parse(raw);
    if (malformed && path.startsWith("/api/runs/")) {
      body.result.fields.received_units = "10";
    }
    return { status: 200, json: async () => body };
  });
  try {
    return await bind(client).reopen(runId).observe({ timeoutMs: 1000 });
  } finally {
    client.close();
  }
}

const approval = await consume("approve");
if (approval.state !== "completed" || !approval.approved)
  throw new Error("Approval missing");
const fields: WorkflowOutput = approval.fields;
const units: number = fields.received_units;
if (
  fields.invoice_id !== "INV-100" ||
  fields.finding !== "exact_match" ||
  units !== 10
)
  throw new Error("Incorrect approved invoice");
const returned = await consume("reject");
if (returned.state !== "rejected" || returned.approved || "fields" in returned)
  throw new Error("Unexpected saved return");
let rejected = false;
try {
  await consume("approve", true);
} catch (error) {
  if (
    !(error instanceof StudioRequestError) ||
    error.code !== "invalid_response"
  )
    throw error;
  rejected = true;
}
if (!rejected) throw new Error("Malformed invoice accepted");
console.log(
  "Approved result, return without result and malformed result checked.",
);
