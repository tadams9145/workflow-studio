/**
 * What was on screen before each of the most recent edits, and what an Undo took away.
 * It holds values and decides nothing about them.
 */
export interface EditHistory<T> {
  /** The value before each edit, oldest first. */
  past: readonly T[];
  /** The values Undo stepped back from, the next to redo last. */
  future: readonly T[];
}

/** As many edits as the general builder keeps. */
const KEPT = 25;

export function emptyHistory<T>(): EditHistory<T> {
  return { past: [], future: [] };
}

/** Called with the value an edit is about to replace. Nothing can be redone after it. */
export function record<T>(history: EditHistory<T>, before: T): EditHistory<T> {
  return { past: [...history.past, before].slice(-KEPT), future: [] };
}

export function undo<T>(
  history: EditHistory<T>,
  current: T,
): { history: EditHistory<T>; value: T } | null {
  if (!history.past.length) return null;
  return {
    value: history.past[history.past.length - 1],
    history: {
      past: history.past.slice(0, -1),
      future: [...history.future, current],
    },
  };
}

export function redo<T>(
  history: EditHistory<T>,
  current: T,
): { history: EditHistory<T>; value: T } | null {
  if (!history.future.length) return null;
  return {
    value: history.future[history.future.length - 1],
    history: {
      past: [...history.past, current].slice(-KEPT),
      future: history.future.slice(0, -1),
    },
  };
}

/**
 * Which of the two a keystroke asks for: Control or Command with Z, with Shift for redo,
 * or Control or Command with Y. In a text field the keystroke belongs to the field.
 */
export function undoShortcut(
  event: {
    key: string;
    ctrlKey: boolean;
    metaKey: boolean;
    shiftKey: boolean;
    altKey: boolean;
  },
  inTextField: boolean,
): "undo" | "redo" | null {
  if (inTextField || event.altKey || !(event.ctrlKey || event.metaKey))
    return null;
  const key = event.key.toLowerCase();
  if (key === "z") return event.shiftKey ? "redo" : "undo";
  return key === "y" && !event.shiftKey ? "redo" : null;
}
