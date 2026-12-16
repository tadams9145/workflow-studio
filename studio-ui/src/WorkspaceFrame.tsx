import type { ReactNode } from "react";
import { reachableViews } from "./views/view-contract";
import {
  Code2,
  ClipboardList,
  History,
  KeyRound,
  PanelLeft,
  Tags,
  UserRoundCheck,
  Workflow as WorkflowIcon,
} from "lucide-react";

/** Whether one of these rights opens the audit view (`read_audit`, lane 7E). */
export const canOpenAudit = (rights: readonly string[]) =>
  reachableViews(rights).some((view) => view.id === "audit");

/** Whether one of these rights opens the Releases view (lane 9D), as the view contract says. */
export const canOpenReleases = (rights: readonly string[]) =>
  reachableViews(rights).some((view) => view.id === "releases");

export const workspaceViews = [
  { id: "build", label: "Builder", icon: WorkflowIcon },
  { id: "history", label: "Run history", icon: History },
  { id: "reviews", label: "Review inbox", icon: UserRoundCheck },
  { id: "contract", label: "API & SDK", icon: Code2 },
  { id: "releases", label: "Releases", icon: Tags },
  { id: "audit", label: "Audit record", icon: ClipboardList },
  { id: "access", label: "Access", icon: KeyRound },
] as const;
export type WorkspaceView =
  | "build"
  | "history"
  | "reviews"
  | "contract"
  | "releases"
  | "audit"
  | "access";

/** The views an identity may open, less any hidden, in `workspaceViews` order. */
function shownViews(
  permissions: readonly string[],
  hidden: readonly WorkspaceView[],
) {
  const reachable = new Set(reachableViews(permissions).map((item) => item.id));
  return workspaceViews.filter(
    ({ id }) => reachable.has(id) && !hidden.includes(id),
  );
}

/**
 * The workspace views, which the sidebar shows while a workspace page is on screen. Each item
 * shows its icon and its name; collapsed, only the icon, with the name on hover and focus.
 */
export function WorkspaceNav({
  view,
  onNavigate,
  libraryOpen,
  onToggleLibrary,
  permissions,
  hidden = [],
}: {
  /** Views this identity has no right to; navigation only, the server decides access. */
  hidden?: readonly WorkspaceView[];
  view: WorkspaceView;
  onNavigate: (view: WorkspaceView) => void;
  libraryOpen: boolean;
  onToggleLibrary: () => void;
  /** The identity's rights: a view that names rights shows only to one who holds one. */
  permissions: readonly string[];
}) {
  return (
    <nav className="workspace-nav" aria-label="Workspace views">
      {shownViews(permissions, hidden).map(({ id, label, icon: Icon }) => (
        <button
          type="button"
          key={id}
          className={view === id ? "active" : ""}
          aria-label={label}
          aria-current={view === id ? "page" : undefined}
          aria-controls="studio-main"
          onClick={() => onNavigate(id)}
        >
          <Icon size={16} aria-hidden="true" />
          <span className="workspace-nav-label" aria-hidden="true">
            {label}
          </span>
        </button>
      ))}
      {view === "build" && (
        <>
          <span className="workspace-nav-separator" aria-hidden="true" />
          <button
            type="button"
            data-panel-toggle
            className={`workspace-nav-utility${libraryOpen ? " active" : ""}`}
            aria-label={
              libraryOpen ? "Hide step library" : "Show step library"
            }
            aria-expanded={libraryOpen}
            aria-controls="step-library"
            onClick={onToggleLibrary}
          >
            <PanelLeft size={16} aria-hidden="true" />
            <span className="workspace-nav-label" aria-hidden="true">
              {libraryOpen ? "Hide step library" : "Show step library"}
            </span>
          </button>
        </>
      )}
    </nav>
  );
}

/** The page beside the sidebar: one `main`, named after the view it shows. */
export function WorkspaceFrame({
  children,
  view,
  permissions,
  builderTitle,
  pageHeader,
  hidden = [],
}: {
  children: ReactNode;
  /**
   * The open workflow's context (version, actions, and on API & SDK its title): shown on
   * Builder beside the h1, and on API & SDK as the row that opens the page.
   */
  pageHeader?: ReactNode;
  /** Views the navigation hides, so the page is named as the navigation names it. */
  hidden?: readonly WorkspaceView[];
  view: WorkspaceView;
  builderTitle?: string;
  /** The identity's rights, which decide the views the navigation shows. */
  permissions: readonly string[];
}) {
  const current = shownViews(permissions, hidden).find(
    (item) => item.id === view,
  );
  return (
    <main
      id="studio-main"
      className="workspace-content"
      data-view={view}
      aria-label={current?.label ?? "Workspace"}
      tabIndex={-1}
    >
      {/* One element for both views, so switching between them keeps the version's reads. */}
      {((view === "build" && builderTitle) ||
        (view === "contract" && pageHeader)) && (
        <div
          className={
            view === "build"
              ? "product-context builder-page-heading"
              : "product-context contract-page-context"
          }
        >
          {view === "build" && <h1>{builderTitle}</h1>}
          {pageHeader}
        </div>
      )}
      {children}
    </main>
  );
}
