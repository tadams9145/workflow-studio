import {
  importIfAllowed,
  importRefusal,
  isCertifiedDraft,
} from "@/authoring-rights";
import {
  Download,
  Upload,
  ScanSearch,
  Braces,
  Layers,
  Workflow as WorkflowIcon,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Textarea } from "@/components/ui/textarea";
import { Choice, Field } from "@/components/ui/field";
import { PageHeader } from "@/components/PageHeader";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import type { Draft, ImportPreview, WorkflowBundle } from "@/types";
import { authoringWire, formatAuthoringJson } from "@/workflow-authoring";
import { ApiReference } from "@/ApiReference";
import { IntegrationWorkbench } from "@/IntegrationWorkbench";
import { SdkExamples } from "@/SdkExamples";
import { decodeDraft, jsonObject, pretty } from "@/common/workflow-json";
import { useFocusReturn } from "@/focus-return";
import type { WorkspaceState } from "@/useStudioWorkspace";

function importRequest(
  text: string,
  preview = false,
): [string, "POST", unknown] {
  let versionTwo = false;
  try {
    const document = jsonObject(text);
    versionTwo =
      document.format === "workflow-studio.bundle" && document.version === 2;
  } catch {
    /* The legacy endpoint supplies the validation error. */
  }
  return versionTwo
    ? [
        preview ? "/logic/import/preview" : "/logic/import",
        "POST",
        `{"document":${text.trim()}}`,
      ]
    : [preview ? "/imports/preview" : "/imports", "POST", { document: text }];
}

