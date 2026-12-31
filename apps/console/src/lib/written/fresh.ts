/**
 * Marks the blocks a newer version from elsewhere changed: tinted for a moment, and labelled until the person types in
 * one, sends the next message or leaves the page. The first is brought into view unless the person is in the sheet. The
 * marks are on the page only: never stored, and no step to undo.
 */
import { Extension } from '@tiptap/core';
import type { Node } from '@tiptap/pm/model';
import { Plugin, PluginKey, type EditorState, type Transaction } from '@tiptap/pm/state';
import { Decoration, DecorationSet, type EditorView } from '@tiptap/pm/view';

import type { ZoneName } from './zones.ts';

/** The headers and footers marked, each with when it arrived. They are drawn outside the text (pages.ts `band`). */
export type ZoneMarks = Partial<Record<ZoneName, number>>;

interface Marks {
  set: DecorationSet;
  zones: ZoneMarks;
  /** Goes up each time something arrives that changes a block, a header or a footer. */
  arrival: number;
}

type Meta = 'forget' | 'fade' | { arrived: ZoneName[] } | { typed: ZoneName[] };

const KEY = new PluginKey<Marks>('fresh');
/** In, held and out, as the animation in globals.css has it. */
export const TINT_MS = 3_600;
/** Long enough for a header or footer, which is drawn after the text, to be on the page. */
const DRAWN_MS = 150;

const byKey = (doc: Node) => {
  const found = new Map<unknown, Node>();
  doc.forEach((n) => n.attrs.key != null && found.set(n.attrs.key, n));
  return found;
};

/** Which blocks are marked, and whether each is still tinted. */
const held = (marks: Marks, doc: Node) => new Map(marks.set.find().map((d) => [doc.nodeAt(d.from)?.attrs.key, d.spec.tinted as boolean]));

function marked(doc: Node, keys: Map<unknown, boolean>): DecorationSet {
  const marks: Decoration[] = [];
  doc.forEach((n, pos) => {
    const tinted = keys.get(n.attrs.key);
    if (tinted !== undefined) marks.push(Decoration.node(pos, pos + n.nodeSize, { 'data-changed': '', ...(tinted && { class: 'written-tint' }) }, { tinted }));
  });
  return DecorationSet.create(doc, marks);
}

export function freshPlugin() {
  return new Plugin<Marks>({
    key: KEY,
    state: {
      init: () => ({ set: DecorationSet.empty, zones: {}, arrival: 0 }),
      apply: (tr, was, before) => {
        const meta = tr.getMeta(KEY) as Meta | undefined;
        if (meta === 'forget') return { ...was, set: DecorationSet.empty, zones: {} };
        if (meta === 'fade') return { ...was, set: marked(tr.doc, new Map([...held(was, before.doc).keys()].map((k) => [k, false]))) };
        if (meta && 'arrived' in meta) return { ...was, zones: { ...was.zones, ...Object.fromEntries(meta.arrived.map((name) => [name, Date.now()])) }, arrival: was.arrival + 1 };
        if (meta && 'typed' in meta) return { ...was, zones: Object.fromEntries(Object.entries(was.zones).filter(([name]) => !meta.typed.includes(name as ZoneName))) };
        if (!tr.docChanged) return was;
        const elsewhere = !!tr.getMeta('fromElsewhere');
        if (!elsewhere && was.set === DecorationSet.empty) return was;
        const marks = held(was, before.doc);
        const had = byKey(before.doc);
        if (!elsewhere) {
          // A block the person changed is theirs to read; the others keep their mark.
          const now = byKey(tr.doc);
          for (const key of marks.keys()) if (now.get(key) !== had.get(key)) marks.delete(key);
          return { ...was, set: marked(tr.doc, marks) };
        }
        let arrived = false;
        for (const [key, node] of byKey(tr.doc)) {
          if (had.get(key)?.eq(node)) continue;
          marks.set(key, true);
          arrived = true;
        }
        return { ...was, set: marked(tr.doc, marks), arrival: was.arrival + (arrived ? 1 : 0) };
      },
    },
    props: { decorations: (state) => KEY.getState(state)!.set },
    view: () => {
      let timer: ReturnType<typeof setTimeout> | undefined;
      let drawn: ReturnType<typeof setTimeout> | undefined;
      const stop = () => (clearTimeout(timer), clearTimeout(drawn));
      return {
        update: (view, before) => {
          if (KEY.getState(view.state)!.arrival === KEY.getState(before)!.arrival) return;
          stop();
          timer = setTimeout(() => {
            if (!view.isDestroyed) view.dispatch(view.state.tr.setMeta(KEY, 'fade').setMeta('addToHistory', false));
          }, TINT_MS);
          drawn = setTimeout(() => {
            if (view.isDestroyed || inSheet(view)) return;
            const parts = tintedIn(view.dom);
            // The text before a header or footer, which repeats down the sheets.
            const first = parts.find((p) => !p.hasAttribute('data-zone')) ?? parts[0];
            if (first) showChanged(first);
          }, DRAWN_MS);
        },
        destroy: stop,
      };
    },
  });
}

/** In the text, a header or footer, or a box opened from them: the view is not moved under the person. */
const inSheet = (view: EditorView) => view.hasFocus() || !!document.activeElement?.closest('[data-testid="document"], [role="dialog"]');

/** What is tinted on the sheet: in the text, and the headers and footers around it that can be seen. */
export const tintedIn = (text: Element) => [...(text.closest('[data-testid="document"]') ?? text).querySelectorAll<HTMLElement>('.written-tint')].filter((p) => p.style.visibility !== 'hidden');

/** A part taller than half the window is shown from its top, where its label is; a shorter one in the middle. */
export function showChanged(el: Element) {
  const block = el.getBoundingClientRect().height > window.innerHeight / 2 ? 'start' : 'center';
  el.scrollIntoView({ block, behavior: window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth' });
}

export const hasChanged = (state: EditorState) => KEY.getState(state)!.set.find().length > 0 || Object.keys(KEY.getState(state)!.zones).length > 0;
export const zoneMarksOf = (state: EditorState): ZoneMarks => KEY.getState(state)?.zones ?? {};
/** Headers and footers the service now gives differently (zones.ts `changedZones`). */
export const zonesArrived = (tr: Transaction, names: ZoneName[]) => tr.setMeta(KEY, { arrived: names } satisfies Meta).setMeta('addToHistory', false);
export const zonesTyped = (tr: Transaction, names: ZoneName[]) => tr.setMeta(KEY, { typed: names } satisfies Meta).setMeta('addToHistory', false);
export const arrivalOf = (state: EditorState) => KEY.getState(state)!.arrival;
export const forgetChanged = (tr: Transaction) => tr.setMeta(KEY, 'forget').setMeta('addToHistory', false);

export const Fresh = Extension.create({ name: 'fresh', addProseMirrorPlugins: () => [freshPlugin()] });
