/**
 * A version's status as the server reports it. Declined and retired are lifecycle states
 * (lane 9D), worded as the release lifecycle view words them.
 */
export type VersionStatus =
  | "published"
  | "active"
  | "quarantined"
  | "declined"
  | "retired";

const words: Record<VersionStatus, string> = {
  published: "Submitted, waiting for activation",
  active: "Active",
  quarantined: "Suspended",
  declined: "Declined",
  retired: "Retired",
};

/** What is shown for a status the server reported that this screen does not know. */
const unavailable = "Status unavailable";

/** The words people read for a version's status, or null when the status is not known. */
export function versionStatusWords(status: unknown): string | null {
  return typeof status === "string" && Object.hasOwn(words, status)
    ? words[status as VersionStatus]
    : null;
}

/** True while no status has been read for the version at all. */
function unread(status: unknown): boolean {
  return status === undefined || status === null;
}

/**
 * The builder heading's version label. While the status has not been read it keeps the
 * earlier wording; a status that was read but is not known is called unavailable. `settled`
 * says that a missing status will not arrive, so it is called unavailable as well.
 */
export function versionBadge(
  version: number,
  status?: unknown,
  settled = false,
): string {
  const label =
    versionStatusWords(status) ??
    (unread(status) && !settled ? "Published" : unavailable);
  return `${label} · v${version}`;
}

const headingStates = {
  published: "submitted",
  active: "active",
  quarantined: "suspended",
  declined: "declined",
  retired: "retired",
} as const;

/** The builder heading's label and colour state for the open draft and the version shown. */
export function headingVersion(
  dirty: boolean,
  release: { version: number } | null,
  status?: unknown,
  settled = false,
): {
  label: string;
  state:
    | "unsaved"
    | "draft"
    | "published"
    | "submitted"
    | "active"
    | "suspended"
    | "declined"
    | "retired"
    | "unavailable";
} {
  if (dirty) return { label: "Unsaved draft", state: "unsaved" };
  if (!release) return { label: "Draft", state: "draft" };
  return {
    label: versionBadge(release.version, status, settled),
    state: versionStatusWords(status)
      ? headingStates[status as VersionStatus]
      : unread(status) && !settled
        ? "published"
        : "unavailable",
  };
}

/** The control offered to a person who may suspend and restore versions. */
export function suspensionControl(
  canManage: boolean,
  status: unknown,
): "suspend" | "restore" | null {
  if (!canManage) return null;
  if (status === "published" || status === "active") return "suspend";
  return status === "quarantined" ? "restore" : null;
}

export interface ReleaseStanding {
  status: string;
  changeLabel: string;
  change: string;
  note: string | null;
}

/**
 * How the pricing release panel words a version's status and its last change. The status
 * label is the heading's. A version that was submitted and never changed is waiting for its
 * first activation; a submitted version with a recorded change was restored after a
 * suspension, which its own lines say.
 */
export function releaseStanding(governance: {
  status: unknown;
  changed_by?: string | null;
  changed_at?: string | null;
}): ReleaseStanding {
  const changed = governance.changed_by
    ? `${governance.changed_by} at ${governance.changed_at}`
    : null;
  if (governance.status === "quarantined")
    return {
      status: words.quarantined,
      changeLabel: "Suspended by",
      change: changed ?? "Not recorded",
      note: "New requests are refused and waiting requests cannot be decided until this version is restored and activated again.",
    };
  if (governance.status === "active")
    return {
      status: words.active,
      changeLabel: "Activated by",
      change: changed ?? "Not yet",
      note: null,
    };
  if (governance.status === "declined")
    return {
      status: words.declined,
      changeLabel: "Declined by",
      change: changed ?? "Not recorded",
      note: "This version was declined. It cannot be activated; its editors can change the draft and submit it again.",
    };
  if (governance.status === "retired")
    return {
      status: words.retired,
      changeLabel: "Retired by",
      change: changed ?? "Not recorded",
      note: "This version was retired. New requests are refused.",
    };
  if (governance.status !== "published")
    return {
      status: unavailable,
      changeLabel: "Last changed by",
      change: changed ?? "Not recorded",
      note: "This version's status could not be read, so it cannot be changed here.",
    };
  return changed
    ? {
        status: words.published,
        changeLabel: "Restored by",
        change: changed,
        note: "This version was restored. It must be activated again before requests can run.",
      }
    : {
        status: words.published,
        changeLabel: "Activated by",
        change: "Not yet",
        note: null,
      };
}

/** One version as the release list gives it. Its status is absent when it cannot be verified. */
export interface ListedVersion {
  id: string;
  workflow_id: string;
  version: number;
  status?: string;
}

/**
 * Every version of one workflow, newest first. A version submitted in this session is
 * included even when the list does not have it yet.
 */
