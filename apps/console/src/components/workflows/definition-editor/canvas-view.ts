import { type ColorMode, getNodesBounds, type Node, type ReactFlowInstance } from '@xyflow/react';
import { useTheme } from 'next-themes';

/**
 * The colour scheme a canvas is forced to: the console's own light or dark choice, so the browser's system setting cannot
 * override it. Undefined until next-themes has resolved the choice; the page's `light` or `dark` class already styles the
 * canvas until then.
 */
export function useCanvasColorMode(): ColorMode | undefined {
  const { resolvedTheme } = useTheme();
  return resolvedTheme === 'dark' || resolvedTheme === 'light' ? resolvedTheme : undefined;
}

/** The smallest zoom at which a step's title and ports can still be read; fit never goes below it. */
export const READABLE_ZOOM = 0.65;
/** How far the canvas zooms out: low enough that Fit to view shows every step of a wide workflow (13 steps, 2,340 px)
 * on a 400 px phone. */
export const MIN_ZOOM = 0.1;
const PAD = 48;

/** Fit to view (the button and the 1 key): every step on screen, however small that makes them. */
export function wholeFit(flow: Pick<ReactFlowInstance, 'fitView'>) {
  // React Flow 13 reads a number as pixels, so the margin is a percentage of each side: 3.7% is the margin a ratio of 0.08 meant.
  void flow.fitView({ padding: '3.7%', minZoom: MIN_ZOOM, maxZoom: 1 });
}

/**
 * The view a canvas opens at: the graph fitted, but never below `READABLE_ZOOM`, so a graph too wide to read whole opens
 * at that zoom with `startId` (the trigger) at the left edge, and the person pans the rest or presses Fit to view.
 */
export function readableFit(flow: Pick<ReactFlowInstance, 'getNodes' | 'setViewport'>, el: HTMLElement | null, startId?: string) {
  const nodes = flow.getNodes() as Node[];
  if (!el || nodes.length === 0) return;
  const { width, height } = el.getBoundingClientRect();
  const b = getNodesBounds(nodes);
  const fit = Math.min((width - 2 * PAD) / Math.max(b.width, 1), (height - 2 * PAD) / Math.max(b.height, 1), 1);
  if (fit >= READABLE_ZOOM) {
    void flow.setViewport({ x: (width - b.width * fit) / 2 - b.x * fit, y: (height - b.height * fit) / 2 - b.y * fit, zoom: fit });
    return;
  }
  const zoom = READABLE_ZOOM;
  const start = nodes.find((n) => n.id === startId) ?? nodes.reduce((a, n) => (n.position.x < a.position.x ? n : a));
  const h = start.measured?.height ?? 80;
  // Centred top to bottom on the steps that are in view at this zoom, from the trigger to the right edge, so steps
  // further right that sit higher or lower do not push the visible rows low with empty canvas above. When those steps
  // are taller than the canvas, it is centred on the trigger.
  const right = start.position.x + (width - PAD) / zoom;
  const seen = nodes.filter((n) => n.position.x < right);
  const v = getNodesBounds(seen.length ? seen : nodes);
  const y = v.height * zoom <= height - 16 ? (height - v.height * zoom) / 2 - v.y * zoom : height / 2 - (start.position.y + h / 2) * zoom;
  void flow.setViewport({ x: PAD - start.position.x * zoom, y, zoom });
}
