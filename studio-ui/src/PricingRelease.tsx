import { useEffect, useRef, useState, type ReactNode } from "react";
import { LoadMore } from "./common/LoadMore";
import { ShieldCheck } from "lucide-react";
import { Button } from "@/components/ui/button";
import {
  CaseResults,
  SummaryView,
  type Api,
  type CaseRun,
  type Confirmation,
  type PricingCase,
  type PricingSummary,
} from "./PricingCases";
import {
  activationNote,
  activationOffered,
  releaseStanding,
  suspensionControl,
  versionStatusWords,
  type ListedVersion,
} from "./version-status";
import { cannotOpen } from "./type-refusals";
import { TypeCaseResults } from "./TypeCases";
import type { ObservedField } from "./workflow-types";
import type { TypeCaseRun } from "./type-cases";
import { pricingWorkflowId } from "./common/pricing-workflow";
import type { History } from "./compare-active";
import { isWireTimestamp } from "../../packages/workflow-studio-client/src/wire";
import {
  changeAndRead,
  checkedReplays,
  matchesGovernance,
  matchesSubmission,
  useFrozenEvidence,
  type ReleaseTarget,
  type EvidenceRead,
} from "./frozen-submission";
import {
  activationCasesLine,
  lifecycleActions,
  type ActivationCases,
  type VersionEntry,
} from "./release-lifecycle";
import { ActivationReplays, VersionChanges } from "./VersionChanges";
import "./pricing-cases.css";

export interface ReleaseGovernance {
  release_id: string;
  workflow_id: string;
  version: number;
  submission_policy: "required" | "untyped-development" | "untyped-production";
  activatable: boolean;
  current: (ReleaseTarget & { status: "active" }) | null;
  activation_cases: Receipt | null;
  release_digest: string;
  authors: string[];
  publisher: string;
  published_at: string;
  /** "published", "active" or "quarantined". Any other value offers no control. */
  status: string;
  changed_by?: string | null;
  changed_at?: string | null;
}
export interface ReleaseEvidence<Run = CaseRun, Case = PricingCase> {
  release_id: string;
  workflow_id: string;
  version: number;
  release_digest: string;
  revision: number;
  cases: Case[];
  run: Run;
  confirmation: Confirmation;
  summary: PricingSummary;
  access: string[];
  recorded_at: string;
  /** Current export guidance is separate from the confirmed submission. */
  export_blocker?: string;
}

/** Older presentation data only carried a digest. Never ignore version fields
 * when present. Live controls separately require the complete projection. */
function sameDisplayedVersion(
  governance: ReleaseGovernance,
  evidence: ReleaseEvidence<unknown, unknown>,
) {
  return (
    governance.release_digest === evidence.release_digest &&
    ((governance.release_id === undefined &&
      governance.workflow_id === undefined &&
      governance.version === undefined) ||
      (governance.release_id === evidence.release_id &&
        governance.workflow_id === evidence.workflow_id &&
        governance.version === evidence.version))
  );
}

/** Activate shows only with the permission, on a submitted release, for matching evidence. */
export function activateVisible(
  canActivate: boolean,
  governance: ReleaseGovernance | null,
  evidence: ReleaseEvidence<unknown, unknown> | null,
): boolean {
  // The lifecycle's own table says from which state Activate may be offered, and to whom.
  return (
    lifecycleActions(
      governance?.status,
      canActivate ? ["activate"] : [],
    ).includes("activate") &&
    !!evidence &&
    !!governance &&
    sameDisplayedVersion(governance, evidence)
  );
}

/** Only evidence returned by useFrozenEvidence can reach either Activate control. */
export function canActivateSubmission(
  allowed: boolean,
  target: ReleaseTarget,
  governance: ReleaseGovernance | null,
  evidence: EvidenceRead,
) {
  return (
    matchesSubmission(target, evidence) &&
    matchesGovernance(target, governance) &&
    governance.submission_policy === "required" &&
    governance.activatable &&
    activateVisible(allowed, governance, evidence)
  );
}

