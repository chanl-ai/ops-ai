/** Marks each block the service refused to store, with why, while its words are only on the page. */
import { Plugin, PluginKey } from '@tiptap/pm/state';
import { Decoration, DecorationSet } from '@tiptap/pm/view';

import { eachBlock } from './walk.ts';

export interface Refused {
  key: string;
  why: string;
}

export const refusedKey = new PluginKey<Refused[]>('refusedBlocks');

export const refusedBlocks = () =>
  new Plugin<Refused[]>({
    key: refusedKey,
    state: { init: () => [], apply: (tr, held) => (tr.getMeta(refusedKey) as Refused[] | undefined) ?? held },
    props: {
      decorations(state) {
        const why = new Map(refusedKey.getState(state)?.map((r) => [r.key, r.why]));
        const marks: Decoration[] = [];
        if (why.size)
          eachBlock(state.doc, (node, pos) => {
            const said = why.get(node.attrs.key as string);
            if (said !== undefined) marks.push(Decoration.node(pos, pos + node.nodeSize, { 'data-refused': said }));
          });
        return DecorationSet.create(state.doc, marks);
      },
    },
  });
