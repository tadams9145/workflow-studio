import type { ReactNode } from "react";
import {
  emptyPricingWorkflow,
  type PricingBlueprint,
} from "@/pricing-authoring";
import { createTypedDraft, keyOfType } from "@/workflow-types";
import { refusal } from "@/type-refusals";
import type { Draft } from "@/types";
import { NewWorkflowDialog } from "@/NewWorkflowDialog";
import { WorkflowInputs } from "@/WorkflowInputs";
import { inputSchemaVersion } from "@/workflow-authoring";
import { CustomLogicDialog } from "@/CustomLogic";
import { QualifyLogicImport } from "@/QualifyLogicImport";
import { decodeDraft } from "@/common/workflow-json";
import { pricingWorkflowId } from "@/common/pricing-workflow";
import type { WorkspaceState } from "@/useStudioWorkspace";

export function WorkspaceDialogs({
  api,
  applyLogic,
  busy,
  canApproveTool,
  canAuthor,
  cannotAdd,
  draft,
  edit,
  error,
  identity,
  logicLaunch,
  navigate,
  newWorkflowCreated,
  newWorkflowOpen,
  openWorkflow,
  qualifyImportOpen,
  qualifyImportTrigger,
  restoreNewWorkflowFocus,
  rights,
  setDirty,
  setInputEditsPending,
  inputEdits,
  inputEditorVersion,
  setInputEdits,
  setLogicLaunch,
  setNewWorkflowOpen,
  setNotice,
  setQualifyImportOpen,
  setTypedRefusal,
  setWorkflowInputsOpen,
  spec,
  typeCatalog,
  typedRefusal,
  work,
  workflowInputsOpen,
  workflowInputsTrigger,
  workflows,
  identityDialog,
}: WorkspaceState["workflowDialogs"] & { identityDialog: ReactNode }) {
  return (
    <>
      <NewWorkflowDialog
        open={newWorkflowOpen}
        busy={busy === "Creating draft"}
        error={error}
        onOpenChange={setNewWorkflowOpen}
        restoreFocus={restoreNewWorkflowFocus}
        allowBlank={rights.offersBlank}
        // The pricing review keeps its own canvas, so it is offered as before and not here.
        types={(typeCatalog?.types ?? []).filter(
          (type) => type.definition.workflow_id !== pricingWorkflowId,
        )}
        refusal={typedRefusal}
        onCreateTyped={
          rights.offersCertified
            ? (type, body) =>
                void work("Creating draft", async () => {
                  setTypedRefusal(null);
                  try {
                    // By key: a later version, such as pricing review version 2, is named
                    // with its version, so the Studio creates exactly the one chosen.
                    const saved = await createTypedDraft(
                      api,
                      keyOfType(type, typeCatalog?.offered ?? []) ??
                        type.definition.id,
                      body,
                    );
                    openWorkflow(saved);
                    setDirty(false);
                    newWorkflowCreated.current = "typed";
                    setNewWorkflowOpen(false);
                    navigate({ view: "build", workflowId: saved.spec.id });
                    setNotice(
                      `${type.definition.label} draft created. Run its example cases before submitting it.`,
                    );
                  } catch (failure) {
                    // Shown in the dialog, beside the field it concerns.
                    setTypedRefusal(refusal(failure));
                  }
                })
            : undefined
        }
        onCreatePricing={
          rights.offersCertified
            ? () =>
                void work("Creating draft", async () => {
                  const existing = workflows.find(
                    (flow) => flow.spec.id === pricingWorkflowId,
                  );
                  const blueprint = existing
                    ? null
                    : await api<PricingBlueprint>("/pricing-review/blueprint");
                  const next = existing ?? {
                    spec: emptyPricingWorkflow(blueprint!),
                    revision: 0,
                    saved_at: "",
                  };
                  openWorkflow(next);
                  setDirty(false);
                  setNewWorkflowOpen(false);
                  navigate({ view: "build", workflowId: pricingWorkflowId });
                })
            : undefined
        }
        onCreate={(next) =>
          void work("Creating draft", async () => {
            const saved = await api<Draft>(
              `/workflows/${next.id}`,
              "PUT",
              { spec: next, revision: 0 },
              decodeDraft,
            );
            openWorkflow(saved);
            newWorkflowCreated.current = "blank";
            navigate({ view: "build", workflowId: saved.spec.id });
            setNewWorkflowOpen(false);
            setNotice(
              "Draft created. Define workflow inputs or add steps in Builder.",
            );
          })
        }
      />
      {spec && (
        <WorkflowInputs
          key={JSON.stringify([spec.id, inputEditorVersion])}
          spec={spec}
          open={workflowInputsOpen}
          disabled={!!busy || !canAuthor}
          onOpenChange={setWorkflowInputsOpen}
          onPendingChange={setInputEditsPending}
          initialEdits={inputEdits}
          onEditsChange={setInputEdits}
          restoreFocus={() => workflowInputsTrigger.current?.focus()}
          onApply={(fields, example) => {
            edit((copy) => {
              copy.inputs = fields;
              copy.example_input = example;
              copy.schema_version = inputSchemaVersion(
                copy.schema_version,
                fields,
              );
            });
            setNotice(
              "Inputs applied to the draft. Save draft to keep these changes.",
            );
          }}
        />
      )}
      {identityDialog}
      {qualifyImportOpen &&
        draft?.authoring_surface === "canvas" &&
        identity.permissions.includes("author_rule") && (
          <QualifyLogicImport
            api={api}
            draft={draft}
            canApprove={canApproveTool}
            trigger={qualifyImportTrigger.current}
            onClose={() => setQualifyImportOpen(false)}
            onSuccess={() => {
              setQualifyImportOpen(false);
              setNotice(
                "Pinned rule versions qualified. Publish the workflow in Builder.",
              );
            }}
          />
        )}
      {logicLaunch && logicLaunch.workflowId === (spec?.id ?? "") && (
        <CustomLogicDialog
          launch={{ ...logicLaunch, pin: logicLaunch.node?.logic }}
          api={api}
          key={JSON.stringify([
            identity.team,
            identity.subject,
            identity.permissions,
          ])}
          permissions={identity.permissions}
          canUse={canAuthor && (!!logicLaunch.node || !cannotAdd)}
          onClose={() => setLogicLaunch(null)}
          onUse={applyLogic}
        />
      )}
    </>
  );
}