/** Only Releases handles untyped workflows. A 404 alone never identifies one. */
export function canActivateVersion(
  allowed: boolean,
  target: ReleaseTarget,
  governance: ReleaseGovernance | null,
  evidence: EvidenceRead,
) {
  return (
    canActivateSubmission(allowed, target, governance, evidence) ||
    (allowed &&
      matchesGovernance(target, governance) &&
      governance.status === "published" &&
      governance.activatable &&
      governance.submission_policy === "untyped-development" &&
      target.workflow_id !== pricingWorkflowId &&
      evidence === "absent")
  );
}

export function GovernanceView({
  governance,
  version,
}: {
  governance: ReleaseGovernance;
  version: number;
}) {
  const standing = releaseStanding(governance);
  return (
    <>
      <dl
        className="pricing-governance"
        aria-label="Who submitted and who activated"
      >
        <dt>Version</dt>
        <dd>{version}</dd>
        <dt>Status</dt>
        <dd>{standing.status}</dd>
        <dt>Authored by</dt>
        <dd>{governance.authors.join(", ")}</dd>
        <dt>Submitted by</dt>
        <dd>
          {governance.publisher} at {governance.published_at}
        </dd>
        <dt>{standing.changeLabel}</dt>
        <dd>{standing.change}</dd>
      </dl>
      {standing.note && <p className="pricing-notice">{standing.note}</p>}
    </>
  );
}

/**
 * What a certified type other than the pricing review changes on this panel: where its
 * evidence is read, how its case results are shown, and who is on screen, so a person who
 * cannot activate is told why. Without it the panel is the pricing review's.
 */
export interface TypedRelease {
  evidencePath: (releaseId: string) => string;
  observed: readonly ObservedField[];
  subject: string;
}

