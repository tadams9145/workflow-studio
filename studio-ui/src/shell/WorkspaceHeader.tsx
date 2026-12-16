import { useState, useSyncExternalStore, type ReactNode } from "react";
import {
  UserRoundCog,
  LogOut,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  ScrollText,
  ShieldCheck,
  Workflow as WorkflowIcon,
} from "lucide-react";
import { Button } from "@/components/ui/button";
import { signOutOfStudio } from "@/token-sign-in";
import { workspaceHash } from "@/workspace-route";
import { browserStore } from "@/theme";
import {
  NARROW_SIDEBAR_QUERY,
  readSidebarCollapsed,
  storeSidebarCollapsed,
} from "@/sidebar";
import { ThemeSwitch } from "./ThemeSwitch";
import type { WorkspaceState } from "@/useStudioWorkspace";

/** Whether the window is narrow enough that the sidebar shows collapsed whatever was chosen. */
function useNarrowWindow(): boolean {
  return useSyncExternalStore(
    (notify) => {
      const query = window.matchMedia?.(NARROW_SIDEBAR_QUERY);
      query?.addEventListener("change", notify);
      return () => query?.removeEventListener("change", notify);
    },
    () => window.matchMedia?.(NARROW_SIDEBAR_QUERY).matches ?? false,
    () => false,
  );
}

/**
 * The sidebar, top to bottom in reading and Tab order: the brand and the collapse toggle, the
 * ways to start, the workspace views (only while a page that has them is shown), then who is
 * signed in, in which environment, and the theme. The open workflow's own context is in the
 * page, beside its heading: see WorkspaceContext.
 */
export function WorkspaceHeader({
  blockWorkflowSwitch,
  busy,
  canAuthor,
  hostedIdentity,
  identity,
  identityLabel,
  identityTrigger,
  newWorkflowTrigger,
  openLogic,
  rights,
  sessionKnown,
  setError,
  setIdentityOpen,
  setNewWorkflowOpen,
  setTypedRefusal,
  showNewWorkflow,
  spec,
  nav,
}: WorkspaceState["header"] & { nav?: ReactNode }) {
  const [collapsed, setCollapsed] = useState(() =>
    readSidebarCollapsed(browserStore()),
  );
  const narrow = useNarrowWindow();
  const toggle = () => {
    const next = !collapsed;
    storeSidebarCollapsed(browserStore(), next);
    setCollapsed(next);
  };
  return (
    <header
      className="product-bar"
      data-sidebar={collapsed || narrow ? "collapsed" : "expanded"}
    >
      <div className="sidebar-top">
        <a
          className="brand"
          href={workspaceHash({ view: "build", workflowId: spec?.id })}
          aria-label="Workflow Studio home"
        >
          <span className="brand-mark">
            <WorkflowIcon size={17} aria-hidden="true" />
          </span>
          <strong className="brand-wordmark">Workflow Studio</strong>
        </a>
        <button
          type="button"
          className="sidebar-toggle"
          aria-label={collapsed ? "Expand sidebar" : "Collapse sidebar"}
          aria-expanded={!collapsed}
          onClick={toggle}
        >
          {collapsed ? (
            <PanelLeftOpen size={16} aria-hidden="true" />
          ) : (
            <PanelLeftClose size={16} aria-hidden="true" />
          )}
        </button>
      </div>
      <div className="sidebar-actions">
        {showNewWorkflow &&
          !canAuthor &&
          identity.permissions.includes("read") && (
            <Button
              variant="outline"
              size="sm"
              disabled={!!busy}
              onClick={(event) => openLogic(event.currentTarget)}
            >
              <ScrollText size={15} aria-hidden="true" />
              <span className="sidebar-label">Browse rules</span>
            </Button>
          )}
        {showNewWorkflow && rights.canStart && (
          <Button
            ref={newWorkflowTrigger}
            variant="outline"
            size="sm"
            disabled={!!busy || blockWorkflowSwitch}
            title={
              blockWorkflowSwitch
                ? "Apply or discard input edits and save the current draft first."
                : undefined
            }
            onClick={() => {
              setError("");
              setTypedRefusal(null);
              setNewWorkflowOpen(true);
            }}
          >
            <Plus size={15} aria-hidden="true" />
            <span className="sidebar-label">New workflow</span>
          </Button>
        )}
      </div>
      {nav}
      <div className="sidebar-footer">
        <span
          className="workspace-mode"
          title="Synthetic pricing data, simulated sources and scripted AI."
        >
          <ShieldCheck size={14} aria-hidden="true" />
          <span className="sidebar-label">
            {identity.sign_in_mode === undefined
              ? "Synthetic workspace"
              : hostedIdentity
                ? "Entra · synthetic"
                : "Local · synthetic"}
          </span>
        </span>
        {sessionKnown ? (
          <span className="identity-label">{identityLabel}</span>
        ) : (
          // Keeps the label's place until the session is read, so the sidebar does not move.
          <span className="identity-label-pending" aria-hidden="true">
            {identityLabel}
          </span>
        )}
        {identity.sign_in_mode === "entra-token" && (
          <Button
            variant="outline"
            size="sm"
            disabled={!!busy}
            onClick={() => signOutOfStudio()}
          >
            <LogOut size={15} aria-hidden="true" />
            <span className="sidebar-label">Sign out</span>
          </Button>
        )}
        {identity.fixture_sign_in && (
          <Button
            variant="outline"
            size="sm"
            ref={identityTrigger}
            disabled={!!busy || blockWorkflowSwitch}
            title={
              blockWorkflowSwitch
                ? "Save the draft before switching identities"
                : undefined
            }
            onClick={() => setIdentityOpen(true)}
          >
            <UserRoundCog size={15} aria-hidden="true" />
            <span className="sidebar-label">Switch fixture identity</span>
          </Button>
        )}
        <ThemeSwitch />
      </div>
    </header>
  );
}
