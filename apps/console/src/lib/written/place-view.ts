/**
 * Draws every place not filled in with the browser's own yellow, as a named value with nothing in it is drawn. Only the
 * drawing: the words and what is saved stay as they are, and the yellow goes as the words are written over.
 */
import { Plugin, PluginKey } from '@tiptap/pm/state';
import type { Node } from '@tiptap/pm/model';
import { Decoration, DecorationSet } from '@tiptap/pm/view';

import { placeRanges } from './go-to.ts';

const key = new PluginKey<DecorationSet>('places');

export const markedPlaces = (doc: Node) => DecorationSet.create(doc, placeRanges(doc).map(({ from, to }) => Decoration.inline(from, to, { nodeName: 'mark' })));

export const placesPlugin = () =>
  new Plugin<DecorationSet>({
    key,
    state: {
      init: (_, state) => markedPlaces(state.doc),
      apply: (tr, drawn) => (tr.docChanged ? markedPlaces(tr.doc) : drawn),
    },
    props: { decorations: (state) => key.getState(state) },
  });
