/**
 * The Releases view (lane 9D): every workflow's versions and their states, the moves a
 * release owner may make, the cases run at activation, where a part is used, and the
 * certification records of each type version.
 *
 * The shell owns the request gate and the identity; this view receives `api` and the
 * identity's rights and never re-derives them. The server decides every move; a control
 * shown here only offers what the state table allows.
 */
import {
  useCallback,
  useEffect,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Button } from "@/components/ui/button";
import { usePagedList } from "@/common/usePagedList";
import { loadVersions, type LoadedVersions } from "@/common/version-pages";
import { LoadMore } from "@/common/LoadMore";
import { PageHeader } from "@/components/PageHeader";
import {
  actionDone,
  actionLabels,
  actionWarning,
  activationRoleNote,
  activationWithheld,
  releaseRowActions,
  lifecycleNote,
  lifecycleRefusal,
  lifecycleWords,
  releasesOverview,
  releasesUnavailable,
  versionsOverview,
  workflowsOf,
  type CertificationSetting,
  type Lifecycle,
  type LifecycleAction,
  type PartUse,
  type VersionEntry,
} from "../release-lifecycle";
import {
  ActivationHistory,
  canActivateVersion,
  VerifiedActivationReplays,
  FrozenSubmissionPanel,
  type ReleaseGovernance,
} from "../PricingRelease";
import {
  changeAndRead,
  matchesGovernance,
  useFrozenEvidence,
} from "../frozen-submission";
import "./releases-view.css";

type Api = <T>(path: string, method?: string, body?: unknown) => Promise<T>;
type PrepareActivationAnnouncement = (fresh: Lifecycle) => boolean;

const releaseId = (entry: ListedRelease) => entry.id;

type ListedRelease = {
  id: string;
  workflow_id: string;
  version: number;
  status?: string | null;
};

/**
 * A live status whose words a screen reader hears as their own change: each new text is put
 * in a moment after the last one is cleared, never in the same burst as the page appearing,
 * which Orca drops as a flood of changes. Sighted readers see the same words.
 */
function DeferredStatus({
  text,
  className,
}: {
  text: string;
  className?: string;
}) {
  const [shown, setShown] = useState("");
  useEffect(() => {
    setShown("");
    if (!text) return;
    const timer = window.setTimeout(() => setShown(text), 400);
    return () => window.clearTimeout(timer);
  }, [text]);
  return (
    <p className={className} role="status">
      {shown}
    </p>
  );
}

/** What a person without a release right sees on a direct link to Releases. Nothing is read. */
export function ReleasesUnavailable() {
  return (
    <section className="releases-view" aria-labelledby="releases-heading">
      <PageHeader id="releases-heading" title="Releases" />
      <DeferredStatus text={releasesUnavailable} />
    </section>
  );
}

/** Keep every loaded page when a later version's targeted status read completes. */
export function versionReadback(
  page: LoadedVersions,
  latest: ReleaseGovernance,
): LoadedVersions {
  const target = page.versions.find(
    (row) => row.release_id === latest.release_id,
  );
  if (
    !target ||
    !matchesGovernance(
      {
        id: target.release_id,
        workflow_id: page.workflow_id,
        version: target.version,
        digest: target.digest,
      },
      latest,
    )
  )
    return page;
  return {
    ...page,
    current: latest.current?.id ?? null,
    currentVersion: latest.current?.version ?? null,
    versions: page.versions.map((row) =>
      row === target
        ? {
            ...row,
            status: latest.status,
            changed_by: latest.changed_by,
            changed_at: latest.changed_at,
            activation_cases: latest.activation_cases,
            activatable: latest.activatable,
          }
        : row,
    ),
  };
}

