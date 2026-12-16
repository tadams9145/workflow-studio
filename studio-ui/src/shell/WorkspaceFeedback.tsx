import { Button } from "@/components/ui/button";
import { CircleCheck, CircleHelp, X } from "lucide-react";
import { RUN_BLOCKED } from "@/common/run-notices";
import type { WorkspaceState } from "@/useStudioWorkspace";

export function WorkspaceEditRecovery({
  label,
  checkingType,
  disabled,
  restore,
  discard,
}: NonNullable<WorkspaceState["feedback"]["editRecovery"]>) {
  return (
    <section className="contract-card" aria-label="Unsaved edits">
      {label ? (
        <p>Restore the unsaved edits to {label} from this tab?</p>
      ) : checkingType ? (
        <p>Checking whether your unsaved edits can be restored.</p>
      ) : (
        <p>Edits saved in this tab cannot be applied to the current workflow.</p>
      )}
      <div className="review-actions">
        {label && (
          <Button type="button" disabled={disabled} onClick={restore}>
            Restore edits
          </Button>
        )}
        <Button type="button" variant="outline" onClick={discard}>
          Discard saved edits
        </Button>
      </div>
    </section>
  );
}

export function WorkspaceFeedback({
  busy,
  canAuthor,
  certifiedOnly,
  surface,
  error,
  editRecovery,
  identityLabel,
  notice,
  setError,
  setNotice,
  view,
}: WorkspaceState["feedback"]) {
  return (
    <>
      <div
        className={`feedback ${error ? "error" : notice && notice !== RUN_BLOCKED ? "success" : "quiet"}${error || notice ? "" : " sr-only"}`}
        role={error ? "alert" : "status"}
        aria-live="polite"
      >
        {error || notice === RUN_BLOCKED ? (
          <CircleHelp size={15} aria-hidden="true" />
        ) : notice ? (
          <CircleCheck size={15} aria-hidden="true" />
        ) : null}
        <span>{error || notice || busy}</span>
        {(error || notice) && (
          <button
            type="button"
            aria-label="Dismiss message"
            onClick={() => {
              setError("");
              setNotice("");
            }}
          >
            <X size={14} aria-hidden="true" />
          </button>
        )}
      </div>
      {editRecovery && <WorkspaceEditRecovery {...editRecovery} />}
      {certifiedOnly && (view === "build" || view === "contract") && (
        <p
          id="authoring-permission-note"
          className="section-description workspace-readonly"
        >
          Your role can build certified workflow types only. This workflow is
          read-only.
        </p>
      )}
      {!canAuthor && !certifiedOnly && (
        <p
          id="authoring-permission-note"
          className="section-description workspace-readonly"
        >
          {surface === "python"
            ? "This workflow was created in Python. Use the Python SDK to edit it."
            : surface === "unresolved"
              ? "This workflow is read-only until a recorded author confirms its original editor."
              : `Signed in as ${identityLabel}. Your current permissions allow read-only access.`}
        </p>
      )}
    </>
  );
}
