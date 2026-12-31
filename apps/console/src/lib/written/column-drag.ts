/** Dragging the gap between two columns sets their widths. A guide follows the pointer and one change is made on release. */
import { Plugin } from '@tiptap/pm/state';
import type { EditorView } from '@tiptap/pm/view';

import { resized } from './commands.ts';

/** The gap under the pointer: the columns' box and the number of the column left of it. Null elsewhere. */
function gapUnder(view: EditorView, event: MouseEvent): { box: HTMLElement; gap: number; right: number } | null {
  const target = event.target as HTMLElement;
  // A button that reaches into the gap, such as a picture's corner, takes its own press and keeps its own cursor.
  const box = view.editable && !target.closest?.('button') ? target.closest?.<HTMLElement>('[data-columns] > [data-sheet-box]') : null;
  if (!box) return null;
  const rects = [...box.querySelectorAll(':scope > [data-column]')].map((column) => column.getBoundingClientRect());
  // Columns one under another have no gap to drag.
  const gap = rects.findIndex((r, i) => i + 1 < rects.length && rects[i + 1].left > r.left && event.clientX > r.right && event.clientX < rects[i + 1].left);
  return gap < 0 ? null : { box, gap, right: rects[gap].right };
}

/** Whether the columns at the cursor stand one under another, where their widths show nowhere on this screen. */
export function stacked(view: EditorView): boolean {
  const { $from } = view.state.selection;
  const at = $from.depth && $from.node(1).type.name === 'columns' ? view.nodeDOM($from.before(1)) : null;
  const [first, second] = (at as HTMLElement | null)?.querySelectorAll<HTMLElement>('[data-column]') ?? [];
  return !!second && second.getBoundingClientRect().top >= first.getBoundingClientRect().bottom;
}

/** The part of the window the text scrolls in. */
function seen(dom: HTMLElement): { top: number; bottom: number } {
  for (let at = dom.parentElement; at; at = at.parentElement) {
    if (/auto|scroll/.test(getComputedStyle(at).overflowY) && at.scrollHeight > at.clientHeight) {
      const { top, bottom } = at.getBoundingClientRect();
      // A page's own header stays stuck over the top of what scrolls under it.
      return { top: Math.max(top, at.querySelector('.sticky.top-0')?.getBoundingClientRect().bottom ?? top), bottom };
    }
  }
  return { top: 0, bottom: window.innerHeight };
}

function drag(view: EditorView, { box, gap, right }: NonNullable<ReturnType<typeof gapUnder>>, from: number, pressedAt: number, mouse: boolean): void {
  const pos = view.posAtDOM(box, 0) - 1;
  const node = view.state.doc.nodeAt(pos);
  if (node?.type.name !== 'columns') return;
  const widths = node.attrs.widths as number[];
  const rect = box.getBoundingClientRect();
  const { width } = rect;
  const room = seen(view.dom);
  // A row longer than the screen is guided only where it can be seen.
  const top = Math.max(rect.top, room.top, 0);
  const height = Math.min(rect.bottom, room.bottom, window.innerHeight) - top;
  const guide = document.body.appendChild(document.createElement('div'));
  guide.className = 'pointer-events-none fixed z-50 w-0.5 bg-primary';
  guide.dataset.testid = 'column-guide';
  const label = guide.appendChild(document.createElement('span'));
  label.className = 'absolute left-1/2 -translate-x-1/2 rounded-md bg-primary px-2 py-0.5 text-xs whitespace-nowrap text-primary-foreground tabular-nums';
  let next = widths;
  const show = (x: number, y: number) => {
    next = resized(widths, gap, ((x - from) / width) * 100);
    // The shares stay beside the pointer, never above what can be seen.
    label.style.top = `${Math.max(y - 36, room.top + 4) - top}px`;
    Object.assign(guide.style, { top: `${top}px`, height: `${height}px`, left: `${right + ((next[gap] - widths[gap]) / 100) * width}px` });
    label.textContent = `${next[gap]}% · ${next[gap + 1]}%`;
  };
  const stop = new AbortController();
  const done = (keep: boolean) => {
    stop.abort();
    guide.remove();
    const now = view.state.doc.nodeAt(pos);
    // The page may have changed under the drag; then nothing is set.
    if (!keep || now !== node || next.every((w, i) => w === widths[i])) return;
    view.dispatch(view.state.tr.setNodeMarkup(pos, null, { ...node.attrs, widths: next }));
    // A mouse takes the keyboard to the text it changed, so that Undo straight after reaches it; a finger would get a keyboard over the page.
    if (mouse) view.focus();
  };
  show(from, pressedAt);
  const { signal } = stop;
  window.addEventListener('pointermove', (e) => show(e.clientX, e.clientY), { signal });
  window.addEventListener('pointerup', () => done(true), { signal });
  window.addEventListener('pointercancel', () => done(false), { signal });
  window.addEventListener('keydown', (e) => e.key === 'Escape' && done(false), { signal });
}

export const columnDrag = () =>
  new Plugin({
    props: {
      handleDOMEvents: {
        mousemove: (view, event) => {
          view.dom.toggleAttribute('data-gap', !!gapUnder(view, event));
          return false;
        },
        pointerdown: (view, event) => {
          const at = event.button === 0 ? gapUnder(view, event) : null;
          if (!at) return false;
          event.preventDefault();
          drag(view, at, event.clientX, event.clientY, event.pointerType === 'mouse');
          return true;
        },
      },
    },
  });