export default function ReleasesView({
  api,
  permissions,
  active,
}: {
  api: Api;
  permissions: readonly string[];
  /** False while another view is shown; nothing is read then. */
  active: boolean;
}) {
  const releaseList = usePagedList(
    api,
    "/releases",
    permissions.join(","),
    releaseId,
    active,
  );
  const releases =
    releaseList.loading && !releaseList.items.length ? null : releaseList.items;
  const [error, setError] = useState("");
  const [chosen, setChosen] = useState<string | null>(null);
  const [lifecycle, setLifecycle] = useState<LoadedVersions | null>(null);
  const [readingVersions, setReadingVersions] = useState(false);
  // Read one frozen submission at a time, however many versions are listed.
  const [expanded, setExpanded] = useState<string | null>(null);
  const [certifications, setCertifications] =
    useState<CertificationSetting | null>(null);
  const [notice, setNotice] = useState<{
    text: string;
    announce: boolean;
  } | null>(null);
  const shown = useRef(true);
  const selectedWorkflow = useRef<string | null>(null);
  const latestLifecycleRead = useRef(0);
  const latestNotice = useRef(0);
  const selectionSummary = useRef<HTMLHeadingElement>(null);
  const selectionFocus = useRef<{
    control: HTMLButtonElement;
    ready: boolean;
  } | null>(null);

  const loadReleases = useCallback(() => {
    api<CertificationSetting>("/certifications").then(
      (read) => shown.current && setCertifications(read),
      () => shown.current && setCertifications(null),
    );
  }, [api]);

  const loadLifecycle = useCallback(
    (
      workflowId: string,
      prepareAnnouncement?: PrepareActivationAnnouncement,
      previous?: LoadedVersions,
    ) => {
      setReadingVersions(true);
      const readNumber = ++latestLifecycleRead.current;
      const stillSelected = () =>
        shown.current &&
        selectedWorkflow.current === workflowId &&
        latestLifecycleRead.current === readNumber;
      return loadVersions(api, workflowId, previous).then(
        (read) => {
          setReadingVersions(false);
          if (!stillSelected()) return false;
          if (read?.workflow_id !== workflowId || !Array.isArray(read.versions)) {
            setLifecycle(null);
            setError("The versions do not match the selected workflow. Select it again to retry.");
            return false;
          }
          const announcedByRow = prepareAnnouncement?.(read) ?? false;
          if (selectionFocus.current) selectionFocus.current.ready = true;
          setExpanded(previous =>
            read.versions.some(row => row.release_id === previous) ? previous :
              read.versions.find(row => row.status === "published")?.release_id ??
              read.versions[0]?.release_id ?? null,
          );
          setLifecycle(read);
          return announcedByRow;
        },
        (failure: Error) => {
          if (stillSelected()) {
            setReadingVersions(false);
            selectionFocus.current = null;
            setLifecycle(null);
            setError(failure.message);
          }
          return false;
        },
      );
    },
    [api],
  );

  useEffect(() => {
    shown.current = true;
    if (active) loadReleases();
    return () => {
      shown.current = false;
      latestLifecycleRead.current += 1;
    };
  }, [active, loadReleases]);

  useEffect(() => {
    if (active && chosen) loadLifecycle(chosen);
  }, [active, chosen, loadLifecycle]);

  const changed = async (
    message: string,
    prepareAnnouncement?: PrepareActivationAnnouncement,
    workflowId = selectedWorkflow.current,
    latest?: ReleaseGovernance,
  ) => {
    if (!shown.current) return;
    loadReleases();
    void releaseList.refresh();
    if (
      (prepareAnnouncement || latest) &&
      workflowId !== selectedWorkflow.current
    )
      return;
    const noticeNumber = ++latestNotice.current;
    if (latest && lifecycle) {
      // A page read started before activation must not overwrite the confirmed state.
      latestLifecycleRead.current += 1;
      setReadingVersions(false);
      const updated = versionReadback(lifecycle, latest);
      const announcedByRow = prepareAnnouncement?.(updated) ?? false;
      setLifecycle((page) => page && versionReadback(page, latest));
      setNotice(message ? { text: message, announce: !announcedByRow } : null);
      return;
    }
    if (!prepareAnnouncement) setNotice({ text: message, announce: true });
    const announcedByRow = workflowId
      ? await loadLifecycle(workflowId, prepareAnnouncement)
      : false;
    if (prepareAnnouncement && shown.current && latestNotice.current === noticeNumber) {
      setNotice({ text: message, announce: !announcedByRow });
    }
  };

  const workflows = releases ? workflowsOf(releases) : [];
  const selectedLifecycle =
    lifecycle?.workflow_id === chosen ? lifecycle : null;
  const summary = selectedLifecycle?.cursor
    ? `${chosen} · ${selectedLifecycle.versions.length} versions loaded. ${
        selectedLifecycle.currentVersion
          ? `Version ${selectedLifecycle.currentVersion} is current.`
          : "No version is active."
      }`
    : versionsOverview(chosen, selectedLifecycle, !!error);

  // A deliberate choice has one announcement, when its own read has been rendered.
  useLayoutEffect(() => {
    const pending = selectionFocus.current;
    if (!pending?.ready || !selectedLifecycle) return;
    selectionFocus.current = null;
    if (document.activeElement === pending.control) {
      selectionSummary.current?.focus();
    }
  }, [selectedLifecycle]);

  return (
    <section className="releases-view" aria-labelledby="releases-heading">
      <PageHeader
        id="releases-heading"
        title="Releases"
        description="Every submitted version, its state, and what a release owner can do with it."
      />
      {releaseList.error && (
        <p className="releases-error" role="alert">
          {releaseList.error}
        </p>
      )}
      {error && (
        <p className="releases-error" role="alert">
          {error}
        </p>
      )}
      <p className="releases-notice" role="status">
        {notice?.announce ? notice.text : ""}
      </p>
      {notice && !notice.announce && (
        <p className="releases-notice">{notice.text}</p>
      )}
      <div className="releases-layout">
        <nav className="releases-workflows" aria-label="Workflows">
          <DeferredStatus
            className="releases-meta"
            text={
              releaseList.loadMore
                ? `${workflows.length} workflows loaded. Choose one to see its versions.`
                : releasesOverview(
                    releases,
                    workflows.length,
                    !!error || !!releaseList.error,
                  )
            }
          />
          <ul>
            {workflows.map((workflow) => (
              <li key={workflow.workflow_id}>
                <button
                  type="button"
                  aria-current={
                    chosen === workflow.workflow_id ? "true" : undefined
                  }
                  className={chosen === workflow.workflow_id ? "active" : ""}
                  onClick={(event) => {
                    latestNotice.current += 1;
                    setNotice(null);
                    setError("");
                    selectionFocus.current = {
                      control: event.currentTarget,
                      ready: false,
                    };
                    setLifecycle(null);
                    if (selectedWorkflow.current === workflow.workflow_id) {
                      void loadLifecycle(workflow.workflow_id);
                      return;
                    }
                    selectedWorkflow.current = workflow.workflow_id;
                    setChosen(workflow.workflow_id);
                  }}
                >
                  <span className="releases-workflow-id">
                    {workflow.workflow_id}
                  </span>
                  <span className="releases-meta">
                    {workflow.versions} version
                    {workflow.versions === 1 ? "" : "s"}
                    {releaseList.loadMore
                      ? " loaded"
                      : workflow.current === null
                        ? " · none active"
                        : ` · current v${workflow.current}`}
                  </span>
                </button>
              </li>
            ))}
          </ul>
          <LoadMore
            load={releaseList.loadMore}
            disabled={releaseList.loading}
          />
        </nav>
        <div className="releases-detail min-w-0">
          {chosen === null && (
            <p className="releases-meta">
              Choose a workflow to see its versions.
            </p>
          )}
          {selectedLifecycle ? (
            <h2
              ref={selectionSummary}
              tabIndex={-1}
              className="releases-meta releases-selection-summary"
            >
              {summary}
            </h2>
          ) : (
            summary && <p className="releases-meta">{summary}</p>
          )}
          {selectedLifecycle && (
            <ol
              className="releases-versions min-w-0"
              aria-label={`Versions of ${selectedLifecycle.workflow_id}`}
            >
              {selectedLifecycle.versions.map((entry) => (
                <VersionRow
                  key={JSON.stringify([
                    selectedLifecycle.workflow_id,
                    entry.release_id,
                    entry.digest,
                    entry.version,
                  ])}
                  api={api}
                  workflowId={selectedLifecycle.workflow_id}
                  expanded={expanded === entry.release_id}
                  toggle={() => setExpanded(expanded === entry.release_id ? null : entry.release_id)}
                  entry={entry}
                  current={selectedLifecycle.current}
                  permissions={permissions}
                  onChanged={(message, prepareAnnouncement, latest) =>
                    changed(
                      message,
                      prepareAnnouncement,
                      selectedLifecycle.workflow_id,
                      latest,
                    )
                  }
                />
              ))}
            </ol>
          )}
          {selectedLifecycle?.cursor && (
            <Button
              type="button"
              variant="outline"
              disabled={readingVersions}
              onClick={() =>
                void loadLifecycle(
                  selectedLifecycle.workflow_id,
                  undefined,
                  selectedLifecycle,
                )
              }
            >
              Load more versions
            </Button>
          )}
        </div>
      </div>
      <Certifications
        api={api}
        setting={certifications}
        canEnter={permissions.includes("manage_releases")}
        onEntered={() => changed("Certification record entered.")}
      />
    </section>
  );
}

