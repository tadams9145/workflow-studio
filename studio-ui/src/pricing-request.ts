import type { JsonValue, Run } from "./types";

export const pricingWorkflowId = "finance-acr-demo-v1";
export type PricingApi = <T>(
  path: string,
  method?: string,
  body?: unknown,
) => Promise<T>;
export type OpaStatus = "none" | "in_flight";

export function requestedPrice(value: string): string | undefined {
  const trimmed = value.trim();
  const amount = trimmed.includes(".") ? trimmed : `${trimmed}.00`;
  return /^(0|[1-9][0-9]{0,17})\.[0-9]{1,6}$/.test(amount) ? amount : undefined;
}

type Example = {
  dossier: Record<string, JsonValue> & { acr_id: string };
  generation: number;
};

export type PricingIntent = {
  releaseId: string;
  requested: string;
  opaStatus: OpaStatus;
  caseKey: string;
  submissionKey: string;
  example?: Example;
  registeredGeneration?: number;
};

export function createPricingIntent(
  releaseId: string,
  requested: string,
  opaStatus: OpaStatus,
  submissionKey: string = crypto.randomUUID(),
): PricingIntent {
  return {
    releaseId,
    requested,
    opaStatus,
    caseKey: crypto.randomUUID(),
    submissionKey,
  };
}

export async function submitPricingIntent(
  api: PricingApi,
  intent: PricingIntent,
  progress?: (message: string) => void,
): Promise<Run> {
  if (!intent.example) {
    progress?.("Preparing a fresh synthetic request…");
    intent.example = await api<Example>(
      "/pricing-review/example-input",
      "POST",
      {
        requested: intent.requested,
        opa_status: intent.opaStatus,
      },
    );
  }
  const { dossier } = intent.example;
  if (intent.registeredGeneration === undefined) {
    progress?.("Registering the synthetic case…");
    const registered = await api<{ generation: number }>(
      `/finance/cases/${dossier.acr_id}`,
      "PUT",
      {
        dossier,
        expected_generation: 0,
        request_key: intent.caseKey,
      },
    );
    intent.registeredGeneration = registered.generation;
  }
  progress?.("Submitting the case for review…");
  return api<Run>("/submissions", "POST", {
    release_id: intent.releaseId,
    inputs: { dossier, generation: intent.registeredGeneration },
    idempotency_key: intent.submissionKey,
  });
}
