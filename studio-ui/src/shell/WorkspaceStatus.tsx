import type { ReactNode } from "react";
import {
  ClipboardList,
  Loader2,
  KeyRound,
  RefreshCw,
  Unplug,
  Workflow as WorkflowIcon,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import type { WorkspaceState } from "@/useStudioWorkspace";

/** Which page the workspace shows. Only a standalone page and the workspace show the views. */
export type WorkspacePage =
  | "loading"
  | "sign-in"
  | "no-role"
  | "standalone"
  | "empty"
  | "workspace";

/**
 * The page on screen, decided once for the page below and for the sidebar, so the sidebar
 * shows the views exactly when a page that has them is shown.
 */
export function workspacePage(
  {
    loading,
    hostedIdentity,
    identity,
    reloadRequired,
    spec,
  }: Pick<
    WorkspaceState["status"],
    "loading" | "hostedIdentity" | "identity" | "reloadRequired" | "spec"
  >,
  standalone: boolean,
): WorkspacePage {
  if (loading) return "loading";
  if (reloadRequired) return "empty";
  if (identity.fixture_sign_in && identity.subject === "anonymous")
    return "sign-in";
  if (hostedIdentity && !identity.permissions.includes("read"))
    return "no-role";
  if (standalone) return "standalone";
  return spec ? "workspace" : "empty";
}

/** Whether a page shows the workspace views. */
export const pageHasViews = (page: WorkspacePage) =>
  page === "standalone" || page === "workspace";

export function WorkspaceStatus({
  loading,
  moreWorkflows,
  savedWorkflowError,
  canAuthor,
  canManageReleases,
  canReadAudit,
  navigate,
  error,
  hostedIdentity,
  identity,
  load,
  reloadRequired,
  spec,
  workspaceReady,
  onOpenAudit,
  standalonePage,
  emptyWorkspaceRecovery,
  children,
}: WorkspaceState["status"] & {
  onOpenAudit: () => void;
  standalonePage?: ReactNode;
  emptyWorkspaceRecovery: ReactNode;
  children: ReactNode;
}) {
  const page = workspacePage(
    { loading, hostedIdentity, identity, reloadRequired, spec },
    !!standalonePage,
  );
  return page === "loading" ? (
    <main id="studio-main" className="loading-page" tabIndex={-1}>
      <Loader2 className="spin" />
      <h1>Opening your workspace</h1>
      <p>Loading the workflow catalog.</p>
    </main>
  ) : page === "sign-in" ? (
    <main id="studio-main" className="loading-page" tabIndex={-1}>
      <h1>Sign in to Workflow Studio</h1>
      <p>
        Choose Switch fixture identity and enter the access code for your role.
      </p>
    </main>
  ) : page === "no-role" ? (
    <main id="studio-main" className="loading-page" tabIndex={-1}>
      <h1>No Studio role assigned</h1>
      <p>Your administrator can assign a Workflow Studio app role.</p>
    </main>
  ) : page === "standalone" ? (
    // The audit and access pages need no workflow: a fresh workspace has none yet, and its
    // release owner still grants access and an auditor still reads the record.
    standalonePage
  ) : page === "empty" ? (
    <main id="studio-main" className="loading-page" tabIndex={-1}>
      {workspaceReady ? <WorkflowIcon /> : <Unplug />}
      <h1>
        {!workspaceReady
          ? "Workspace unavailable"
          : moreWorkflows
            ? "Saved workflows"
            : "No workflows yet"}
      </h1>
      {!workspaceReady ? (
        <>
          <p role="alert">{error}</p>
          <Button
            onClick={() =>
              reloadRequired ? window.location.reload() : void load()
            }
          >
            <RefreshCw size={16} aria-hidden="true" />{" "}
            {reloadRequired ? "Reload workspace" : "Try again"}
          </Button>
        </>
      ) : emptyWorkspaceRecovery ? (
        emptyWorkspaceRecovery
      ) : moreWorkflows ? (
        <>
          {savedWorkflowError && (
            <p role="alert">Workflows could not be loaded. Try again.</p>
          )}
          <Button onClick={() => void moreWorkflows()}>
            Load more workflows
          </Button>
        </>
      ) : (
        <>
          <p>
            {canAuthor
              ? "Create a workflow to start building in this workspace."
              : "Saved workflows will appear here when an author creates one."}
          </p>
          {canManageReleases && (
            <Button
              variant="outline"
              onClick={() => navigate({ view: "access" })}
            >
              <KeyRound size={16} aria-hidden="true" /> Manage access
            </Button>
          )}
        </>
      )}
      {workspaceReady && canReadAudit && (
        <Button variant="outline" onClick={onOpenAudit}>
          <ClipboardList size={16} aria-hidden="true" /> Audit record
        </Button>
      )}
    </main>
  ) : (
    children
  );
}