function VersionRow({
  api,
  workflowId,
  expanded,
  toggle,
  entry,
  current,
  permissions,
  onChanged,
}: {
  api: Api;
  workflowId: string;
  expanded: boolean;
  toggle: () => void;
  entry: VersionEntry;
  current: string | null;
  permissions: readonly string[];
  onChanged: (
    message: string,
    prepareAnnouncement?: PrepareActivationAnnouncement,
    latest?: ReleaseGovernance,
  ) => Promise<void>;
}) {
  const [confirming, setConfirming] = useState<LifecycleAction | null>(null);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [usage, setUsage] = useState<Record<string, PartUse[]> | null>(null);
  const versionHeading = useRef<HTMLHeadingElement>(null);
  const partsSummary = useRef<HTMLElement>(null);
  const declineReason = useRef<HTMLTextAreaElement>(null);
  const keepButton = useRef<HTMLButtonElement>(null);
  const actionButtons = useRef<
    Partial<Record<LifecycleAction, HTMLButtonElement | null>>
  >({});
  const returnFocus = useRef<LifecycleAction | null>(null);
  const focusActivatedHeading = useRef(false);
  const stateId = useId();
  const warningId = useId();
  const base = `/releases/${encodeURIComponent(entry.release_id)}`;
  const target = {
    id: entry.release_id,
    workflow_id: workflowId,
    version: entry.version,
    digest: entry.digest,
  };
  const evidence = useFrozenEvidence(api, target, expanded);
  const [record, setRecord] = useState<ReleaseGovernance | "failed" | null>(null);
  const [unchecked, setUnchecked] = useState(false);
  const justRead = useRef<ReleaseGovernance | null>(null);
  useEffect(() => {
    const readback = justRead.current;
    justRead.current = null;
    if (
      expanded &&
      readback &&
      readback.status === entry.status &&
      matchesGovernance(target, readback)
    ) {
      setRecord(readback);
      return;
    }
    setRecord(null);
    if (!expanded) return;
    let current = true;
    api<ReleaseGovernance>(`${base}/governance`).then(
      value => {
        if (!current) return;
        setRecord(matchesGovernance(target, value) && value.status === entry.status ? value : "failed");
      },
      () => current && setRecord("failed"),
    );
    return () => { current = false; };
  }, [api, base, entry, expanded, workflowId]);
  const governance =
    record && record !== "failed" && record.status === entry.status
      ? record
      : null;
  const actions = unchecked
    ? []
    : releaseRowActions(
        entry.status,
        permissions,
        canActivateVersion(
          expanded && entry.activatable === true,
          target,
          governance,
          evidence,
        ),
      );
  const withheld = activationWithheld(
    entry.status,
    permissions,
    entry.activatable,
  );
  useLayoutEffect(() => {
    if (confirming) {
      (declineReason.current ?? keepButton.current)?.focus();
    } else if (returnFocus.current) {
      actionButtons.current[returnFocus.current]?.focus();
      returnFocus.current = null;
    }
  }, [confirming]);

  useLayoutEffect(() => {
    if (entry.status === "active" && focusActivatedHeading.current) {
      focusActivatedHeading.current = false;
      versionHeading.current?.focus();
    }
  }, [entry.status]);

  const run = async (action: LifecycleAction, control: HTMLButtonElement) => {
    if (busy || !actions.includes(action)) return;
    setBusy(true);
    setError("");
    if (action === "activate") {
      const { answer, latest, failure } = await changeAndRead(
        api,
        target,
        action,
      );
      if (!latest) {
        setUnchecked(true);
        setRecord("failed");
        setError(
          "The activation status could not be checked. Select the workflow again before changing this version.",
        );
        setBusy(false);
        return;
      }
      justRead.current = latest;
      const activated = latest.status === "active";
      if (!activated)
        setError(
          failure
            ? lifecycleRefusal(failure)
            : "This version is no longer active. Check its latest status.",
        );
      const prepareAnnouncement: PrepareActivationAnnouncement = (fresh) => {
        const updated = fresh.versions.find(
          (version) => version.release_id === entry.release_id,
        );
        if (updated?.status !== "active") return false;
        const focusedControl = document.activeElement;
        focusActivatedHeading.current = focusedControl === control;
        return (
          focusActivatedHeading.current ||
          focusedControl === partsSummary.current
        );
      };
      await onChanged(
        !activated
          ? ""
          : answer
            ? `Version ${entry.version} activated.`
            : `Studio confirmed version ${entry.version} is active.`,
        prepareAnnouncement,
        latest,
      );
      setBusy(false);
      return;
    }
    const body = action === "decline" ? { reason: reason.trim() } : {};
    try {
      await api(`${base}/${action}`, "POST", body);
    } catch (failure) {
      setError(lifecycleRefusal(failure));
      setBusy(false);
      return;
    }
    if (document.activeElement === control) {
      versionHeading.current?.focus();
    }
    setConfirming(null);
    setReason("");
    await onChanged(`Version ${entry.version} ${actionDone[action]}.`);
    setBusy(false);
  };

  const showUsage = () => {
    const parts: [string, string][] = [
      ...(entry.parts?.operations ?? []).map((id): [string, string] => [
        "operation",
        id,
      ]),
      ...(entry.parts?.rules ?? []).map((id): [string, string] => ["rule", id]),
    ];
    Promise.all(
      parts.map(([kind, id]) =>
        api<PartUse[]>(`/parts/${kind}/${encodeURIComponent(id)}/usage`).then(
          (uses): [string, PartUse[]] => [id, uses],
        ),
      ),
    ).then(
      (found) => setUsage(Object.fromEntries(found)),
      (failure: Error) => setError(failure.message),
    );
  };

  const note = lifecycleNote(entry, current);
  const roleNote = activationRoleNote(entry.status, permissions);
  const noteId = `${stateId}-note`;
  const withheldId = `${stateId}-withheld`;
  const roleNoteId = `${stateId}-role`;
  // The row's state and the reasons it offers no control, read when its controls take focus.
  const about = [
    stateId,
    note && noteId,
    withheld && withheldId,
    roleNote && roleNoteId,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <li
      className="releases-version"
      data-status={entry.status ?? "unavailable"}
    >
      <div className="releases-version-head">
        <h2 ref={versionHeading} tabIndex={-1} aria-describedby={stateId}>
          Version {entry.version}
        </h2>
        <span id={stateId} className="releases-state">
          {lifecycleWords(entry.status)}
        </span>
        {entry.release_id === current && (
          <span className="releases-current">Current</span>
        )}
        {entry.certification && (
          <span className="releases-certified">
            {entry.certification === "provisionally certified"
              ? "Provisionally certified"
              : "Certified"}
          </span>
        )}
      </div>
      {note && (
        <p id={noteId} className="releases-note">
          {note}
        </p>
      )}
      {withheld && (
        <p id={withheldId} className="releases-note">
          {withheld}
        </p>
      )}
      {roleNote && (
        <p id={roleNoteId} className="releases-note">
          {roleNote}
        </p>
      )}
      {entry.changed_by && (
        <p className="releases-meta">
          Last changed by {entry.changed_by} at {entry.changed_at}
        </p>
      )}
      <p className="releases-meta releases-digest">
        {typeof entry.digest === "string" ? `Digest ${entry.digest.slice(0, 12)}…` : "Digest unavailable"}
      </p>
      <Button
        type="button"
        variant="outline"
        aria-expanded={expanded}
        aria-controls={`${stateId}-submission`}
        aria-describedby={stateId}
        disabled={busy}
        onClick={toggle}
      >
        {expanded ? "Hide" : "Show"} submitted evidence for version {entry.version}
      </Button>
      <div id={`${stateId}-submission`} hidden={!expanded}>
        {expanded && (
          record === "failed" ? (
            <p role="alert">This version’s status could not be verified. Select the workflow again to retry.</p>
          ) : governance ? (
            <FrozenSubmissionPanel governance={governance} evidence={evidence} target={target} />
          ) : (
            <p role="status">Checking the submitted version…</p>
          )
        )}
      </div>
      {(entry.activation_cases ||
        governance?.submission_policy === "required") && (
        <ActivationHistory entry={entry} />
      )}
      {expanded && governance && (
        <VerifiedActivationReplays
          api={api}
          target={target}
          governance={governance}
          evidence={evidence}
        />
      )}
      {actions.length > 0 && confirming === null && (
        <div className="releases-actions">
          {actions.map((action) => (
            <Button
              key={action}
              ref={(node) => {
                actionButtons.current[action] = node;
              }}
              type="button"
              variant={action === "activate" ? "default" : "outline"}
              aria-disabled={busy || undefined}
              onClick={(event) => {
                if (busy) return;
                if (actionWarning(action)) {
                  setError("");
                  setConfirming(action);
                } else {
                  void run(action, event.currentTarget);
                }
              }}
            >
              {actionLabels[action]}
            </Button>
          ))}
        </div>
      )}
      {confirming && (
        <div
          className="releases-confirm"
          role="group"
          aria-label={`${actionLabels[confirming]} version ${entry.version}`}
        >
          <p id={warningId}>{actionWarning(confirming)}</p>
          {confirming === "decline" && (
            <label className="releases-field">
              <span>Reason shown to the editors</span>
              <textarea
                ref={declineReason}
                aria-describedby={warningId}
                value={reason}
                maxLength={500}
                onChange={(event) => setReason(event.target.value)}
              />
            </label>
          )}
          <div className="releases-actions">
            <Button
              ref={keepButton}
              type="button"
              variant="outline"
              aria-describedby={confirming === "retire" ? warningId : undefined}
              aria-disabled={busy || undefined}
              onClick={() => {
                if (busy) return;
                returnFocus.current = confirming;
                setError("");
                setConfirming(null);
              }}
            >
              Keep it
            </Button>
            <Button
              type="button"
              disabled={!busy && confirming === "decline" && !reason.trim()}
              aria-disabled={busy || undefined}
              onClick={(event) => void run(confirming, event.currentTarget)}
            >
              {actionLabels[confirming]} version {entry.version}
            </Button>
          </div>
        </div>
      )}
      <p className="releases-error releases-action-error" role="alert">
        {error}
      </p>
      <details
        className="releases-usage"
        onToggle={(event) => {
          if ((event.target as HTMLDetailsElement).open && usage === null)
            showUsage();
        }}
      >
        <summary ref={partsSummary} aria-describedby={about}>
          Where this version's parts are used
        </summary>
        {usage === null && <p className="releases-meta">Loading…</p>}
        {usage &&
          Object.entries(usage).map(([part, uses]) => (
            <div key={part} className="releases-part">
              <h3>{part}</h3>
              <ul>
                {uses.map((use) => (
                  <li key={use.release_id}>
                    {use.workflow_id} v{use.version} ·{" "}
                    {lifecycleWords(use.status)}
                  </li>
                ))}
              </ul>
            </div>
          ))}
      </details>
    </li>
  );
}

