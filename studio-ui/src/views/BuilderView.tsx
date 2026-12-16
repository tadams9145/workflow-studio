import { useState } from "react";
import { PricingCases } from "@/PricingCases";
import { PricingRelease } from "@/PricingRelease";
import { PricingCanvas } from "@/PricingCanvas";
import { admissionMode } from "@/type-request";
import { PricingV2Requests } from "@/PricingV2Requests";
import { PricingRequester } from "@/PricingRequester";
import { TypeBuilder } from "@/TypeBuilder";
import { useBuilderTrace } from "@/TypeTrace";
import { TypeCases } from "@/TypeCases";
import { TypeRequester } from "@/TypeRequester";
import { casesSlot, requestSlot } from "@/held-work";
import { Button } from "@/components/ui/button";
import type { Draft } from "@/types";
import type { CaseStep } from "@/case-path";
import { StepBar } from "@/common/StepBar";
import { releaseSteps, type CaseProgress } from "@/release-steps";
import { useRecordedVersion } from "@/recorded-version";
import { authoringWire } from "@/workflow-authoring";
import { decodeDraft } from "@/common/workflow-json";
import { pricingWorkflowId } from "@/common/pricing-workflow";
import type { WorkspaceState } from "@/useStudioWorkspace";
import { StepLibrary } from "./builder/StepLibrary";
import { BuilderCanvas } from "./builder/BuilderCanvas";
import { StepInspector } from "./builder/StepInspector";
import { BuilderRunPanel } from "./builder/BuilderRunPanel";

const pricingEvidencePath = (releaseId: string) =>
  `/releases/${releaseId}/pricing-cases`;

