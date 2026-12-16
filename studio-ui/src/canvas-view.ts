/** Where the canvas looks. Pure geometry: nothing here edits a block's position. */

export type Box = { x: number; y: number; width: number; height: number };
export type Pane = { width: number; height: number };
export type View = { x: number; y: number; zoom: number };

const side = (size: number, padding: number) =>
  Math.floor((size - size / (1 + padding)) / 2);

/**
 * The view to open with when an ordinary fit would draw the graph below `floor`.
 * It keeps `floor` and shows the start of the graph on each axis that does not fit.
 * Returns null when an ordinary fit is readable, or when nothing has a size yet.
 */
export function openingView(
  bounds: Box,
  pane: Pane,
  floor: number,
  padding = 0.12,
): View | null {
  if (!(bounds.width > 0 && bounds.height > 0)) return null;
  if (!(pane.width > 0 && pane.height > 0)) return null;
  const padX = side(pane.width, padding);
  const padY = side(pane.height, padding);
  const fit = Math.min(
    (pane.width - 2 * padX) / bounds.width,
    (pane.height - 2 * padY) / bounds.height,
  );
  if (fit >= floor) return null;
  const along = (size: number, start: number, length: number, pad: number) =>
    length * floor <= size - 2 * pad
      ? (size - length * floor) / 2 - start * floor
      : pad - start * floor;
  return {
    x: along(pane.width, bounds.x, bounds.width, padX),
    y: along(pane.height, bounds.y, bounds.height, padY),
    zoom: floor,
  };
}

/**
 * The view that brings a block wholly into the pane with the smallest move and the same
 * zoom, leaving room beside it for the start of its connections. Returns null when the
 * block is already in view.
 */
export function revealView(
  block: Box,
  view: View,
  pane: Pane,
  margin = 40,
): View | null {
  const shift = (start: number, length: number, size: number) => {
    const low = margin;
    const high = size - margin;
    if (length > high - low || start < low) return low - start;
    if (start + length > high) return high - (start + length);
    return 0;
  };
  const dx = shift(
    block.x * view.zoom + view.x,
    block.width * view.zoom,
    pane.width,
  );
  const dy = shift(
    block.y * view.zoom + view.y,
    block.height * view.zoom,
    pane.height,
  );
  return dx || dy ? { x: view.x + dx, y: view.y + dy, zoom: view.zoom } : null;
}
