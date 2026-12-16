import { useCallback, useEffect, useMemo, useState } from "react";
import {
  appendListItems,
  listAccessRefused,
  readListPage,
} from "./list-paging";

export function usePagedList<T>(
  api: <Result>(path: string) => Promise<Result>,
  path: string,
  identity: string,
  id: (item: T) => string,
  enabled = true,
  validate?: (rows: unknown) => T[],
  onRead?: (available: boolean) => void,
) {
  const scope = useMemo(
    () => ({ generation: 0, pending: false, requested: new Set<string>() }),
    [api, path, identity, enabled],
  );
  const [state, setState] = useState<{
    scope: typeof scope;
    items: T[];
    cursor: string | null;
    loading: boolean;
    error: string;
    refused?: boolean;
  }>();

  const read = useCallback(
    async (cursor: string | null = null) => {
      if (cursor && scope.pending) return;
      const generation = ++scope.generation;
      scope.pending = true;
      if (!cursor) scope.requested.clear();
      setState((previous) => ({
        scope,
        items: previous?.scope === scope ? previous.items : [],
        cursor,
        loading: true,
        error: "",
      }));
      try {
        const page = await readListPage<T>(api, path, cursor, scope.requested);
        if (generation !== scope.generation) return;
        const rows = validate ? validate(page.items) : page.items;
        if (cursor) scope.requested.add(cursor);
        onRead?.(true);
        setState((previous) => ({
          scope,
          items: appendListItems(
            cursor && previous?.scope === scope ? previous.items : [],
            rows,
            id,
          ),
          cursor: page.next_cursor,
          loading: false,
          error: "",
        }));
      } catch (error) {
        if (generation !== scope.generation) return;
        const refused = listAccessRefused(error);
        // A failed continuation can reflect a change of scope. Restart from page one.
        onRead?.(false);
        setState({
          scope,
          items: [],
          cursor: null,
          loading: false,
          refused,
          error:
            error instanceof Error && error.message
              ? error.message
              : "Unable to load this list.",
        });
      } finally {
        if (generation === scope.generation) scope.pending = false;
      }
    },
    [api, id, path, scope, validate, onRead],
  );

  useEffect(() => {
    if (!enabled) return;
    void read();
    return () => {
      scope.generation++;
    };
  }, [enabled, read, scope]);

  const current = state?.scope === scope ? state : undefined;
  const empty = useMemo<T[]>(() => [], [scope]);
  return {
    items: current?.items ?? empty,
    loading: current?.loading ?? true,
    error: current?.error ?? "",
    refused: current?.refused ?? false,
    refresh: () => read(),
    loadMore: current?.cursor ? () => read(current.cursor) : undefined,
  };
}
