/**
 * The three steps from a draft to a submitted version, and where a draft stands in them.
 * Nothing here decides anything: each line repeats what the Builder and the server's
 * answer about the example cases already say on the page.
 */

/** What the example cases panel holds, reduced to what the steps say. */
export interface CaseProgress {
  /** Cases were edited here and not run again. */
  changed: boolean;
  /** How many cases have a result, and how many of those passed. None before a run. */
  total: number;
  passed: number;
  /** The server allows the summary to be confirmed for these results. */
  enough: boolean;
  /** The summary is confirmed for these results. */
  confirmed: boolean;
  /** The server's readiness to submit, and how many things it still asks for. */
  ready: boolean;
  blockers: number;
  /**
   * The version this exact draft and confirmation were submitted as: one submitted from
   * this panel, or one the server recorded for them earlier.
   */
  submitted: number | null;
  /** Whether the workflow's newest version could be compared with this draft. */
  versions: "known" | "checking" | "unknown";
}

/**
 * The workflow's newest version as the server recorded it: the draft revision it was
 * submitted from and the confirmation it carries. Otherwise, why there is none to show.
 */
export type Recorded =
  | {
      workflow: string;
      version: number;
      revision: number;
      confirmation: string;
    }
  | "none"
  | "checking"
  | "unknown";

type Confirmed = {
  revision: number;
  results_digest: string;
  summary_digest: string;
  confirmed_by: string;
  confirmed_at: string;
};

/** One confirmation, as text that is equal only for the same confirmation. */
export function confirmationKey(confirmation: Confirmed): string {
  return JSON.stringify([
    confirmation.revision,
    confirmation.results_digest,
    confirmation.summary_digest,
    confirmation.confirmed_by,
    confirmation.confirmed_at,
  ]);
}

/** A version's evidence as the server answered, kept only if it is the version asked for. */
export function recordedFrom(
  answer: {
    release_id?: unknown;
    workflow_id?: unknown;
    version?: unknown;
    revision?: unknown;
    confirmation?: Confirmed | null;
  } | null,
  asked: { id: string; workflow_id: string; version: number },
): Recorded {
  if (
    !answer ||
    answer.release_id !== asked.id ||
    answer.workflow_id !== asked.workflow_id ||
    answer.version !== asked.version ||
    typeof answer.revision !== "number" ||
    !answer.confirmation
  )
    return "unknown";
  return {
    workflow: asked.workflow_id,
    version: asked.version,
    revision: answer.revision,
    confirmation: confirmationKey(answer.confirmation),
  };
}

/**
 * The version this draft was already submitted as, or null. The server answers a repeated
 * submission with the existing version only when the draft and its confirmation are the
 * same, so only that counts here: an earlier revision's version, or one confirmed for
 * other results, is not this draft's.
 */
export function recordedVersion(
  recorded: Recorded,
  draft: { workflow: string; revision: number; confirmation: string | null },
): number | null {
  return typeof recorded === "object" &&
    recorded.workflow === draft.workflow &&
    recorded.revision === draft.revision &&
    draft.confirmation !== null &&
    recorded.confirmation === draft.confirmation
    ? recorded.version
    : null;
}

type CasesNow = {
  run: { results: { passed: boolean }[]; results_digest: string } | null;
  confirmation: { results_digest: string } | null;
  can_confirm: boolean;
  ready: boolean;
  blockers: string[];
};

export function caseProgress(
  state: CasesNow,
  dirty: boolean,
  submitted: number | null,
  versions: CaseProgress["versions"] = "known",
): CaseProgress {
  const results = state.run?.results ?? [];
  return {
    changed: dirty,
    total: results.length,
    passed: results.filter((result) => result.passed).length,
    enough: state.can_confirm,
    confirmed:
      !dirty &&
      !!state.run &&
      state.confirmation?.results_digest === state.run.results_digest,
    ready: state.ready,
    blockers: state.blockers.length,
    submitted,
    versions,
  };
}

export interface ReleaseStep {
  key: "build" | "test" | "submit";
  title: string;
  /** Finished, the one to do now, or waiting on an earlier step. */
  state: "done" | "now" | "later";
  status: string;
}

function test(
  progress: CaseProgress | "unread" | null,
): [ReleaseStep["state"], string] {
  if (!progress) return ["now", "Reading the example cases"];
  if (progress === "unread") return ["now", "Example cases could not be read"];
  if (progress.changed) return ["now", "Cases changed. Run them again"];
  if (!progress.total) return ["now", "Example cases not run yet"];
  const { passed, total } = progress;
  if (passed < total) return ["now", `${passed} of ${total} cases passed`];
  if (!progress.enough && !progress.confirmed)
    return [
      "now",
      `${total} ${total === 1 ? "case" : "cases"} passed, but more are needed`,
    ];
  return ["done", `All ${total} cases passed`];
}

export function submissionCheck(versions: CaseProgress["versions"]): string | undefined {
  if (versions === "checking") return "Confirmed. Checking for a submitted version";
  if (versions === "unknown") return "Confirmed. Submitted versions could not be checked";
}

function submit(
  progress: CaseProgress,
  canPublish: boolean,
): [ReleaseStep["state"], string] {
  if (progress.submitted !== null)
    return ["done", `Version ${progress.submitted} submitted for activation`];
  if (!progress.confirmed) return ["now", "Read and confirm the summary"];
  if (progress.blockers)
    return [
      "now",
      `${progress.blockers} ${progress.blockers === 1 ? "thing" : "things"} to do before submitting`,
    ];
  if (!progress.ready) return ["now", "Not ready to submit yet"];
  const checking = submissionCheck(progress.versions);
  if (checking) return ["now", checking];
  return [
    "now",
    canPublish
      ? "Ready to submit for activation"
      : "Ready for a person who may publish",
  ];
}

export function releaseSteps({
  saved,
  unsaved,
  progress,
  canPublish,
}: {
  /** The draft has been saved at least once. */
  saved: boolean;
  /** The draft on screen differs from the saved one. */
  unsaved: boolean;
  /** Null while the example cases are being read; "unread" when they cannot be shown. */
  progress: CaseProgress | "unread" | null;
  canPublish: boolean;
}): ReleaseStep[] {
  const built = saved && !unsaved;
  const [tested, testing] = built
    ? test(progress)
    : (["later", "Save the draft to test it"] as const);
  const [submitted, submitting] =
    tested === "done" && progress && progress !== "unread"
      ? submit(progress, canPublish)
      : (["later", "Pass the example cases first"] as const);
  return [
    {
      key: "build",
      title: "Build",
      state: built ? "done" : "now",
      status: built
        ? "Draft saved"
        : saved
          ? "Unsaved changes"
          : "Not saved yet",
    },
    { key: "test", title: "Test", state: tested, status: testing },
    { key: "submit", title: "Submit", state: submitted, status: submitting },
  ];
}
