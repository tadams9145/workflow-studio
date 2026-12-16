/** Whether the sidebar is collapsed to its icons. Expanded is the default and stores nothing;
 * a person who collapses it has that kept in this browser only, and expanding removes it. At
 * 1020px and below the sidebar shows collapsed whatever is stored, and stores nothing. */
export const SIDEBAR_KEY = "workflow-studio.sidebar";

type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export function readSidebarCollapsed(store: Store | undefined): boolean {
  try {
    return store?.getItem(SIDEBAR_KEY) === "collapsed";
  } catch {
    return false;
  }
}

export function storeSidebarCollapsed(store: Store | undefined, collapsed: boolean): void {
  try {
    if (collapsed) store?.setItem(SIDEBAR_KEY, "collapsed");
    else store?.removeItem(SIDEBAR_KEY);
  } catch {
    // Storage may be blocked; the choice still applies to this page.
  }
}

/** The width at and below which the sidebar shows collapsed, as styles.css also says. */
export const NARROW_SIDEBAR_QUERY = "(max-width: 1020px)";
