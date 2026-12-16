// Keep asynchronous status and dialog cleanup from taking focus from an editor or menu.
const editingControls = [
  "input:not([type=hidden])",
  "textarea",
  "select",
  "[contenteditable]:not([contenteditable=false])",
  '[role="textbox"]',
  '[role="combobox"]',
  '[role="listbox"]',
  '[role="option"]',
].join(", ");

export function hasEditingFocus(
  active: Element | null = document.activeElement,
): boolean {
  return !!active?.isConnected && !!active.closest(editingControls);
}
