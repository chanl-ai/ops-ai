/**
 * Draws each `{name}` in the editor as its value, or as its mark. The words stay `{name}`: only the drawing changes, so
 * nothing is saved or undone when a value arrives.
 */
import type { NodeViewRenderer } from '@tiptap/core';
import type { Node } from '@tiptap/pm/model';
import { Plugin, PluginKey } from '@tiptap/pm/state';
import { Decoration, DecorationSet, type EditorView } from '@tiptap/pm/view';
import { NO_FACTS, shownFact, type Facts } from './facts.ts';

interface Held {
  facts: Facts;
  drawn: DecorationSet;
}

const key = new PluginKey<Held>('facts');

const decorate = (doc: Node, facts: Facts): Held => {
  const all: Decoration[] = [];
  doc.descendants((node, pos) => {
    if (node.type.name === 'field') all.push(Decoration.node(pos, pos + node.nodeSize, {}, shownFact(node.attrs.name as string, facts)));
  });
  return { facts, drawn: DecorationSet.create(doc, all) };
};

export const factsPlugin = () =>
  new Plugin<Held>({
    key,
    state: {
      init: (_, state) => decorate(state.doc, NO_FACTS),
      apply: (tr, held) => {
        const facts = tr.getMeta(key) as Facts | undefined;
        return facts || tr.docChanged ? decorate(tr.doc, facts ?? held.facts) : held;
      },
    },
    props: { decorations: (state) => key.getState(state)!.drawn },
  });

export const showFacts = (view: EditorView, facts: Facts) => view.dispatch(view.state.tr.setMeta(key, facts).setMeta('addToHistory', false));

export const factView: NodeViewRenderer = ({ node, decorations }) => {
  const dom = document.createElement('span');
  dom.dataset.field = node.attrs.name as string;
  const draw = (all: readonly Decoration[]) => {
    const shown = all.find((d) => 'missing' in d.spec)?.spec as ReturnType<typeof shownFact> | undefined;
    const { text, label, missing } = shown ?? shownFact(node.attrs.name as string, NO_FACTS);
    dom.title = missing ? `${label}: no value yet` : label;
    dom.toggleAttribute('data-missing', missing);
    // `mark` is the browser's own yellow, which is the highlight Word uses.
    const words = document.createElement(missing ? 'mark' : 'span');
    words.textContent = text;
    dom.replaceChildren(words);
  };
  draw(decorations);
  return {
    dom,
    update: (next, all) => {
      if (next.type !== node.type || next.attrs.name !== node.attrs.name) return false;
      draw(all);
      return true;
    },
    ignoreMutation: () => true,
  };
};
