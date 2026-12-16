/** The colour theme. Dark is the default and stores nothing; a person may choose light, or
 * follow the operating system, and that choice is kept in this browser only. tokens.css reads
 * the choice from the page root's data-theme attribute. */
export type ThemeChoice = "dark" | "light" | "system";

export const THEME_KEY = "workflow-studio.theme";

type Store = Pick<Storage, "getItem" | "setItem" | "removeItem">;

export function readThemeChoice(store: Store | undefined): ThemeChoice {
  try {
    const value = store?.getItem(THEME_KEY);
    return value === "light" || value === "system" ? value : "dark";
  } catch {
    return "dark";
  }
}

export function storeThemeChoice(store: Store | undefined, choice: ThemeChoice): void {
  try {
    if (choice === "dark") store?.removeItem(THEME_KEY);
    else store?.setItem(THEME_KEY, choice);
  } catch {
    // Storage may be blocked; the choice still applies to this page.
  }
}

export function themeAttribute(choice: ThemeChoice): string | undefined {
  return choice === "dark" ? undefined : choice;
}

export function applyThemeChoice(root: { dataset: DOMStringMap }, choice: ThemeChoice): void {
  const value = themeAttribute(choice);
  if (value) root.dataset.theme = value;
  else delete root.dataset.theme;
}

export function browserStore(): Store | undefined {
  try {
    return window.localStorage;
  } catch {
    return undefined;
  }
}
