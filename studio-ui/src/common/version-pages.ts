import type { Lifecycle, VersionEntry } from "../release-lifecycle";
import { appendListItems, type ListPage } from "./list-paging";

type Page = ListPage<VersionEntry> & {
  workflow_id: string;
  current: string | null;
  current_version: number | null;
};
export type LoadedVersions = Lifecycle & {
  cursor?: string | null;
  currentVersion?: number | null;
};

/** A continuation never supplies the current version by inference from a partial list. */
export async function loadVersions(
  api: <T>(path: string) => Promise<T>,
  workflowId: string,
  previous?: LoadedVersions,
): Promise<LoadedVersions> {
  const query = new URLSearchParams({ limit: "50" });
  if (previous?.cursor) query.set("cursor", previous.cursor);
  const response = await api<Page | Lifecycle>(
    `/workflows/${encodeURIComponent(workflowId)}/versions?${query}`,
  );
  if (
    response.workflow_id !== workflowId ||
    (previous && previous.workflow_id !== workflowId)
  )
    throw new Error("Studio returned versions for a different workflow.");
  if ("versions" in response) return response;
  if (
    !Array.isArray(response.items) ||
    response.items.length > 50 ||
    (response.next_cursor !== null &&
      (!response.next_cursor ||
        typeof response.next_cursor !== "string" ||
        response.next_cursor === previous?.cursor))
  )
    throw new Error("Studio returned an unreadable list of versions.");
  return {
    workflow_id: workflowId,
    current: response.current,
    currentVersion: response.current_version,
    versions: appendListItems(
      previous?.versions ?? [],
      response.items,
      (entry) => entry.release_id,
    ),
    cursor: response.next_cursor,
  };
}
