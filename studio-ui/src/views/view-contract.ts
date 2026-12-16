/**
 * The contract every workspace view module keeps (lane 7K, and the lanes that add views).
 *
 * One module per view under `src/views/`, each default-exporting its component, and a small
 * shell in `App.tsx`. The shell owns workspace state, the identity request gate and route
 * lifetimes; a view receives them and never re-derives them. Views here are navigation only:
 * the server stays the authority for every right, so `rights` hides a control and grants
 * nothing.
 *
 * A view that is declared but not built has `available: false` and is never reachable.
 */
import type { WorkspaceView } from "../WorkspaceFrame";

/** Rights as the server names them (`packages/workflow-studio-server/src/workflow_studio_server/interfaces/access.py`). */
export type ViewRight =
  | "read"
  | "submit"
  | "author"
  | "author_uncertified"
  | "author_rule"
  | "publish"
  | "review"
  | "approve_tool"
  | "activate"
  | "manage_releases"
  | "read_audit"
  | "read_evidence";

/** The four views that exist today, and those Release 1 lanes add later. */
export type ViewId = WorkspaceView | "releases" | "audit" | "access";

export type ViewDeclaration = {
  /** The workspace view ID, as `WorkspaceFrame` and `workspace-route.ts` name it. */
  readonly id: ViewId;
  /** The navigation label people read. */
  readonly label: string;
  /** The module's path under `studio-ui/src/`. */
  readonly module: string;
  /** The view's base hash route, as `workspaceHash` writes it. */
  readonly hash: string;
  /** Any one of these shows the view; an empty list shows it to every signed-in identity. */
  readonly rights: readonly ViewRight[];
  /** False until the view's lane has built and merged it. */
  readonly available: boolean;
  /** The lane that owns the module. */
  readonly lane: string;
};

export const viewDeclarations: readonly ViewDeclaration[] = [
  { id: "build", label: "Builder", module: "views/BuilderView.tsx", hash: "#/", rights: [], available: true, lane: "7K" },
  { id: "history", label: "Run history", module: "views/RunHistoryView.tsx", hash: "#/runs", rights: [], available: true, lane: "7K" },
  { id: "reviews", label: "Review inbox", module: "views/ReviewInboxView.tsx", hash: "#/reviews", rights: [], available: true, lane: "7K" },
  { id: "contract", label: "API & SDK", module: "views/ApiSdkView.tsx", hash: "#/api", rights: [], available: true, lane: "7K" },
  { id: "releases", label: "Releases", module: "views/ReleasesView.tsx", hash: "#/releases", rights: ["activate", "manage_releases", "publish"], available: true, lane: "9D" },
  { id: "audit", label: "Audit record", module: "views/AuditView.tsx", hash: "#/audit", rights: ["read_audit"], available: true, lane: "7E" },
  { id: "access", label: "Access", module: "views/AccessView.tsx", hash: "#/access", rights: ["manage_releases"], available: true, lane: "7C" },
];

/** The views an identity can navigate to: built, and permitted by one of its rights. */
export function reachableViews(
  permissions: readonly string[],
  declarations: readonly ViewDeclaration[] = viewDeclarations,
): ViewDeclaration[] {
  return declarations.filter(
    (view) =>
      view.available &&
      (view.rights.length === 0 || view.rights.some((right) => permissions.includes(right))),
  );
}