export function ReleaseEvidenceView<Run = CaseRun>({
  evidence,
  governance,
  results,
}: {
  evidence: ReleaseEvidence<Run, unknown>;
  governance: ReleaseGovernance;
  /** How the case results are shown; by default, the pricing review's table. */
  results?: (run: Run) => ReactNode;
}) {
  const matches = sameDisplayedVersion(governance, evidence);
  return (
    <div className="pricing-release-evidence">
      <GovernanceView governance={governance} version={evidence.version} />
      {!matches && (
        <p className="pricing-error" role="alert">
          This evidence does not belong to this exact release. Do not activate
          it.
        </p>
      )}
      <p className="pricing-meta">
        Evidence recorded at {evidence.recorded_at} for draft revision{" "}
        {evidence.revision}. Summary confirmed by{" "}
        {evidence.confirmation.confirmed_by} at{" "}
        {evidence.confirmation.confirmed_at}.
      </p>
      {(results ||
        !evidence.access.every((line) =>
          evidence.summary.access.includes(line),
        )) && (
        <section>
          <h4>Access it needs</h4>
          <ul>
            {evidence.access.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </section>
      )}
      <section>
        <h4>Case results</h4>
        {results ? (
          results(evidence.run)
        ) : (
          <CaseResults run={evidence.run as CaseRun} />
        )}
      </section>
      {matches && evidence.export_blocker && (
        <p className="pricing-notice" role="note">
          {evidence.export_blocker}
        </p>
      )}
      <SummaryView summary={evidence.summary} />
    </div>
  );
}

/** The two activation surfaces use the same frozen fields. A currently offered
 * type can supply labels, but never remove fields from a historical result. */
function submittedResults(run: TypeCaseRun, labels: readonly ObservedField[]) {
  const names = new Set(
    run.results.flatMap((row) => [
      ...Object.keys(row.observed),
      ...Object.keys(row.expected),
    ]),
  );
  const observed = labels.filter((field) => names.delete(field.name));
  for (const name of names)
    observed.push({ name, label: name, choices: [], path: [] });
  return <TypeCaseResults run={run} observed={observed} />;
}

export function FrozenSubmissionPanel({
  evidence,
  governance,
  target,
  labels = [],
}: {
  evidence: EvidenceRead;
  governance: ReleaseGovernance | null;
  target: ReleaseTarget;
  labels?: readonly ObservedField[];
}) {
  if (!governance) return null;
  if (!matchesGovernance(target, governance))
    return (
      <p className="pricing-error" role="alert">
        The governance record does not match this version. Reload to try again.
      </p>
    );
  const mismatch =
    evidence === "mismatch" ||
    (evidence === "absent" &&
      (governance.submission_policy === "required" ||
        target.workflow_id === pricingWorkflowId)) ||
    (!!evidence &&
      typeof evidence === "object" &&
      !matchesSubmission(target, evidence));
  if (!mismatch && evidence && typeof evidence === "object") {
    return (
      <>
        <h3>At submission</h3>
        <p className="pricing-meta break-all">
          Release <code>{target.id}</code> · Digest <code>{target.digest}</code>
        </p>
        <ReleaseEvidenceView
          governance={governance}
          evidence={evidence}
          results={
            target.workflow_id === pricingWorkflowId
              ? undefined
              : (run) => submittedResults(run as TypeCaseRun, labels)
          }
        />
      </>
    );
  }
  return (
    <div className="pricing-release-evidence">
      <GovernanceView governance={governance} version={target.version} />
      {mismatch ? (
        <p className="pricing-error" role="alert">
          The submitted evidence is incomplete or does not match this version.
          Activation is unavailable. Reload to check the version again.
        </p>
      ) : evidence === "absent" ? (
        <p className="pricing-notice" role="note">
          {governance.submission_policy === "untyped-development"
            ? "This development workflow has no certified type or submitted example cases."
            : "This workflow has no certified type. It cannot be activated in production."}
        </p>
      ) : evidence === "refused" ? (
        <p>{cannotOpen("The case evidence for this version")}</p>
      ) : evidence === "failed" ? (
        <p className="pricing-error" role="alert">
          The case evidence for this version could not be loaded. A version
          cannot be activated without it. Reload the page to try again.
        </p>
      ) : (
        <p className="pricing-meta" role="status">
          Loading case evidence…
        </p>
      )}
    </div>
  );
}

type Receipt = ActivationCases & { release_id: string; release_digest: string };
type HistoryEntry = VersionEntry & { activation_history?: Receipt[] };

/** Old servers expose only the last total. Never infer missing activations or
 * substitute the example results for what was replayed. */
export function ActivationHistory({ entry }: { entry: HistoryEntry }) {
  const history = entry.activation_history;
  const records =
    history ??
    (entry.activation_cases ? [entry.activation_cases as Receipt] : []);
  if (!Array.isArray(records) || !records.length)
    return entry.status === "active" ? (
      <p role="status">Activation history is unavailable.</p>
    ) : null;
  return (
    <section aria-label="Activation history" className="space-y-1">
      <h3>{history ? "Activation history" : "Latest recorded activation"}</h3>
      <ol>
        {records.map((row, index) => (
          <li key={index}>
            {row?.release_id === entry.release_id &&
            row.release_digest === entry.digest &&
            Number.isSafeInteger(row.total) &&
            row.total > 0 &&
            Number.isSafeInteger(row.passed) &&
            row.passed >= 0 &&
            row.passed <= row.total &&
            isWireTimestamp(row.ran_at) &&
            typeof row.ran_by === "string" &&
            !!row.ran_by.trim() &&
            typeof row.rerun === "boolean" ? (
              <>
                {history && <strong>Activation {index + 1} · </strong>}
                {activationCasesLine(row)} {row.ran_by} · {row.ran_at}
              </>
            ) : (
              <span role="alert">
                An activation record could not be verified.
              </span>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

/** A receipt is only meaningful alongside the submission it replayed. */
export function VerifiedActivationReplays({
  api,
  target,
  governance,
  evidence,
}: {
  api: Api;
  target: ReleaseTarget;
  governance: ReleaseGovernance;
  evidence: EvidenceRead;
}) {
  const latest = governance.activation_cases;
  if (
    !matchesGovernance(target, governance) ||
    latest?.release_id !== target.id ||
    latest.release_digest !== target.digest ||
    !matchesSubmission(target, evidence)
  )
    return null;
  const read = async <T,>(path: string) => {
    const page = await api<History>(path);
    const before = new URLSearchParams(path.split("?")[1]).get("before");
    return (await checkedReplays(
      page,
      target,
      evidence,
      before ? Number(before) : undefined,
      latest,
    )) as T;
  };
  return (
    <ActivationReplays
      key={JSON.stringify([
        target.id,
        target.digest,
        governance.status,
        governance.changed_at,
      ])}
      api={read}
      releaseId={target.id}
      digest={target.digest}
    />
  );
}

type Change = "activate" | "quarantine" | "restore";

const changed: Record<Change, string> = {
  activate: "",
  quarantine: "Version suspended.",
  restore: "Version restored.",
};
const notChanged: Record<Change, string> = {
  activate: "The release could not be activated.",
  quarantine: "The version's status could not be changed.",
  restore: "The version's status could not be changed.",
};

/**
 * One exact version: its status, who changed it, its evidence and the controls for it. The
 * version's record and its evidence are read separately. The record alone decides the status
 * and whether the version can be suspended or restored; activation also needs the evidence.
 * It is mounted afresh for each version, and every answer is dropped once it has gone, so
 * no other version is put in its place while a change to it is in flight.
 */
function ReleaseVersion({
  api,
  target,
  canActivate,
  canManage,
  onActivated,
  onStatus,
  onChanging,
  onChanged,
  typed,
  subject,
}: {
  api: Api;
  target: ReleaseTarget;
  typed?: TypedRelease;
  /** Who is signed in, where the panel is told; the typed panel's own subject wins. */
  subject?: string;
  canActivate: boolean;
  canManage: boolean;
  onActivated?: (governance: ReleaseGovernance) => void;
  onStatus?: (releaseId: string, status: unknown) => void;
  /** Told when a change is sent, and again when it and the read after it have finished. */
  onChanging: (changing: boolean) => void;
  onChanged?: () => void;
}) {
  const [governance, setGovernance] = useState<ReleaseGovernance | null>(null);
  const { id: releaseId, version } = target;
  const read = useFrozenEvidence(api, target);
  const evidence = typeof read === "object" ? read : null;
  const [error, setError] = useState("");
  // True when the status could not be read after a change, so no further change is offered.
  const [unchecked, setUnchecked] = useState(false);
  const [busy, setBusy] = useState<Change | "">("");
  const [confirming, setConfirming] = useState(false);
  const [outcome, setOutcome] = useState("");
  const [note, setNote] = useState("");
  const shown = useRef(true);
  const suspendControl = useRef<HTMLButtonElement>(null);
  const keepControl = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);
  const base = `/releases/${encodeURIComponent(releaseId)}`;
  // Whoever edited, first submitted or confirmed the version may not activate it, on the
  // pricing review's panel as on a typed one: the server refuses each of them, from the
  // authors and submitter its governance record returns and the confirmer the evidence names.
  const confirmer = evidence?.confirmation?.confirmed_by ?? null;
  const who = typed?.subject ?? subject;
  const person = who ? { subject: who } : undefined;
  const personNote = person
    ? activationNote(canActivate, person.subject, governance, confirmer)
    : null;
  const canActivateThis =
    !!person &&
    activationOffered(
      canActivateSubmission(canActivate, target, governance, read),
      person,
      governance,
      confirmer,
    );
  const show = (next: ReleaseGovernance) => {
    if (!matchesGovernance(target, next)) {
      setGovernance(null);
      setError(
        "The governance record does not match this version. Reload to try again.",
      );
      return;
    }
    setGovernance(next);
    onStatus?.(releaseId, next.status);
  };

  useEffect(() => {
    shown.current = true;
    let current = true;
    // Nothing has been read for this version since it was put on screen.
    setGovernance(null);
    setError("");
    onStatus?.(releaseId, undefined);
    api<ReleaseGovernance>(`${base}/governance`).then(
      (read) => {
        if (current) show(read);
      },
      (failure: Error) => {
        if (current) setError(failure.message);
      },
    );
    return () => {
      current = false;
      shown.current = false;
    };
  }, [api, base]);

  // The confirmation takes focus at the choice that changes nothing, and gives it back to the
  // control that opened it.
  useEffect(() => {
    if (confirming) keepControl.current?.focus();
    else if (returnFocus.current) {
      returnFocus.current = false;
      suspendControl.current?.focus();
    }
  }, [confirming]);
  const closeConfirmation = () => {
    returnFocus.current = true;
    setConfirming(false);
  };

  /** Sends one change. No other version can be chosen until it has finished. */
  const send = async (change: Change) => {
    if (busy || unchecked || (change === "activate" && !canActivateThis))
      return;
    onChanging(true);
    try {
      await sendAndShow(change);
    } finally {
      onChanging(false);
    }
  };
  /** Sends one change and shows where the version stands afterwards. */
  const sendAndShow = async (change: Change) => {
    setBusy(change);
    setError("");
    setOutcome("");
    setNote("");
    const { answer, latest, failure } = await changeAndRead(
      api,
      target,
      change,
    );
    // Which version is active may have changed, whatever was answered.
    onChanged?.();
    if (!shown.current) return;
    const checked = latest ?? answer;
    if (checked) show(checked);
    if (answer) setOutcome(changed[change]);
    else if (change === "activate" && latest?.status === "active")
      setOutcome("Studio confirmed this version is active.");
    else
      setError(failure instanceof Error ? failure.message : notChanged[change]);
    if (!latest && answer)
      setNote(
        "The latest status could not be read again. Reload the page to check it.",
      );
    setUnchecked(!latest && (!answer || change === "activate"));
    setBusy("");
    if (change === "quarantine") closeConfirmation();
    if (change === "activate" && latest?.status === "active")
      onActivated?.(latest);
  };
  const compare = governance?.current;
  const control = suspensionControl(canManage, governance?.status);
  const stopped = !!busy || unchecked;

  return (
    <>
      {error && (
        <p className="pricing-error" role="alert">
          {error}
        </p>
      )}
      {!governance && !error && (
        <p className="pricing-meta">Loading release…</p>
      )}
      {governance && (
        <>
          {evidence && compare && compare.id !== target.id && (
            <VersionChanges
              api={api}
              target={compare}
              candidate={target}
              evidence={evidence}
            />
          )}
          <FrozenSubmissionPanel
            evidence={read}
            governance={governance}
            target={target}
            labels={typed?.observed}
          />
          {(governance.status === "active" || governance.changed_at) && (
            <>
              <ActivationHistory
                entry={{
                  release_id: target.id,
                  version: target.version,
                  digest: target.digest,
                  status: governance.status,
                  activation_cases: governance.activation_cases,
                }}
              />
              <VerifiedActivationReplays
                api={api}
                target={target}
                governance={governance}
                evidence={read}
              />
            </>
          )}
          {unchecked && (
            <p className="pricing-error" role="alert">
              This version's status could not be checked. Reload the page before
              changing it.
            </p>
          )}
          {outcome && (
            <p className="pricing-ready" role="status">
              {outcome}
            </p>
          )}
          {note && (
            <p className="pricing-notice" role="status">
              {note}
            </p>
          )}
          {person && personNote && (
            <p className="pricing-notice" role="note">
              {personNote}
            </p>
          )}
          {canActivateThis && (
            <Button
              type="button"
              disabled={stopped}
              onClick={() => void send("activate")}
            >
              <ShieldCheck aria-hidden />{" "}
              {busy === "activate" ? "Activating…" : "Activate"}
            </Button>
          )}
          {control === "restore" && (
            <div className="pricing-actions">
              <Button
                type="button"
                variant="outline"
                disabled={stopped}
                onClick={() => void send("restore")}
              >
                {busy === "restore" ? "Restoring…" : "Restore version"}
              </Button>
            </div>
          )}
          {control === "suspend" &&
            (confirming ? (
              <div className="pricing-notice pricing-confirm" role="status">
                <p>
                  <strong>Suspend version {version}?</strong>
                </p>
                <p>
                  New requests will be refused and waiting requests cannot be
                  decided until the version is restored and activated again.
                </p>
                <div className="pricing-actions">
                  <Button
                    ref={keepControl}
                    type="button"
                    variant="outline"
                    disabled={!!busy}
                    onClick={closeConfirmation}
                  >
                    Keep version
                  </Button>
                  <Button
                    type="button"
                    variant="destructive"
                    disabled={!!busy}
                    onClick={() => void send("quarantine")}
                  >
                    {busy === "quarantine" ? "Suspending…" : "Suspend now"}
                  </Button>
                </div>
              </div>
            ) : (
              <div className="pricing-actions">
                <Button
                  ref={suspendControl}
                  type="button"
                  variant="outline"
                  disabled={stopped}
                  onClick={() => {
                    setError("");
                    setOutcome("");
                    setNote("");
                    setConfirming(true);
                  }}
                >
                  Suspend version
                </Button>
              </div>
            ))}
        </>
      )}
    </>
  );
}

/**
 * What the release owner sees before activating one exact release, for the version chosen
 * among every version of the workflow. Governance is read fresh when a version is shown and
 * after every action; evidence is the immutable snapshot taken when it was submitted. A person
 * who may manage releases can also suspend the version, after confirming, or restore it.
 */
export function PricingRelease({
  api,
  versions,
  loadMore,
  selected,
  onSelect,
  canActivate,
  canManage = false,
  onActivated,
  onStatus,
  onChanged,
  typed,
  subject,
}: {
  api: Api;
  typed?: TypedRelease;
  /** Who is signed in, so that Activate is not offered to a person the server refuses. */
  subject?: string;
  /** Loaded versions of the workflow, newest first. */
  versions: readonly (ListedVersion & ReleaseTarget)[];
  loadMore?: () => Promise<void>;
  /** The version shown. */
  selected: ListedVersion & ReleaseTarget;
  onSelect: (releaseId: string) => void;
  canActivate: boolean;
  canManage?: boolean;
  onActivated?: (governance: ReleaseGovernance) => void;
  /**
   * Told the shown version's status each time it is read or changed, and told that it has no
   * status yet each time a version is put on screen.
   */
  onStatus?: (releaseId: string, status: unknown) => void;
  /** Told after each suspension, restore or activation has been answered or has failed. */
  onChanged?: () => void;
}) {
  // True while a suspension, restore or activation is in flight. Its answer belongs to the
  // version on screen, so that version stays on screen until the answer has been shown.
  const [changing, setChanging] = useState(false);
  return (
    <section
      className="pricing-release"
      aria-labelledby="pricing-release-title"
    >
      <h3 id="pricing-release-title">Release for activation</h3>
      {versions.length > 1 && (
        <div className="pricing-version-choice">
          <label className="field-label" htmlFor="pricing-release-version">
            Version
          </label>
          <select
            className="input"
            id="pricing-release-version"
            value={selected.id}
            disabled={changing}
            aria-describedby={
              changing ? "pricing-release-version-wait" : undefined
            }
            onChange={(event) => onSelect(event.target.value)}
          >
            {versions.map((item) => {
              const status = versionStatusWords(item.status);
              return (
                <option key={item.id} value={item.id}>
                  Version {item.version}
                  {status ? ` · ${status}` : ""}
                </option>
              );
            })}
          </select>
          {changing && (
            <p
              id="pricing-release-version-wait"
              className="pricing-meta"
              role="status"
            >
              Another version can be chosen once this change has finished.
            </p>
          )}
        </div>
      )}
      <LoadMore load={loadMore} disabled={changing} />
      <ReleaseVersion
        key={JSON.stringify([
          selected.id,
          selected.workflow_id,
          selected.version,
          selected.digest,
          typed?.subject ?? subject,
        ])}
        api={api}
        target={selected}
        canActivate={canActivate}
        canManage={canManage}
        onActivated={onActivated}
        onStatus={onStatus}
        onChanging={setChanging}
        onChanged={onChanged}
        typed={typed}
        subject={subject}
      />
    </section>
  );
}