export function orderVersions<T extends ListedVersion>(
  listed: readonly T[],
  workflowId: string,
  submitted: T | null,
): T[] {
  const versions = listed.filter((item) => item.workflow_id === workflowId);
  if (
    submitted?.workflow_id === workflowId &&
    !versions.some((item) => item.id === submitted.id)
  )
    versions.unshift(submitted);
  return versions.sort((a, b) => b.version - a.version);
}

/**
 * The version the release panel shows: the one chosen, else the one submitted in this
 * session, else the newest.
 */
export function shownVersion<T extends ListedVersion>(
  versions: readonly T[],
  chosen: string | undefined,
  submitted: { id: string } | null,
): T | null {
  return (
    versions.find((item) => item.id === chosen) ??
    versions.find((item) => item.id === submitted?.id) ??
    versions[0] ??
    null
  );
}

/**
 * What the builder heading describes while a release panel is on screen: the version the
 * panel shows, with the status the panel has read since it was put on screen and otherwise
 * the status the release list gives now. `read` holds no status when the panel has only just
 * been put on screen, so a status read on an earlier visit is never used.
 */
export function panelHeading<T extends ListedVersion>(
  selected: T,
  read: { id: string; status: unknown } | undefined,
): { release: T; status: unknown } {
  const readNow = read?.id === selected.id && read.status !== undefined;
  return { release: selected, status: readNow ? read.status : selected.status };
}

/**
 * Why the person on screen cannot activate a version that is waiting for activation, or null
 * when they may, or when it is not waiting. The server refuses activation all the same.
 */
/**
 * True when the person wrote or submitted the version. The governance record keeps its authors
 * and its submitter (`publisher`) apart, and the submitter is not always among the authors.
 */
export function wroteOrSubmitted(
  subject: string,
  governance: { authors: readonly string[]; publisher?: string } | null,
): boolean {
  return !!governance && (governance.authors.includes(subject) || governance.publisher === subject);
}

export function activationNote(
  canActivate: boolean,
  subject: string,
  governance: { status: string; authors: readonly string[]; publisher?: string } | null,
  confirmer?: string | null,
): string | null {
  if (governance?.status !== "published") return null;
  if (!canActivate)
    return "Your role cannot activate versions. A release owner activates this version after reading its evidence.";
  if (wroteOrSubmitted(subject, governance))
    return "You wrote or submitted this version, so another person must activate it.";
  if (confirmedIt(subject, confirmer))
    return "You confirmed this version's cases and summary, so another person must activate it.";
  return null;
}

/** True when the person confirmed the cases and summary frozen with the version. */
export function confirmedIt(subject: string, confirmer?: string | null): boolean {
  return !!subject && typeof confirmer === "string" && confirmer === subject;
}

/** The workflow a version list belongs to, and the person it was read for where that matters. */
export function versionsKey(workflowId: string, scope = ""): string {
  return `${workflowId}|${scope}`;
}

/** A version list together with the key it was read for. */
export interface HeldVersions<T> {
  key: string;
  list: T[];
}

export function holdVersions<T>(key: string, list: T[]): HeldVersions<T> {
  return { key, list };
}

/** The versions to show for `key`: none at all while only another key's list is held. */
export function heldVersions<T>(held: HeldVersions<T>, key: string): T[] {
  return held.key === key ? held.list : [];
}

/**
 * Whether Activate is offered. It is not offered to a person who wrote or submitted the
 * version, or who confirmed its cases and summary, since the server refuses each of them.
 * When the person on screen is not known, what is visible stays offered.
 */
export function activationOffered(
  visible: boolean,
  person: { subject: string } | undefined,
  governance: { authors: readonly string[]; publisher?: string } | null,
  confirmer?: string | null,
): boolean {
  return (
    visible &&
    !(
      person &&
      (wroteOrSubmitted(person.subject, governance) ||
        confirmedIt(person.subject, confirmer))
    )
  );
}

/**
 * The heading's label for a person who is shown no draft, such as a requester: the state of
 * the version requests go to, never "Draft" (BU-12). The newest active version is named when
 * there is one; otherwise the newest version and its state. `null` means the list could not
 * be read.
 */
export function versionsHeading(
  listed: readonly ListedVersion[] | null,
  workflowId: string,
): {
  label: string;
  state:
    | "active"
    | "submitted"
    | "suspended"
    | "declined"
    | "retired"
    | "unavailable"
    | "none";
} {
  if (listed === null)
    return { label: "Version status unavailable", state: "unavailable" };
  const versions = listed
    .filter((item) => item.workflow_id === workflowId)
    .sort((a, b) => b.version - a.version);
  const active = versions.find((item) => item.status === "active");
  const shown = active ?? versions[0];
  if (!shown) return { label: "No version yet", state: "none" };
  const words = versionStatusWords(shown.status);
  if (!words)
    return { label: `${unavailable} · v${shown.version}`, state: "unavailable" };
  return {
    label: `${words} · v${shown.version}`,
    state: headingStates[shown.status as VersionStatus],
  };
}
