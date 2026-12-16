import { VersionBadge } from "@/VersionBadge";
import { ArrowUpRight, Copy, Loader2, Play, Save } from "lucide-react";
import { Button } from "@/components/ui/button";
import type { WorkspaceState } from "@/useStudioWorkspace";

/**
 * The open workflow's context, which the page carries rather than the top bar: on API & SDK
 * the workflow's title, then its version, then a general workflow's actions. Builder shows it
 * beside its own h1, which already names the workflow; API & SDK shows it above its heading.
 * Exactly one is mounted, and only while Builder or API & SDK is on screen.
 */
export function WorkspaceContext({
  api,
  busy,
  canAuthor,
  canSubmit,
  dirty,
  execute,
  inputEditsPending,
  isPricing,
  loading,
  navigate,
  pinned,
  pricingVersions,
  publish,
  release,
  rights,
  save,
  setDirty,
  setDraft,
  setIssues,
  setNotice,
  setReceipt,
  setRelease,
  setRun,
  setUndo,
  showWorkflowContext,
  spec,
  typedType,
  view,
  work,
}: WorkspaceState["header"]) {
  if (loading || !spec || !showWorkflowContext) return null;
  return (
    <>
      <div className="title-line">
        {view === "contract" && (
          <span className="product-workflow-title" title={spec.name}>
            {spec.name}
          </span>
        )}
        <VersionBadge
          api={api}
          release={release}
          dirty={dirty}
          panel={pricingVersions.heading}
          workflowId={spec.id}
          draftShown={rights.canAuthor}
          changes={pricingVersions.changes}
        />
      </div>
      {!isPricing && !typedType && pinned === "none" && (
        <fieldset className="heading-actions" aria-label="Workflow actions">
          <Button
            variant="outline"
            size="sm"
            disabled={!!busy || !canAuthor || inputEditsPending}
            aria-label="Duplicate workflow"
            title="Create an independent copy of this workflow"
            onClick={() => {
              const copy = { ...spec };
              copy.id = `flow-${crypto.randomUUID().slice(0, 8)}`;
              copy.name = `${copy.name.slice(0, 65)} copy`;
              setDraft({ spec: copy, revision: 0, saved_at: "" });
              if (view === "build") navigate({ view, workflowId: copy.id });
              setDirty(true);
              setUndo([]);
              setRelease(null);
              setIssues([]);
              setRun(null);
              setReceipt(null);
              setNotice(
                "Independent draft created. Save it to keep it in this workspace.",
              );
            }}
          >
            <Copy size={15} />
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={!!busy || !canAuthor}
            onClick={() =>
              void work("Saving", async () => {
                await save();
                setNotice("Draft saved in Studio.");
              })
            }
          >
            <Save size={15} aria-hidden="true" /> Save draft
          </Button>
          <Button
            variant="outline"
            size="sm"
            disabled={!!busy || !rights.canPublish || inputEditsPending}
            onClick={() =>
              void work("Publishing", async () => {
                await publish();
              })
            }
          >
            <ArrowUpRight size={15} /> Publish version
          </Button>
          <Button
            size="sm"
            disabled={!!busy || !canSubmit || inputEditsPending}
            className="run-button"
            aria-busy={busy === "Running"}
            onClick={() => void work("Running", () => execute())}
          >
            {busy === "Running" ? (
              <Loader2 size={15} className="spin" />
            ) : (
              <Play size={15} />
            )}{" "}
            Run workflow
          </Button>
        </fieldset>
      )}
    </>
  );
}
