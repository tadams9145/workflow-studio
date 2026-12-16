import { Button } from "@/components/ui/button";
import { useEffect, useRef } from "react";
import {
  WorkspaceFrame,
  WorkspaceNav,
  type WorkspaceView,
} from "./WorkspaceFrame";
import { useStudioWorkspace } from "./useStudioWorkspace";
import { WorkspaceHeader } from "./shell/WorkspaceHeader";
import { WorkspaceContext } from "./shell/WorkspaceContext";
import { WorkspaceDialogs } from "./shell/WorkspaceDialogs";
import { IdentityDialog } from "./shell/IdentityDialog";
import { EndpointDialog } from "./shell/EndpointDialog";
import {
  WorkspaceStatus,
  pageHasViews,
  workspacePage,
} from "./shell/WorkspaceStatus";
import {
  WorkspaceEditRecovery,
  WorkspaceFeedback,
} from "./shell/WorkspaceFeedback";
import BuilderView from "./views/BuilderView";
import RunHistoryView from "./views/RunHistoryView";
import ReviewInboxView from "./views/ReviewInboxView";
import ApiSdkView from "./views/ApiSdkView";
import ReleasesView, { ReleasesUnavailable } from "./views/ReleasesView";
import AccessView from "./views/AccessView";
import AuditView from "./views/AuditView";

function focusWorkspace(title: boolean) {
  const main = document.getElementById("studio-main");
  const heading =
    title &&
    Array.from(main?.querySelectorAll<HTMLHeadingElement>("h1") ?? []).find(
      (item) => item.getClientRects().length > 0,
    );
  if (heading && !heading.hasAttribute("tabindex")) heading.tabIndex = -1;
  (heading || main)?.focus();
}

export function StudioShell() {
  const {
    identityChangingElsewhere,
    view,
    spec,
    route,
    navigateView,
    libraryOpen,
    setLibraryOpen,
    header,
    workflowDialogs,
    identityDialog,
    endpointDialog,
    status,
    feedback,
    keepReviewsMounted,
    reviews,
    history,
    contract,
    stepLibrary,
    canvas,
    stepInspector,
    runPanel,
    builder,
    releases,
    standalone,
  } = useStudioWorkspace();

  const pendingEntry = useRef<{
    view: WorkspaceView;
    previousFocus: Element | null;
  } | null>(null);
  const enterView = (next: WorkspaceView) => {
    if (next === view && !route.invalid) {
      focusWorkspace(true);
      return;
    }
    pendingEntry.current = {
      view: next,
      previousFocus: document.activeElement,
    };
    navigateView(next);
  };
  useEffect(() => {
    // A navigation activation owns one focus move. Reads and hash changes do not.
    const entry = pendingEntry.current;
    pendingEntry.current = null;
    if (
      entry?.view === view &&
      (document.activeElement === entry.previousFocus ||
        document.activeElement === document.body)
    ) {
      focusWorkspace(true);
    }
  }, [view, route.invalid]);

  const accessView = (
    <AccessView
      api={standalone.api}
      canManage={standalone.canManageReleases}
      allowLocalSubjects={standalone.allowLocalSubjects}
      onDialogCoverageChange={standalone.setAccessDialogCovered}
    />
  );

  // The audit and access pages need no workflow: a fresh workspace has none yet, and its
  // release owner still grants access and an auditor still reads the record.
  const standalonePage =
    view === "audit" ? (
      <WorkspaceFrame view={view} permissions={standalone.permissions}>
        {standalone.canReadAudit ? (
          <AuditView
            key={standalone.reviewIdentity}
            api={standalone.api}
            canManageReleases={standalone.canManageReleases}
          />
        ) : (
          <p className="audit-view" role="status">
            Your role cannot read the audit record.
          </p>
        )}
      </WorkspaceFrame>
    ) : view === "access" && !spec && !route.invalid ? (
      <WorkspaceFrame view={view} permissions={standalone.permissions}>
        {accessView}
      </WorkspaceFrame>
    ) : null;
  // The page below and the sidebar's views are decided together, so they cannot disagree.
  const page = workspacePage(status, !!standalonePage);
  const hidden: WorkspaceView[] =
    page === "workspace" && !releases.visible ? ["releases"] : [];

  if (identityChangingElsewhere) {
    return (
      <main className="loading-page" role="status">
        <h1>Checking your Studio identity</h1>
        <p>The session changed in another tab.</p>
      </main>
    );
  }
  return (
    <div className="studio-shell">
      <a
        className="workspace-skip-link"
        href="#studio-main"
        onClick={(event) => {
          event.preventDefault();
          focusWorkspace(false);
        }}
      >
        Skip to main content
      </a>
      <WorkspaceHeader
        {...header}
        nav={
          pageHasViews(page) && (
            <WorkspaceNav
              view={view}
              permissions={standalone.permissions}
              hidden={hidden}
              onNavigate={enterView}
              libraryOpen={libraryOpen}
              onToggleLibrary={() => setLibraryOpen((open) => !open)}
            />
          )
        }
      />
      <div className="studio-content">
        <WorkspaceDialogs
          {...workflowDialogs}
          identityDialog={<IdentityDialog {...identityDialog} />}
        />
        <WorkspaceStatus
          {...status}
          onOpenAudit={() => enterView("audit")}
          standalonePage={standalonePage}
          emptyWorkspaceRecovery={
            feedback.editRecovery && (
              <WorkspaceEditRecovery {...feedback.editRecovery} />
            )
          }
        >
          {spec && (
            <WorkspaceFrame
              view={view}
              permissions={standalone.permissions}
              hidden={hidden}
              builderTitle={header.showWorkflowContext ? spec.name : "Builder"}
              pageHeader={<WorkspaceContext {...header} />}
            >
              <WorkspaceFeedback {...feedback} />
              {keepReviewsMounted && <ReviewInboxView {...reviews} />}
              {route.invalid ? (
                <section
                  className="run-empty"
                  aria-label="Invalid workspace link"
                >
                  <div>
                    <h2>Invalid workspace link</h2>
                    <p>
                      Open a workflow, run or review from the workspace
                      navigation.
                    </p>
                    <Button variant="outline" onClick={() => enterView("build")}>
                      Return to Builder
                    </Button>
                  </div>
                </section>
              ) : view === "access" ? (
                accessView
              ) : view === "build" ? (
                <BuilderView
                  {...builder}
                  spec={spec}
                  stepLibrary={stepLibrary}
                  canvas={canvas}
                  stepInspector={stepInspector}
                  runPanel={runPanel}
                />
              ) : view === "history" ? (
                <RunHistoryView {...history} />
              ) : view === "releases" ? (
                releases.visible ? (
                  <ReleasesView
                    api={releases.api}
                    permissions={releases.permissions}
                    active
                  />
                ) : (
                  // A direct link without a release right: say so, and read nothing.
                  <ReleasesUnavailable />
                )
              ) : null}
              <ApiSdkView {...contract} spec={spec} />
              <EndpointDialog {...endpointDialog} />
            </WorkspaceFrame>
          )}
        </WorkspaceStatus>
      </div>
    </div>
  );
}
