export type ListPage<T> = { items: T[]; next_cursor: string | null };

type Read = <T>(path: string) => Promise<T>;

export function listAccessRefused(error: unknown) {
  const status = (error as { statusCode?: number })?.statusCode;
  return status === 401 || status === 403 || status === 422;
}

export async function readListPage<T>(
  api: Read,
  path: string,
  cursor: string | null = null,
  requested?: ReadonlySet<string>,
): Promise<ListPage<T>> {
  const [endpoint, search] = path.split("?", 2);
  const query = new URLSearchParams(search);
  query.set("limit", "50");
  if (cursor) query.set("cursor", cursor);
  const page = await api<ListPage<T> | T[]>(`${endpoint}?${query}`);
  if (Array.isArray(page)) {
    if (cursor) throw new Error("Studio returned an unreadable continuation.");
    if (query.has("needs_attention"))
      throw new Error("This Studio cannot filter overdue reviews.");
    const status = query.get("status");
    const workflow = query.get("workflow_id");
    const filtered = status
      ? page.filter(
          (item) =>
            item &&
            typeof item === "object" &&
            "status" in item &&
            item.status === status,
        )
      : page;
    const items = workflow
      ? filtered.filter(
          (item) =>
            item &&
            typeof item === "object" &&
            "workflow_id" in item &&
            item.workflow_id === workflow,
        )
      : filtered;
    return { items, next_cursor: null };
  }
  if (
    !page ||
    !Array.isArray(page.items) ||
    page.items.length > 50 ||
    (page.next_cursor !== null &&
      (typeof page.next_cursor !== "string" ||
        !page.next_cursor ||
        page.next_cursor.length > 512 ||
        page.next_cursor === cursor ||
        (requested && !nextListCursor(page.next_cursor, requested))))
  )
    throw new Error("Studio returned an unreadable list.");
  return page;
}

export function appendListItems<T>(
  current: readonly T[],
  next: readonly T[],
  id: (item: T) => string,
): T[] {
  const items = new Map(current.map((item) => [id(item), item]));
  for (const item of next) {
    const key = id(item);
    if (!items.has(key)) items.set(key, item);
  }
  return [...items.values()];
}

export const nextListCursor = (
  next: string | null,
  requested: ReadonlySet<string>,
) => (next && !requested.has(next) ? next : null);

export const filterList = (path: string, status: string) =>
  status ? `${path}?${new URLSearchParams({ status })}` : path;

/** Both the packet and deadline lists must apply the same server-side filter. */
export const reviewListPath = (path: string, filter: string) =>
  filter === "attention"
    ? `${path}?needs_attention=true`
    : filterList(path, filter === "all" ? "" : filter);