export default function BuilderView({
  api,
  blockWorkflowSwitch,
  busy,
  canActivate,
  canAuthor,
  canManageReleases,
  canSubmit,
  catalog,
  covered,
  dirty,
  draft,
  heldWork,
  identity,
  isPricing,
  navigate,
  openRunHistory,
  pinned,
  pricingVersions,
  reviewIdentity,
  save,
  setDirty,
  setDraft,
  setNotice,
  setRelease,
  setTypeRetries,
  setWorkflows,
  signIn,
  spec,
  submitTyped,
  typeUnavailable,
  typeUnread,
  typedRelease,
  typedShown,
  typedType,
  unavailableWorkflow,
  work,
  workflowId,
  libraryOpen,
  inspectorOpen,
  stepLibrary,
  canvas,
  stepInspector,
  runPanel,
}: WorkspaceState["builder"] & {
  spec: NonNullable<WorkspaceState["spec"]>;
  stepLibrary: WorkspaceState["stepLibrary"];
  canvas: WorkspaceState["canvas"];
  stepInspector: WorkspaceState["stepInspector"];
  runPanel: WorkspaceState["runPanel"];
}) {
  const [highlightedRole, setHighlightedRole] = useState<string | null>(null);
  // The example case whose path the canvas draws. Its steps belong to one saved
  // revision of one workflow, so an edit or another draft stops it being shown.
  const [casePath, setCasePath] = useState<{
    name: string;
    steps: CaseStep[];
    workflow: string;
    revision: number;
    trigger: HTMLElement | null;
  } | null>(null);
  const { trace, onTrace } = useBuilderTrace(reviewIdentity);
  const shownCase =
    casePath &&
    !dirty &&
    casePath.workflow === spec.id &&
    casePath.revision === draft?.revision
      ? casePath
      : null;
  // Where the example cases stand, as their panel last said. The panel is only on
  // screen for a saved draft, and says nothing once it is gone.
  const [caseProgress, setCaseProgress] = useState<
    CaseProgress | "unread" | null
  >(null);
  const mode = typedType && admissionMode(typedType);
  const built = !!draft && draft.revision > 0 && !dirty;
  const showDefinition =
    typedShown.builder ||
    (draft?.authoring_surface !== undefined && identity.permissions.includes("author"));
  // Whether this exact saved draft already has a version is read from the newest
  // version's evidence, never from which version the release panel happens to show.
  const recorded = useRecordedVersion(
    api,
    pricingVersions.versions.find((version) => version.workflow_id === spec.id),
    pricingVersions.listed,
    pricingEvidencePath,
    isPricing && canAuthor && built,
    reviewIdentity,
  );
  const goTo = (id: string) => () => {
    const target = document.getElementById(id);
    target?.scrollIntoView({ block: "start" });
    target?.focus({ preventScroll: true });
  };
  const savePricing = async (next: Draft["spec"]) => {
    const saved = await api<Draft>(
      `/workflows/${next.id}`,
      "PUT",
      authoringWire({ spec: next, revision: draft?.revision ?? 0 }),
      decodeDraft,
    );
    setDraft(saved);
    setWorkflows((previous) => [
      saved,
      ...previous.filter((f) => f.spec.id !== next.id),
    ]);
    setDirty(false);
  };
  return workflowId && workflowId !== spec.id ? (
    <section className="run-empty" aria-label="Opening workflow">
      <div>
        {blockWorkflowSwitch ? (
          <>
            <h2>Your draft has unsaved changes</h2>
            <p>
              Return to your current draft, apply or discard input edits, and
              save it before opening this workflow.
            </p>
          </>
        ) : unavailableWorkflow === workflowId ? (
          <>
            <h2>Workflow unavailable</h2>
            <p role="alert">
              This workflow could not be opened with the current workspace and
              identity.
            </p>
          </>
        ) : (
          <p role="status">Opening workflow…</p>
        )}
        {(blockWorkflowSwitch || unavailableWorkflow === workflowId) && (
          <Button
            variant="outline"
            onClick={() => navigate({ view: "build", workflowId: spec.id })}
          >
            Return to current draft
          </Button>
        )}
      </div>
    </section>
  ) : typeUnavailable ? (
    <section className="run-empty" aria-labelledby="type-unavailable-title">
      <div>
        <h2 id="type-unavailable-title">Workflow type unavailable</h2>
        <p role="alert">
          {pinned === "failed"
            ? "The workflow types could not be read, so this workflow cannot be opened yet."
            : "This workflow's type is not offered here, so it cannot be edited."}
        </p>
        <Button
          variant="outline"
          onClick={() => setTypeRetries((count) => count + 1)}
        >
          Try again
        </Button>
      </div>
    </section>
  ) : typeUnread ? (
    <p role="status" className="run-empty">
      Opening the workflow type…
    </p>
  ) : typedType &&
    (showDefinition || typedShown.request || typedShown.release) ? (
    // Author and requester panels can be siblings for the same draft, so each
    // needs its own key when the draft changes.
    <>
      {showDefinition && (
        <TypeBuilder
          trace={trace}
          revision={draft?.revision}
          onClearTrace={() => onTrace(null)}
          key={`builder:${reviewIdentity}:${spec.id}`}
          api={api}
          catalog={catalog}
          type={typedType}
          spec={spec}
          editable={canAuthor}
          dirty={dirty}
          busy={!!busy}
          onChange={(next) => {
            setDraft((previous) => previous && { ...previous, spec: next });
            setDirty(true);
            setRelease(null);
          }}
          onSave={() =>
            void work("Saving", async () => {
              await save();
              setNotice("Draft saved in Studio.");
            })
          }
        />
      )}
      {showDefinition && draft && draft.revision > 0 && !dirty && (
        <TypeCases
          onTrace={onTrace}
          key={`cases:${reviewIdentity}:${spec.id}:${draft.revision}`}
          api={api}
          workflowId={spec.id}
          revision={draft.revision}
          type={typedType}
          canAuthor={canAuthor}
          canPublish={canAuthor && identity.permissions.includes("publish")}
          onSubmit={submitTyped}
          signIn={signIn}
          held={heldWork.slot(reviewIdentity, casesSlot(spec.id))}
        />
      )}
      {typedShown.request && mode === "pricing" && (
        <PricingV2Requests
          key={`requester:${reviewIdentity}:${spec.id}`}
          api={api}
          workflowId={spec.id}
          type={typedType}
          canSubmit={canSubmit}
          busy={busy}
          work={work}
          refreshes={pricingVersions.changes}
        />
      )}
      {typedShown.request && !mode && (
        <p role="alert">This type has no supported request form. Check its version with a release owner.</p>
      )}
      {typedShown.request && mode === "generic" && (
        <TypeRequester
          key={`requester:${reviewIdentity}:${spec.id}`}
          api={api}
          signIn={signIn}
          workflowId={spec.id}
          type={typedType}
          canSubmit={canSubmit}
          releaseChanges={pricingVersions.changes}
          openRun={openRunHistory}
          held={heldWork.slot(reviewIdentity, requestSlot(spec.id))}
          covered={covered}
        />
      )}
      {typedShown.release &&
        (pricingVersions.panel ? (
          <PricingRelease
            api={api}
            {...pricingVersions.panel}
            canActivate={canActivate}
            canManage={canManageReleases}
            typed={typedRelease}
          />
        ) : (
          !typedShown.builder && (
            <p className="section-description">
              {pricingVersions.listed
                ? `No ${typedType.definition.noun} has been submitted for activation.`
                : "Submitted versions have not been read yet."}
            </p>
          )
        ))}
    </>
  ) : isPricing &&
    (showDefinition || canSubmit || canActivate || canManageReleases) ? (
    <>
      {canAuthor && (
        <StepBar
          label="Steps to a submitted version"
          steps={releaseSteps({
            saved: !!draft && draft.revision > 0,
            unsaved: dirty,
            progress: caseProgress,
            canPublish: identity.permissions.includes("publish"),
          })}
          onGo={{
            build: goTo("pricing-build-title"),
            test: built ? goTo("pricing-cases-title") : undefined,
            submit:
              built && caseProgress && caseProgress !== "unread"
                ? goTo("pricing-summary")
                : undefined,
          }}
        />
      )}
      {showDefinition && (
        <PricingCanvas
          key={`pricing:${reviewIdentity}:${spec.id}:${canAuthor ? "edit" : draft?.revision}`}
          api={api}
          catalog={catalog}
          initial={spec}
          editable={canAuthor}
          highlightedRole={dirty ? null : highlightedRole}
          path={shownCase}
          onClearPath={() => {
            const trigger = casePath?.trigger;
            setCasePath(null);
            if (trigger?.isConnected) trigger.focus();
          }}
          onChange={(next) => {
            setDraft((previous) => previous && { ...previous, spec: next });
            setDirty(true);
            setRelease(null);
          }}
          onSave={canAuthor ? savePricing : undefined}
        />
      )}
      {showDefinition && draft && draft.revision > 0 && !dirty && (
        <PricingCases
          key={`pricing-cases:${reviewIdentity}:${spec.id}:${draft.revision}:${canAuthor}`}
          api={api}
          signIn={signIn}
          held={
            canAuthor
              ? heldWork.slot(reviewIdentity, casesSlot(spec.id))
              : undefined
          }
          workflowId={spec.id}
          revision={draft.revision}
          canAuthor={canAuthor}
          canPublish={canAuthor && identity.permissions.includes("publish")}
          onSubmit={submitTyped}
          onProgress={setCaseProgress}
          onHighlight={setHighlightedRole}
          recorded={recorded}
          shownPath={shownCase?.name ?? null}
          onShowPath={(result) =>
            setCasePath(
              result && draft
                ? {
                    name: result.name,
                    steps: result.steps ?? [],
                    workflow: spec.id,
                    revision: draft.revision,
                    trigger:
                      document.activeElement instanceof HTMLElement
                        ? document.activeElement
                        : null,
                  }
                : null,
            )
          }
        />
      )}
      {/* Request and release rights remain independent of draft ownership. */}
      {!canAuthor && canSubmit && (
        <PricingRequester
          key={identity.subject}
          api={api}
          canSubmit={canSubmit}
          releaseChanges={pricingVersions.changes}
          openRun={openRunHistory}
          held={heldWork.slot(reviewIdentity, requestSlot(pricingWorkflowId))}
          covered={covered}
        />
      )}
      {(canAuthor || canActivate || canManageReleases) &&
        (pricingVersions.panel ? (
          <PricingRelease
            api={api}
            {...pricingVersions.panel}
            canActivate={canActivate}
            canManage={canManageReleases}
            subject={identity.subject}
          />
        ) : (
          <p className="section-description">
            {pricingVersions.listed
              ? "No pricing review has been submitted for activation."
              : "Submitted versions have not been read yet."}
          </p>
        ))}
    </>
  ) : (
    <>
      <div
        className="builder-layout"
        data-library-open={libraryOpen}
        data-inspector-open={inspectorOpen}
      >
        <StepLibrary {...stepLibrary} spec={spec} />
        <BuilderCanvas {...canvas} spec={spec} />
        <StepInspector {...stepInspector} spec={spec} />
      </div>
      <BuilderRunPanel {...runPanel} spec={spec} />
    </>
  );
}
