/**
 * The release view's reading of a version's life (lane 9D, `06-SPECS.md` section 9).
 *
 * The server stays the authority for every move and right; these helpers only decide which
 * controls to offer and how a state reads. A state this screen does not know offers nothing.
 */

export type LifecycleStatus =
  "published" | "active" | "quarantined" | "declined" | "retired";

export type LifecycleAction =
  "activate" | "decline" | "quarantine" | "restore" | "retire";

export type ActivationCases = {
  total: number;
  passed: number;
  ran_by: string;
  ran_at: string;
  rerun?: boolean;
};

export type VersionEntry = {
  release_id: string;
  version: number;
  digest: string;
  created_at?: string | null;
  status: string | null;
  reason?: string | null;
  changed_by?: string | null;
  changed_at?: string | null;
  decidable_until?: string | null;
  activation_cases?: ActivationCases | null;
  certification?: string | null;
  /** For the person reading only: whether they may activate this version. */
  activatable?: boolean | null;
  parts?: { operations?: string[]; rules?: string[] };
};

export type Lifecycle = {
  workflow_id: string;
  current: string | null;
  versions: VersionEntry[];
};

export type PartUse = {
  workflow_id: string;
  release_id: string;
  version: number;
  status: string | null;
};

export type CertificationRecord = {
  type_id: string;
  version: number;
  digest: string;
  process_owner?: string | null;
  security_reviewer?: string | null;
  signed_on?: string | null;
  filed_at?: string | null;
  provisional_reason?: string | null;
  entered_by: string;
  entered_at: string;
};

export type CertificationSetting = {
  mode: "off" | "required" | "provisional";
  records: CertificationRecord[];
};

const words: Record<LifecycleStatus, string> = {
  published: "Submitted, waiting for activation",
  active: "Active",
  quarantined: "Suspended",
  declined: "Declined",
  retired: "Retired",
};

/** The words for a state, or "Status unavailable" for one this screen does not know. */
export function lifecycleWords(status: unknown): string {
  return typeof status === "string" && Object.hasOwn(words, status)
    ? words[status as LifecycleStatus]
    : "Status unavailable";
}

/** The same table as `packages/workflow-studio-server/src/workflow_studio_server/interfaces/versions.py`: which moves start from which state. */
const moves: Record<
  LifecycleAction,
  { from: LifecycleStatus[]; right: string }
> = {
  activate: { from: ["published"], right: "activate" },
  decline: { from: ["published"], right: "manage_releases" },
  quarantine: { from: ["published", "active"], right: "manage_releases" },
  restore: { from: ["quarantined"], right: "manage_releases" },
  retire: { from: ["active", "quarantined"], right: "manage_releases" },
};

/** The controls a person may be offered for a version in a given state. */
export function lifecycleActions(
  status: unknown,
  permissions: readonly string[],
): LifecycleAction[] {
  if (typeof status !== "string" || !Object.hasOwn(words, status)) return [];
  return (Object.keys(moves) as LifecycleAction[]).filter(
    (action) =>
      moves[action].from.includes(status as LifecycleStatus) &&
      permissions.includes(moves[action].right),
  );
}

/**
 * The controls a Releases row offers the person reading it (H8-02): the state table's moves
 * for their rights, with Activate only where the server answered that this person may activate
 * the version, having neither edited, submitted nor confirmed it. Any other answer, or none,
 * offers no Activate.
 */
export function releaseRowActions(
  status: unknown,
  permissions: readonly string[],
  activatable: boolean | null | undefined,
): LifecycleAction[] {
  return lifecycleActions(status, permissions).filter(
    (action) => action !== "activate" || activatable === true,
  );
}

/** Said to a person with the activate right who may not activate this version. Names no one. */
export function activationWithheld(
  status: unknown,
  permissions: readonly string[],
  activatable: boolean | null | undefined,
): string | null {
  return status === "published" &&
    permissions.includes("activate") &&
    activatable === false
    ? "Another person must activate this version."
    : null;
}

export const actionLabels: Record<LifecycleAction, string> = {
  activate: "Activate",
  decline: "Decline",
  quarantine: "Suspend",
  restore: "Restore",
  retire: "Retire",
};

export const actionDone: Record<LifecycleAction, string> = {
  activate: "activated",
  decline: "declined",
  quarantine: "suspended",
  restore: "restored",
  retire: "retired",
};

/** What a person is told before a move that cannot be undone. */
export function actionWarning(action: LifecycleAction): string | null {
  if (action === "retire")
    return "Retiring is final. New requests are refused. Requests already waiting can be decided for 14 days, or until their own deadline if sooner; on a suspended version they close now.";
  if (action === "decline")
    return "Declining is final. This version can never run. The reason is shown to its editors.";
  return null;
}

