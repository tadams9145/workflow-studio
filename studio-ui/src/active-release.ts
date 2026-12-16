import type { Release } from "./types";
import { readListPage } from "./common/list-paging";

/**
 * The newest active version of a workflow. The release list's own status is used when it is
 * present; a release listed without one is checked with its governance read. A release whose
 * governance cannot be read is passed over, so an older active version is still found.
 */
export async function findActiveRelease(
  api: <T>(path: string) => Promise<T>,
  workflowId: string,
): Promise<Release | null> {
  const versions = (await api<(Release & { status?: string })[]>("/releases"))
    .filter((version) => version.workflow_id === workflowId)
    .sort((a, b) => b.version - a.version);
  for (const version of versions) {
    let status: unknown = version.status;
    if (typeof status !== "string") {
      try {
        status = (
          await api<{ status: string }>(`/releases/${version.id}/governance`)
        ).status;
      } catch {
        continue;
      }
    }
    if (status === "active") return version;
  }
  return null;
}

/** One verified lookup, even if the active version is older than every loaded summary. */
export async function currentRelease(
  api: <T>(path: string) => Promise<T>,
  workflowId: string,
): Promise<(Release & { status?: string }) | null> {
  let row: (Release & { status: string }) | null;
  try {
    row = await api(
      `/workflows/${encodeURIComponent(workflowId)}/current-release`,
    );
  } catch (error) {
    // Pre-paging servers have no lookup route. A successful null is authoritative.
    if ((error as { statusCode?: number })?.statusCode === 404)
      return findActiveRelease(api, workflowId);
    throw error;
  }
  if (row === null) return null;
  if (
    !row ||
    row.workflow_id !== workflowId ||
    row.status !== "active" ||
    typeof row.id !== "string" ||
    !row.id ||
    !Number.isSafeInteger(row.version) ||
    row.version < 1
  )
    throw new Error("Studio returned an invalid current version.");
  return row;
}

/** Run history names its original release even after a different version becomes active. */
export async function releaseForRun(
  api: <T>(path: string) => Promise<T>,
  workflowId: string,
  releaseId: string,
): Promise<string | undefined> {
  try {
    const row = await api<Release>(
      `/releases/${encodeURIComponent(releaseId)}`,
    );
    return row?.id === releaseId && row.workflow_id === workflowId
      ? row.id
      : undefined;
  } catch (error) {
    if ((error as { statusCode?: number })?.statusCode !== 404) throw error;
    const path = `/releases?${new URLSearchParams({ workflow_id: workflowId })}`;
    const { items } = await readListPage<Release>(api, path);
    return items.find((v) => v.id === releaseId && v.workflow_id === workflowId)
      ?.id;
  }
}
