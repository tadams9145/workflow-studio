import { useCallback, useEffect, useState } from "react";
import { useWorkflowReleases } from "./common/useWorkflowReleases";
import type { Release } from "./types";
import {
  heldVersions,
  holdVersions,
  orderVersions,
  panelHeading,
  shownVersion,
  versionsKey,
  type HeldVersions,
} from "./version-status";

type Listed = Release & { status?: string };

/**
 * The versions of one workflow for its release panel, and the one the panel shows. The
 * builder heading describes that same version, with the status the panel has read for it
 * since it was put on screen, or else the status the release list gives.
 */
export function useReleaseVersions(
  api: <T>(path: string) => Promise<T>,
  workflowId: string,
  /** False while the panel is not on screen: nothing is read and nothing is held. */
  enabled: boolean,
  /** The version submitted in this session, if any. It is shown until another is chosen. */
  submitted: Release | null,
  report: (message: string) => void,
  /** What is reported when the versions cannot be read. */
  unavailable = "Unable to load submitted pricing reviews.",
  /** Whom the list is read for, where another person's list must not be shown. */
  scope = "",
) {
  const key = versionsKey(workflowId, scope);
  // The list is held with the workflow and person it was read for, so another workflow's
  // list is never shown, not even while this one's is read.
  const [held, setHeld] = useState<HeldVersions<Listed>>(() => holdVersions(key, []));
  const versions = heldVersions(held, key);
  const setVersions = useCallback(
    (next: Listed[] | ((held: Listed[]) => Listed[])) =>
      setHeld((current) =>
        holdVersions(
          key,
          typeof next === "function" ? next(heldVersions(current, key)) : next,
        ),
      ),
    [key],
  );
  const [chosen, setChosen] = useState<string>();
  const [read, setRead] = useState<{ id: string; status: unknown }>();
  const [changes, setChanges] = useState(0);
  // Which workflow and person the list was last read for, to tell "none" from "not yet".
  const [listed, setListed] = useState<string>();
  const list = useWorkflowReleases(
    api,
    workflowId,
    `${key}:${submitted?.id ?? ""}`,
    enabled,
  );
  useEffect(() => {
    if (submitted) setChosen(undefined);
    // What an earlier panel read is not kept for the panel that is put on screen next.
    setRead(undefined);
    // What is already held stays on screen while the list is read again.
    setVersions((held) =>
      enabled ? orderVersions(held, workflowId, submitted) : [],
    );
    // A list that is emptied while the panel is away has not been read when it returns.
    if (!enabled) setListed(undefined);
  }, [enabled, submitted, workflowId, setVersions]);
  useEffect(() => {
    if (!enabled || list.loading) return;
    if (list.error) {
      report(unavailable);
      return;
    }
    setVersions(orderVersions(list.items, workflowId, submitted));
    setListed(key);
  }, [
    enabled,
    list.loading,
    list.error,
    list.items,
    report,
    unavailable,
    setVersions,
    key,
    workflowId,
    submitted,
  ]);
  const onStatus = useCallback(
    (id: string, status: unknown) => {
      setRead({ id, status });
      if (typeof status === "string")
        setVersions((held) =>
          held.map((item) => (item.id === id ? { ...item, status } : item)),
        );
    },
    [setVersions],
  );
  const onChanged = useCallback(() => setChanges((count) => count + 1), []);
  const onSelect = useCallback((id: string) => {
    setRead(undefined);
    setChosen(id);
  }, []);
  const selected = shownVersion(versions, chosen, submitted);
  return {
    /** What the release panel is given, or null when there is no version to show. */
    panel: selected && {
      versions,
      loadMore: list.loading ? undefined : list.loadMore,
      selected,
      onSelect,
      onStatus,
      onChanged,
    },
    /** What the builder heading describes while the panel is on screen. */
    heading: selected && panelHeading(selected, read),
    /** How many suspensions, restores and activations the panel has sent. */
    changes,
    /** Loaded versions of the workflow, newest first, and whether the list has been read. */
    versions,
    listed: enabled && listed === key,
  };
}