/** One line under a version that says what its state means now. */
export function lifecycleNote(
  entry: VersionEntry,
  current: string | null,
): string | null {
  switch (entry.status) {
    case "declined":
      return entry.reason ? `Declined: ${entry.reason}` : "Declined.";
    case "retired":
      return entry.decidable_until
        ? `Retired. Waiting requests can be decided until ${entry.decidable_until}.`
        : "Retired. New requests are refused.";
    case "quarantined":
      return "Suspended. New requests and decisions are refused until it is restored and activated again.";
    case "published":
      return entry.changed_by
        ? "Restored. It must be activated again before requests can run."
        : "Waiting for a release owner to activate it.";
    case "active":
      return entry.release_id === current
        ? "The current version."
        : "Active, but a newer version is current.";
    default:
      return null;
  }
}

/** How the cases run at activation read. */
export function activationCasesLine(
  cases: ActivationCases | null | undefined,
): string | null {
  if (!cases) return null;
  if (cases.rerun === false)
    return `Cases from submission stand: ${cases.passed} of ${cases.total} passed (the type is offered only at a newer version).`;
  return `Cases run again at activation: ${cases.passed} of ${cases.total} passed.`;
}

/** Group the release list by workflow, newest version first. */
export function workflowsOf(
  releases: readonly {
    id: string;
    workflow_id: string;
    version: number;
    status?: string | null;
  }[],
): { workflow_id: string; versions: number; current: number | null }[] {
  const grouped = new Map<
    string,
    { versions: number; current: number | null }
  >();
  for (const release of releases) {
    const entry = grouped.get(release.workflow_id) ?? {
      versions: 0,
      current: null,
    };
    entry.versions += 1;
    if (
      release.status === "active" &&
      (entry.current === null || release.version > entry.current)
    )
      entry.current = release.version;
    grouped.set(release.workflow_id, entry);
  }
  return [...grouped.entries()]
    .map(([workflow_id, entry]) => ({ workflow_id, ...entry }))
    .sort((a, b) => a.workflow_id.localeCompare(b.workflow_id));
}

/** The refusals this view words for people; anything else keeps the server's message. */
export function lifecycleRefusal(error: unknown): string {
  const code =
    typeof error === "object" && error && "code" in error
      ? error.code
      : undefined;
  const message =
    typeof error === "object" &&
    error &&
    "message" in error &&
    typeof error.message === "string"
      ? error.message
      : "The version's state could not be changed.";
  switch (code) {
    case "certification_required":
      return "This type version has no certification record that counts here. Enter it under Certification first.";
    case "type_cases_failing":
    case "pricing_cases_failing":
      return "The frozen cases no longer pass against this version, so it was not activated.";
    case "independent_activator_required":
      return "Another person must activate this version.";
    case "decline_reason_required":
      return "Give the editors a reason to decline.";
    case "release_state":
      return "That change is not possible from this version's state. Reload to see its state.";
    case "permission_denied":
      return "Your current role cannot change this version.";
    default:
      return message;
  }
}

/** One value in the "what changed" table: text as written, anything else as JSON. */
export function shownValue(value: unknown): string {
  if (value === undefined || value === null) return "Not present";
  return typeof value === "string" ? value : JSON.stringify(value);
}

/** Said where a person without a release right follows a direct link to Releases. */
export const releasesUnavailable =
  "Your role cannot manage releases. A release owner activates, suspends and retires versions.";

/** The live summary of the workflow list: loading, empty, or how many there are. */
export function releasesOverview(
  releases: readonly unknown[] | null,
  workflows: number,
  failed: boolean,
): string {
  if (releases === null) return failed ? "" : "Loading versions…";
  if (workflows === 0) return "No version has been submitted yet.";
  return `${workflows} workflow${workflows === 1 ? " has" : "s have"} submitted versions. Choose one to see its versions.`;
}

/** The live summary of one workflow's versions: loading, or how many and which is current. */
export function versionsOverview(
  chosen: string | null,
  lifecycle: Lifecycle | null,
  failed: boolean,
): string {
  if (chosen === null) return "";
  if (lifecycle === null) return failed ? "" : `Loading ${chosen}…`;
  const count = lifecycle.versions.length;
  const current = lifecycle.versions.find(
    (v) => v.release_id === lifecycle.current,
  );
  return `${lifecycle.workflow_id} has ${count} version${count === 1 ? "" : "s"}. ${
    current ? `Version ${current.version} is current.` : "No version is active."
  }`;
}

/**
 * Why a person sees no Activate control on a submitted version because of their role: said
 * for anyone without the activate right, in the Builder's words. Names no one.
 */
export function activationRoleNote(
  status: unknown,
  permissions: readonly string[],
): string | null {
  return status === "published" && !permissions.includes("activate")
    ? "Your role cannot activate versions. A release owner activates this version after reading its evidence."
    : null;
}
