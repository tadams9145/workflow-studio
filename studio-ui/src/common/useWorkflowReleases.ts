import type { Release } from "@/types";
import { usePagedList } from "./usePagedList";

type Listed = Release & { status?: string };
const releaseId = (row: Listed) => row.id;

export function useWorkflowReleases(
  api: <T>(path: string) => Promise<T>,
  workflowId: string,
  generation: string,
  enabled = true,
) {
  return usePagedList(
    api,
    `/releases?${new URLSearchParams({ workflow_id: workflowId })}`,
    generation,
    releaseId,
    enabled,
  );
}
