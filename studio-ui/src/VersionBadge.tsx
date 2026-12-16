import { useEffect, useState } from "react";
import { currentRelease } from "./active-release";
import { readListPage } from "./common/list-paging";
import { Badge } from "@/components/ui/badge";
import {
  headingVersion,
  versionsHeading,
  type ListedVersion,
} from "./version-status";

/**
 * The builder heading's draft and version label. While a release panel is on screen the
 * label describes the version that panel shows, with the status the panel has read or else
 * the release list's, so the two never disagree; with neither it says the status is
 * unavailable. Otherwise the status of the last version is read once per version; while it is
 * not known the label keeps its earlier wording.
 *
 * A person who is shown no draft, such as a requester, reads the state of the version their
 * requests go to and never "Draft" (BU-12). `changes` is a number that moves whenever a
 * version may have changed, so the list is read again.
 */
export function VersionBadge({
  api,
  release,
  dirty,
  panel,
  workflowId,
  draftShown = true,
  changes = 0,
}: {
  api: <T>(path: string) => Promise<T>;
  release: { id: string; version: number } | null;
  dirty: boolean;
  /** The version a release panel shows, and its status as that panel or the list gives it. */
  panel?: { release: { id: string; version: number }; status: unknown } | null;
  /** The workflow on screen, read for a person who is shown no draft. */
  workflowId?: string;
  /** False when the person on screen is shown no draft of the workflow. */
  draftShown?: boolean;
  changes?: number;
}) {
  const [known, setKnown] = useState<{ id: string; status: string }>();
  const id = panel ? undefined : release?.id;
  useEffect(() => {
    if (!id) return;
    let current = true;
    api<{ status: string }>(
      `/releases/${encodeURIComponent(id)}/governance`,
    ).then(
      (record) => {
        if (current) setKnown({ id, status: record?.status });
      },
      () => {
        /* The label keeps its earlier wording when the status cannot be read. */
      },
    );
    return () => {
      current = false;
    };
  }, [api, id]);

  // For a person shown no draft: the versions of this workflow, with the key they were read for.
  const listFor = !draftShown && !panel && !release && workflowId ? workflowId : null;
  const [listed, setListed] = useState<{
    key: string;
    versions: ListedVersion[] | null;
  }>();
  useEffect(() => {
    if (!listFor) return;
    let current = true;
    const key = `${listFor}|${changes}`;
    // A version listed without its status has it read from its governance record, as the
    // active-version lookup does; one whose record cannot be read stays without a status.
    const read = async (): Promise<ListedVersion[] | null> => {
      const active = await currentRelease(api, listFor);
      if (active) return [active];
      const { items: versions } = await readListPage<ListedVersion>(
        api,
        `/releases?${new URLSearchParams({ workflow_id: listFor })}`,
      );
      return Promise.all(
        versions.map(async (item) =>
          item.workflow_id !== listFor || typeof item.status === "string"
            ? item
            : api<{ status: string }>(
                `/releases/${encodeURIComponent(item.id)}/governance`,
              ).then(
                (record) => ({ ...item, status: record?.status }),
                () => item,
              ),
        ),
      );
    };
    read().then(
      (versions) => {
        if (current) setListed({ key, versions });
      },
      () => {
        if (current) setListed({ key, versions: null });
      },
    );
    return () => {
      current = false;
    };
  }, [api, listFor, changes]);

  if (listFor) {
    const read =
      listed?.key === `${listFor}|${changes}` ? listed.versions : undefined;
    const shown =
      read === undefined
        ? { label: "Checking the version…", state: "checking" }
        : versionsHeading(read, listFor);
    return (
      <Badge variant="outline" data-draft-state={shown.state}>
        {shown.label}
      </Badge>
    );
  }
  const { label, state } = panel
    ? headingVersion(dirty, panel.release, panel.status, true)
    : headingVersion(
        dirty,
        release,
        known?.id === id ? known?.status : undefined,
      );
  return (
    <Badge variant="outline" data-draft-state={state}>
      {label}
    </Badge>
  );
}
