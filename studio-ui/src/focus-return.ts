import { useCallback, useEffect, useRef } from "react";

// A button that is disabled while its action runs drops keyboard focus to the page, and the
// person is sent back to the top. When the action ends, give focus back to the control that
// started it, unless the person or the screen has already put focus somewhere else.
export function shouldReturnFocus(
  active: Element | null,
  target: HTMLElement | null,
  body: Element | null = document.body,
): boolean {
  return (
    !!target?.isConnected &&
    !(target as HTMLButtonElement).disabled &&
    (!active || active === body)
  );
}

export function useFocusReturn(busy: unknown): (control: HTMLElement | null) => void {
  const pending = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (busy || !pending.current) return;
    const target = pending.current;
    pending.current = null;
    if (shouldReturnFocus(document.activeElement, target)) target.focus();
  }, [busy]);
  return useCallback((control: HTMLElement | null) => {
    pending.current = control;
  }, []);
}