function Certifications({
  api,
  setting,
  canEnter,
  onEntered,
}: {
  api: Api;
  setting: CertificationSetting | null;
  canEnter: boolean;
  onEntered: () => void;
}) {
  const [form, setForm] = useState({
    type_id: "",
    version: "1",
    process_owner: "",
    security_reviewer: "",
    signed_on: "",
    filed_at: "",
    provisional_reason: "",
  });
  const [provisional, setProvisional] = useState(false);
  const [error, setError] = useState("");
  if (!setting) return null;
  const field = (name: keyof typeof form, label: string, hint?: string) => (
    <label className="releases-field">
      <span>{label}</span>
      <input
        value={form[name]}
        placeholder={hint}
        onChange={(event) => setForm({ ...form, [name]: event.target.value })}
      />
    </label>
  );
  const submit = () => {
    setError("");
    const body = provisional
      ? {
          type_id: form.type_id,
          version: Number(form.version),
          provisional_reason: form.provisional_reason,
        }
      : {
          type_id: form.type_id,
          version: Number(form.version),
          process_owner: form.process_owner,
          security_reviewer: form.security_reviewer,
          signed_on: form.signed_on,
          filed_at: form.filed_at,
        };
    api("/certifications", "POST", body).then(onEntered, (failure: Error) =>
      setError(failure.message),
    );
  };
  return (
    <section
      className="releases-certifications"
      aria-labelledby="certifications-heading"
    >
      <h2 id="certifications-heading">Certification</h2>
      <p className="releases-meta">
        {setting.mode === "off"
          ? "This Studio activates a type's versions without a certification record."
          : setting.mode === "provisional"
            ? "A full or a provisional record lets a type version be activated here."
            : "A record naming both signers is needed before a type version is activated."}
      </p>
      {setting.records.length > 0 && (
        <ul className="releases-records">
          {setting.records.map((record) => (
            <li key={`${record.type_id}@${record.version}:${record.digest}`}>
              <strong>
                {record.type_id} v{record.version}
              </strong>{" "}
              <code title={record.digest}>{record.digest.slice(0, 12)}</code>{" "}
              ·{" "}
              {record.provisional_reason
                ? `Provisionally certified: ${record.provisional_reason}`
                : `Signed ${record.signed_on}; filed at ${record.filed_at}`}{" "}
              · entered by {record.entered_by}
            </li>
          ))}
        </ul>
      )}
      {canEnter && (
        <form
          className="releases-certify"
          onSubmit={(event) => {
            event.preventDefault();
            submit();
          }}
        >
          {field("type_id", "Type ID", "supplier-onboarding")}
          {field("version", "Type version")}
          {setting.mode === "provisional" && (
            <label className="releases-field releases-check">
              <input
                type="checkbox"
                checked={provisional}
                onChange={(event) => setProvisional(event.target.checked)}
              />
              <span>Provisional record (test only; names no signers)</span>
            </label>
          )}
          {provisional ? (
            field("provisional_reason", "Reason")
          ) : (
            <>
              {field("process_owner", "Process owner's directory object ID")}
              {field(
                "security_reviewer",
                "Security reviewer's directory object ID",
              )}
              {field("signed_on", "Signed on", "YYYY-MM-DD")}
              {field("filed_at", "Where the signed review is filed")}
            </>
          )}
          <Button type="submit">Enter record</Button>
          {error && (
            <p className="releases-error" role="alert">
              {error}
            </p>
          )}
        </form>
      )}
    </section>
  );
}
