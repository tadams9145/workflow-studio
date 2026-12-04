import { useEffect, useRef, useState, type ReactNode } from "react";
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
import { cannotOpen, readRefused } from "./type-refusals";
import "./pricing-cases.css";

export interface ReleaseGovernance {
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
}

/** Activate shows only with the permission, on a submitted release, for matching evidence. */
export function activateVisible(
  canActivate: boolean,
  governance: ReleaseGovernance | null,
  evidence: ReleaseEvidence<unknown, unknown> | null,
): boolean {
  return (
    canActivate &&
    governance?.status === "published" &&
    !!evidence &&
    evidence.release_digest === governance.release_digest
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
  results: (run: unknown) => ReactNode;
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
  const matches = evidence.release_digest === governance.release_digest;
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
      <section>
        <h4>Access it needs</h4>
        <ul>
          {evidence.access.map((line) => (
            <li key={line}>{line}</li>
          ))}
        </ul>
      </section>
      <section>
        <h4>Case results</h4>
        {results ? (
          results(evidence.run)
        ) : (
          <CaseResults run={evidence.run as CaseRun} />
        )}
      </section>
      <SummaryView summary={evidence.summary} />
    </div>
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
  releaseId,
  version,
  canActivate,
  canManage,
  onActivated,
  onStatus,
  onChanging,
  onChanged,
  typed,
}: {
  api: Api;
  releaseId: string;
  version: number;
  typed?: TypedRelease;
  canActivate: boolean;
  canManage: boolean;
  onActivated?: (governance: ReleaseGovernance) => void;
  onStatus?: (releaseId: string, status: unknown) => void;
  /** Told when a change is sent, and again when it and the read after it have finished. */
  onChanging: (changing: boolean) => void;
  onChanged?: () => void;
}) {
  const [governance, setGovernance] = useState<ReleaseGovernance | null>(null);
  const [evidence, setEvidence] = useState<ReleaseEvidence<unknown, unknown> | null>(null);
  const [evidenceFailed, setEvidenceFailed] = useState(false);
  // True when a typed version's evidence was refused for the person signed in.
  const [evidenceRefused, setEvidenceRefused] = useState(false);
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
  const show = (next: ReleaseGovernance) => {
    setGovernance(next);
    onStatus?.(releaseId, next.status);
  };

  useEffect(() => {
    shown.current = true;
    // Nothing has been read for this version since it was put on screen.
    onStatus?.(releaseId, undefined);
    api<ReleaseGovernance>(`${base}/governance`).then(
      (read) => {
        if (shown.current) show(read);
      },
      (failure: Error) => {
        if (shown.current) setError(failure.message);
      },
    );
    api<ReleaseEvidence<unknown, unknown>>(
      typed ? typed.evidencePath(releaseId) : `${base}/pricing-cases`,
    ).then(
      (read) => {
        if (shown.current) setEvidence(read);
      },
      (failure: unknown) => {
        if (!shown.current) return;
        setEvidenceFailed(true);
        if (typed && readRefused(failure)) setEvidenceRefused(true);
      },
    );
    return () => {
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
    let answer: ReleaseGovernance | null = null;
    let refusal = "";
    try {
      answer = await api<ReleaseGovernance>(`${base}/${change}`, "POST");
    } catch (failure) {
      refusal = failure instanceof Error ? failure.message : notChanged[change];
    }
    // Which version is active may have changed, whatever was answered.
    onChanged?.();
    if (!shown.current) return;
    // The answer to a change is the version's new record. It is shown without waiting.
    const answered = typeof answer?.status === "string" ? answer : null;
    if (answered) show(answered);
    if (answer) setOutcome(changed[change]);
    else setError(refusal);
    // Someone else may have changed the version, so its record is read again either way.
    const latest = await api<ReleaseGovernance>(`${base}/governance`).catch(
      () => null,
    );
    if (!shown.current) return;
    if (latest) show(latest);
    else if (answered)
      setNote(
        "The latest status could not be read again. Reload the page to check it.",
      );
    setUnchecked(!latest && !answered);
    setBusy("");
    if (change === "quarantine") closeConfirmation();
    if (answer && change === "activate") onActivated?.(answer);
  };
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
          {evidence ? (
            <ReleaseEvidenceView
              evidence={evidence}
              governance={governance}
              results={typed?.results}
            />
          ) : (
            <div className="pricing-release-evidence">
              <GovernanceView governance={governance} version={version} />
              {evidenceRefused ? (
                <p>{cannotOpen("The case evidence for this version")}</p>
              ) : evidenceFailed ? (
                <p className="pricing-error" role="alert">
                  The case evidence for this version could not be loaded. A
                  version cannot be activated without it. Reload the page to try
                  again.
                </p>
              ) : (
                <p className="pricing-meta">Loading case evidence…</p>
              )}
            </div>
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
          {typed && activationNote(canActivate, typed.subject, governance) && (
            <p className="pricing-notice" role="note">
              {activationNote(canActivate, typed.subject, governance)}
            </p>
          )}
          {activationOffered(
            activateVisible(canActivate, governance, evidence),
            typed,
            governance,
          ) && (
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
  selected,
  onSelect,
  canActivate,
  canManage = false,
  onActivated,
  onStatus,
  onChanged,
  typed,
}: {
  api: Api;
  typed?: TypedRelease;
  /** Every version of the workflow, newest first. */
  versions: readonly ListedVersion[];
  /** The version shown. */
  selected: ListedVersion;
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
      <ReleaseVersion
        key={selected.id}
        api={api}
        releaseId={selected.id}
        version={selected.version}
        canActivate={canActivate}
        canManage={canManage}
        onActivated={onActivated}
        onStatus={onStatus}
        onChanging={setChanging}
        onChanged={onChanged}
        typed={typed}
      />
    </section>
  );
}
