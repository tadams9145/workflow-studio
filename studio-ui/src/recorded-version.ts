import { useEffect, useState } from "react";
import { recordedFrom, type Recorded } from "./release-steps";

type Read = <T>(path: string) => Promise<T>;
type Newest = { id: string; workflow_id: string; version: number };

/**
 * The newest version of the workflow as the server recorded it, read from that version's
 * evidence. It is "checking" until the versions are listed and the evidence has answered,
 * and "unknown" when the evidence cannot be read. An answer that arrives after another
 * version or workflow has taken its place is dropped.
 */
export function useRecordedVersion(
  api: Read,
  /** The workflow's newest version, when the list has one. */
  newest: Newest | undefined,
  /** Whether the workflow's versions have been listed. */
  listed: boolean,
  /** Where one version's evidence is read. */
  evidencePath: (releaseId: string) => string,
  /** False where nothing should be read. */
  enabled: boolean,
  /** Evidence belongs to the person whose session requested it. */
  identity: string,
): Recorded {
  const [read, setRead] = useState<{ id: string; identity: string; recorded: Recorded }>();
  const id = newest?.id;
  const workflow = newest?.workflow_id;
  const version = newest?.version;
  useEffect(() => {
    setRead(undefined);
    if (!enabled || !listed || !id || !workflow || version === undefined) return;
    let current = true;
    const asked = { id, workflow_id: workflow, version };
    api<Parameters<typeof recordedFrom>[0]>(evidencePath(id)).then(
      (answer) => {
        if (current) setRead({ id, identity, recorded: recordedFrom(answer, asked) });
      },
      () => {
        if (current) setRead({ id, identity, recorded: "unknown" });
      },
    );
    return () => {
      current = false;
    };
  }, [api, enabled, evidencePath, id, identity, listed, workflow, version]);
  if (!enabled || !listed) return "checking";
  if (!id) return "none";
  return read?.id === id && read.identity === identity ? read.recorded : "checking";
}
