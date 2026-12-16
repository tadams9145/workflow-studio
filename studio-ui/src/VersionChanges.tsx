import { useId, useState } from "react";
import { Minus, Plus } from "lucide-react";
import { Button } from "@/components/ui/button";
import { changesHeadline, versionChanges } from "./version-changes";
import {
  matchesSubmission,
  useFrozenEvidence,
  type ReleaseTarget,
  type EvidenceRead,
  type Submission,
} from "./frozen-submission";

type Read = <T>(path: string) => Promise<T>;

export function canCompareSubmissions(
  target: ReleaseTarget,
  candidate: ReleaseTarget,
  active: EvidenceRead,
  evidence: EvidenceRead,
): active is Submission {
  return (
    target.workflow_id === candidate.workflow_id &&
    target.id !== candidate.id &&
    target.version !== candidate.version &&
    matchesSubmission(target, active) &&
    matchesSubmission(candidate, evidence)
  );
}

/**
 * What the version on screen changes from the active one, for the person deciding whether
 * to activate it. Both sides are summaries the server wrote; this only sets them side by
 * side. The detail opens on request, so the panel reads the same until someone asks.
 */
export function VersionChanges({
  api,
  target,
  candidate,
  evidence,
}: {
  api: Read;
  target: ReleaseTarget;
  candidate: ReleaseTarget;
  evidence: Submission;
}) {
  const active = useFrozenEvidence(api, target);
  const { version } = target;
  const title = useId();
  return (
    <section className="version-changes" aria-labelledby={title}>
      <h4 id={title}>Compared with version {version}, the active version</h4>
      {active === null ? (
        <p className="pricing-meta">Comparing with version {version}…</p>
      ) : !canCompareSubmissions(target, candidate, active, evidence) ? (
        <p className="pricing-meta">
          Version {version} could not be read, so this version cannot be
          compared with it. Reload the page to try again.
        </p>
      ) : (
        <ComparedSummaries
          key={JSON.stringify([
            target.id,
            target.digest,
            candidate.id,
            candidate.digest,
          ])}
          active={active}
          evidence={evidence}
        />
      )}
    </section>
  );
}

export function ComparedSummaries({
  active,
  evidence,
}: {
  active: Submission;
  evidence: Submission;
}) {
  const [open, setOpen] = useState(false);
  const detail = useId();
  const version = active.version;
  const changes = versionChanges(evidence.summary, active.summary);
  const warnings = [active, evidence].filter((item) => item.export_blocker);
  return (
    <>
      {warnings.length > 0 ? (
        warnings.map((item) => (
          <p key={item.release_id} className="pricing-notice" role="note">
            <strong>Version {item.version}</strong> · {item.export_blocker}
          </p>
        ))
      ) : (
        <p className="version-changes-headline">{changesHeadline(changes)}</p>
      )}
      <p className="pricing-meta">
        These are the frozen submission summaries. Use Compare with active on a
        saved draft to rehearse the same synthetic examples.
      </p>
      {evidence.cases.length !== active.cases.length && (
        <p className="pricing-meta">
          This version was submitted with {evidence.cases.length} example{" "}
          {evidence.cases.length === 1 ? "case" : "cases"}; version {version}{" "}
          has {active.cases.length}.
        </p>
      )}
      {changes.sections.length > 0 && (
        <Button
          type="button"
          variant="outline"
          size="sm"
          aria-expanded={open}
          aria-controls={open ? detail : undefined}
          onClick={() => setOpen((shown) => !shown)}
        >
          {open ? "Hide what changed" : "Show what changed"}
        </Button>
      )}
      {open && (
        <div id={detail} className="version-changes-detail">
          {changes.sections.map((section) => (
            <section key={section.title}>
              <h5>{section.title}</h5>
              <ul role="list">
                {section.added.map((line) => (
                  <li key={`added ${line}`} data-change="added">
                    <Plus size={14} aria-hidden="true" />
                    <span>
                      <strong>Added:</strong> {line}
                    </span>
                  </li>
                ))}
                {section.removed.map((line) => (
                  <li key={`removed ${line}`} data-change="removed">
                    <Minus size={14} aria-hidden="true" />
                    <span>
                      <strong>Removed:</strong> {line}
                    </span>
                  </li>
                ))}
              </ul>
            </section>
          ))}
        </div>
      )}
    </>
  );
}

// Draft rehearsals and activation receipts have separate controls. Expanding the
// frozen summary comparison above must never execute or qualify a case.
export { CompareWithActive, ComparisonReport } from "./CompareWithActive";
export { ActivationReplays, ReplayDetails } from "./ActivationReplays";
export { readComparison, readReplays } from "./compare-active";