export default function ApiSdkView({
  acceptImportedWorkflow,
  active,
  api,
  blockWorkflowSwitch,
  busy,
  canAuthor,
  canSubmit,
  dirty,
  draft,
  edit,
  error,
  hostedIdentity,
  identity,
  importInput,
  importOpen,
  importPreview,
  importRefused,
  importText,
  importTrigger,
  inputEditsPending,
  openInputs,
  openRunHistory,
  openWorkflow,
  qualifyImportTrigger,
  refreshSavedWorkflows,
  extendedSavedWorkflows,
  moreSavedWorkflows,
  release,
  rights,
  savedWorkflowError,
  setError,
  setImportOpen,
  setImportPreview,
  setImportText,
  setNotice,
  setQualifyImportOpen,
  spec,
  typeCatalog,
  work,
  workflowInputsTrigger,
  workflows,
}: WorkspaceState["contract"] & { spec: NonNullable<WorkspaceState["spec"]> }) {
  const returnFocus = useFocusReturn(busy);
  return (
    <>
      <section
        className="contract-page"
        hidden={!active}
        aria-labelledby="contract-heading"
      >
        <PageHeader
          id="contract-heading"
          title="API & SDK"
          description={
            <>
              The editor and SDK use the same workflow definition.{" "}
              {hostedIdentity
                ? "The exported project runs against a Studio on the same machine, not this hosted Studio."
                : "Run the exported project against your local Studio."}
            </>
          }
        />
        <IntegrationWorkbench
          active={active}
          api={api}
          work={work}
          workflowId={spec.id}
          currentRelease={release}
          busy={busy}
          canSubmit={canSubmit}
          hosted={hostedIdentity}
          openRun={openRunHistory}
        />
        <ApiReference active={active} />
        <div className="contract-grid">
          <div className="contract-column">
            <section
              className="contract-card"
              aria-labelledby="workflow-settings-heading"
            >
              <h3
                id="workflow-settings-heading"
                className="contract-card-heading"
              >
                <WorkflowIcon size={18} aria-hidden="true" /> Workflow settings
              </h3>
              <Field label="Workflow name" htmlFor="workflow-name">
                <Input
                  id="workflow-name"
                  readOnly={!canAuthor}
                  value={spec.name}
                  onChange={(e) =>
                    edit((copy) => {
                      copy.name = e.target.value;
                    })
                  }
                />
              </Field>
              <Field
                label="Saved workflows"
                hint="Apply or discard input edits and save the draft before switching workflows."
              >
                <Choice
                  label="Saved workflows"
                  disabled={blockWorkflowSwitch || !!busy}
                  onOpenChange={(open) => {
                    if (open && !extendedSavedWorkflows)
                      void refreshSavedWorkflows();
                  }}
                  value={
                    workflows.some((w) => w.spec.id === spec.id) ? spec.id : ""
                  }
                  items={workflows.map((w) => ({
                    value: w.spec.id,
                    label: w.spec.name,
                  }))}
                  onChange={(id) => {
                    if (blockWorkflowSwitch) {
                      setError(
                        "Apply or discard input edits and save the draft before switching workflows.",
                      );
                      return;
                    }
                    const target = workflows.find((w) => w.spec.id === id);
                    if (target) openWorkflow(target);
                  }}
                />
                {moreSavedWorkflows && (
                  <Button
                    type="button"
                    variant="outline"
                    disabled={!!busy || blockWorkflowSwitch}
                    onClick={() =>
                      void work("Loading workflows", moreSavedWorkflows)
                    }
                  >
                    Load more workflows
                  </Button>
                )}
                {extendedSavedWorkflows && (
                  <Button
                    type="button"
                    variant="ghost"
                    disabled={!!busy || blockWorkflowSwitch}
                    onClick={() => void refreshSavedWorkflows()}
                  >
                    Refresh workflows
                  </Button>
                )}
                {savedWorkflowError && (
                  <p role="status" className="field-hint">
                    Saved workflows could not be refreshed. Reopen the list to
                    try again.
                  </p>
                )}
              </Field>
            </section>
            <section
              className="contract-card"
              aria-labelledby="workflow-inputs-heading"
            >
              <h3
                id="workflow-inputs-heading"
                className="contract-card-heading"
              >
                <Braces size={18} aria-hidden="true" /> Workflow inputs
              </h3>
              <p className="section-description">
                {spec.inputs.length
                  ? `${spec.inputs.length} ${spec.inputs.length === 1 ? "field" : "fields"} declared for this workflow.`
                  : "This workflow accepts no inputs."}
              </p>
              {canAuthor && (
                <div className="contract-actions">
                  <Button
                    ref={active ? workflowInputsTrigger : undefined}
                    variant="outline"
                    size="sm"
                    disabled={!!busy}
                    onClick={openInputs}
                  >
                    <Braces size={15} aria-hidden="true" />{" "}
                    {inputEditsPending
                      ? "Resume input edits"
                      : "Edit workflow inputs"}
                  </Button>
                </div>
              )}
              <pre
                className="code-block"
                tabIndex={0}
                aria-label="Workflow inputs JSON"
              >
                {formatAuthoringJson(spec.example_input)}
              </pre>
            </section>
            {active && (
              <SdkExamples
                api={api}
                draft={draft!}
                dirty={dirty}
                currentRelease={release}
              />
            )}
          </div>
          <div className="contract-column">
            <section
              className="contract-card"
              aria-labelledby="workflow-definition-heading"
            >
              <h3
                id="workflow-definition-heading"
                className="contract-card-heading"
              >
                <Layers size={18} aria-hidden="true" /> Workflow definition
              </h3>
              <p className="section-description">{spec.description}</p>
              <p className="section-description">
                Download this draft, edit it in code, and validate it through{" "}
                <code>
                  {spec.schema_version === 4
                    ? "POST /api/logic/validate"
                    : "POST /api/validate"}
                </code>
                .
              </p>
              <div className="contract-actions">
                {draft?.authoring_surface === "canvas" &&
                  identity.permissions.includes("author_rule") &&
                  Object.keys(spec.logic_definitions ?? {}).length > 0 && (
                    <Button
                      ref={qualifyImportTrigger}
                      variant="outline"
                      disabled={!!busy || dirty}
                      onClick={() => setQualifyImportOpen(true)}
                    >
                      Qualify pinned rules
                    </Button>
                  )}
                <Button
                  variant="outline"
                  onClick={() => {
                    const a = document.createElement("a");
                    a.href = URL.createObjectURL(
                      new Blob([formatAuthoringJson(spec)], {
                        type: "application/json",
                      }),
                    );
                    a.download = `${spec.id}.json`;
                    a.click();
                    URL.revokeObjectURL(a.href);
                  }}
                >
                  <Download size={15} aria-hidden="true" /> Export workflow JSON
                </Button>
                <Button
                  variant="outline"
                  ref={importTrigger}
                  disabled={!!busy || blockWorkflowSwitch || !rights.canImport}
                  onClick={() => {
                    setImportOpen(true);
                    setImportPreview(null);
                    setError("");
                  }}
                >
                  <Upload size={15} aria-hidden="true" /> Import workflow
                </Button>
                <Button
                  variant="outline"
                  disabled={!!busy || dirty}
                  onClick={(event) => {
                    returnFocus(event.currentTarget);
                    void work("Exporting", async () => {
                      const bundle = await api<WorkflowBundle>(
                        `/workflows/${spec.id}/bundle`,
                        "GET",
                        undefined,
                        decodeDraft,
                      );
                      const a = document.createElement("a");
                      a.href = URL.createObjectURL(
                        new Blob([authoringWire(bundle)], {
                          type: "application/json",
                        }),
                      );
                      a.download = `${spec.id}.bundle.json`;
                      a.click();
                      URL.revokeObjectURL(a.href);
                      setNotice(
                        "Bundle exported with operation fixtures and saved tests.",
                      );
                    });
                  }}
                >
                  <Download size={15} aria-hidden="true" /> Export workflow
                  bundle
                </Button>
              </div>
              <p className="section-description">
                Save your draft before importing or exporting a bundle. Bundles
                include synthetic operations and tests; imported operations
                require fixture approval.
              </p>
              <pre
                className="code-block definition-preview"
                tabIndex={0}
                aria-label="Workflow definition JSON"
              >
                {pretty(spec)}
              </pre>
            </section>
          </div>
        </div>
      </section>
      <Dialog
        open={importOpen && active}
        onOpenChange={(open) => {
          if (!busy) setImportOpen(open);
        }}
      >
        <DialogContent
          className="endpoint-dialog"
          onCloseAutoFocus={(event) => {
            event.preventDefault();
            importTrigger.current?.focus();
          }}
        >
          <DialogHeader>
            <DialogTitle>Import a workflow</DialogTitle>
            <DialogDescription>
              Paste workflow JSON or a portable bundle. Existing workflows and
              operation versions are preserved. New operations are imported as
              drafts.
              {!identity.permissions.includes("author_uncertified") &&
                " Your role can import certified workflow types only."}
            </DialogDescription>
          </DialogHeader>
          <form
            noValidate
            onSubmit={(event) => {
              event.preventDefault();
              void work("Checking import", async () => {
                const preview = await api<ImportPreview>(
                  ...importRequest(importText, true),
                );
                setImportPreview(preview);
                const refused = importRefusal(
                  identity.permissions,
                  preview.workflow?.id,
                  isCertifiedDraft(preview.workflow, typeCatalog),
                );
                if (refused) throw new Error(refused);
                if (!preview.valid)
                  throw new Error(
                    "Resolve the listed workflow issues before importing.",
                  );
              });
            }}
          >
            <Field label="Workflow or bundle JSON" htmlFor="workflow-import">
              <Textarea
                id="workflow-import"
                ref={importInput}
                aria-label="Workflow or bundle JSON"
                className="resize-none"
                rows={12}
                value={importText}
                disabled={!!busy}
                aria-invalid={!!error}
                aria-describedby={error ? "import-error" : undefined}
                onChange={(event) => {
                  setImportText(event.target.value);
                  setImportPreview(null);
                  setError("");
                }}
              />
            </Field>
            {error && (
              <p id="import-error" role="alert" className="inline-error">
                {error}
              </p>
            )}
            {importPreview && (
              <div role="status">
                <strong>{importPreview.workflow.name}</strong>
                <p>
                  {importPreview.workflow.nodes.length} steps ·{" "}
                  {importPreview.operations.length} included operations ·{" "}
                  {importPreview.tests.length} tests
                </p>
                {importPreview.issues.map((issue, i) => (
                  <p key={i}>{issue.message}</p>
                ))}
              </div>
            )}
            <DialogFooter>
              <Button
                type="button"
                variant="outline"
                disabled={!!busy}
                onClick={() => setImportOpen(false)}
              >
                Cancel
              </Button>
              <Button
                type="submit"
                variant="outline"
                disabled={!!busy || !importText.trim()}
              >
                <ScanSearch size={16} aria-hidden="true" /> Check import
              </Button>
              <Button
                type="button"
                disabled={!!busy || !importPreview?.valid || !!importRefused}
                onClick={() =>
                  void work("Importing", async () => {
                    // The import is refused here as well, whatever the button offered.
                    const imported = await importIfAllowed(
                      identity.permissions,
                      importPreview?.workflow?.id,
                      () =>
                        api<Draft>(...importRequest(importText), decodeDraft),
                      isCertifiedDraft(importPreview?.workflow, typeCatalog),
                    );
                    await acceptImportedWorkflow(imported);
                  })
                }
              >
                Import as new workflow
              </Button>
            </DialogFooter>
          </form>
        </DialogContent>
      </Dialog>
    </>
  );
}
