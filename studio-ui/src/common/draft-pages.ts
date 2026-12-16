import type { Draft } from "@/types";
import { appendListItems, readListPage } from "./list-paging";
import { decodeDraft } from "./workflow-json";

type Read = <T>(
  path: string,
  method: string,
  body: undefined,
  decode: (text: string) => Promise<T>,
) => Promise<T>;

export const draftId = (item: Draft) => item.spec.id;

// Draft values must go through the lossless wire decoder, including on continuation.
export const draftPage = (
  api: Read,
  cursor: string | null = null,
  requested?: ReadonlySet<string>,
) =>
  readListPage<Draft>(
    <T>(path: string) => api<T>(path, "GET", undefined, decodeDraft),
    "/workflows",
    cursor,
    requested,
  );

/** Baselines for local recovery and the preferred starting draft may lie beyond page one.
 * Only an actual 404 means gone. Never discard local edits on a failed verification. */
export async function initialDrafts(api: Read, pinned: readonly string[]) {
  const page = await draftPage(api);
  const items = [...page.items];
  if (page.next_cursor) {
    for (const id of new Set(pinned)) {
      if (!id || items.some((row) => draftId(row) === id)) continue;
      try {
        const row = await api<Draft>(
          `/workflows/${encodeURIComponent(id)}`,
          "GET",
          undefined,
          decodeDraft,
        );
        if (draftId(row) !== id)
          throw new Error("Studio returned the wrong workflow.");
        items.push(row);
      } catch (error) {
        if ((error as { statusCode?: number })?.statusCode !== 404) throw error;
      }
    }
  }
  return { ...page, items: appendListItems([], items, draftId) };
}
