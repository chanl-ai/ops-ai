/**
 * A pasted or dropped picture while it uploads. Its place is drawn only, never part of the document, so typing is saved
 * as ever and nothing half made is stored. The place moves with what is typed around it.
 */
import { Extension } from '@tiptap/core';
import type { Node as PmNode } from '@tiptap/pm/model';
import { Plugin, PluginKey, type EditorState, type Transaction } from '@tiptap/pm/state';
import { Decoration, DecorationSet } from '@tiptap/pm/view';

interface Place {
  id: string;
  pos: number;
  /** The upload failed: nothing is drawn, and the place is kept for another try. */
  failed: boolean;
}

type Meta = { add: Place[] } | { id: string; failed: boolean } | { drop: string; /** Where the places that stood where this picture went stand now. */ moves?: { id: string; pos: number }[] };

const key = new PluginKey<Place[]>('incoming');

export const holdPlaces = (tr: Transaction, ids: string[], pos: number) => tr.setMeta(key, { add: ids.map((id) => ({ id, pos, failed: false })) } satisfies Meta).setMeta('addToHistory', false);
export const markPlace = (tr: Transaction, id: string, failed: boolean) => tr.setMeta(key, { id, failed } satisfies Meta).setMeta('addToHistory', false);
export const dropPlace = (tr: Transaction, id: string) => tr.setMeta(key, { drop: id } satisfies Meta).setMeta('addToHistory', false);

/** Between two parts: after the one the place is in, or over an empty paragraph, which stays under the picture. */
function between(doc: PmNode, pos: number): number {
  const at = doc.resolve(Math.min(pos, doc.content.size));
  if (!at.depth) return at.pos;
  // In columns a picture stays in the column it was dropped in.
  const depth = at.depth > 2 && at.node(2).type.name === 'column' ? 3 : 1;
  const block = at.node(depth);
  return block.isTextblock && !block.content.size ? at.before(depth) : at.after(depth);
}

/** The picture put where its place is now, as one step to undo. Null once the place is gone. */
export function putPicture(state: EditorState, id: string, attrs: { fileId: string; alt: string }): Transaction | null {
  const place = key.getState(state)?.find((p) => p.id === id);
  if (!place) return null;
  const at = between(state.doc, place.pos);
  const picture = state.schema.nodes.picture.create(attrs);
  const tr = state.tr.insert(at, picture);
  const end = at + picture.nodeSize;
  // The person has somewhere to go on typing.
  if (!tr.doc.nodeAt(end)) tr.insert(end, state.schema.nodes.paragraph.create());
  // Uploads end in any order: one dropped before this picture stays over it, one dropped after goes under.
  const places = key.getState(state)!;
  const own = places.indexOf(place);
  const moves = places.flatMap((p, i) => (i !== own && between(state.doc, p.pos) === at ? [{ id: p.id, pos: i < own ? at : end }] : []));
  return tr.setMeta(key, { drop: id, moves } satisfies Meta);
}

export function incomingPlugin() {
  return new Plugin<Place[]>({
    key,
    state: {
      init: () => [],
      apply: (tr, places) => {
        const meta = tr.getMeta(key) as Meta | undefined;
        // A place stays behind a picture put in at it, so several dropped together keep their order.
        let next = tr.docChanged ? places.map((p) => ({ ...p, pos: tr.mapping.map(p.pos, 1) })) : places;
        if (!meta) return next;
        if ('add' in meta) next = [...next, ...meta.add];
        else if ('drop' in meta) next = next.filter((p) => p.id !== meta.drop).map((p) => ({ ...p, pos: meta.moves?.find((m) => m.id === p.id)?.pos ?? p.pos }));
        else next = next.map((p) => (p.id === meta.id ? { ...p, failed: meta.failed } : p));
        return next;
      },
    },
    props: {
      decorations: (state) =>
        DecorationSet.create(
          state.doc,
          key
            .getState(state)!
            .filter((p) => !p.failed)
            .map((p) =>
              Decoration.widget(
                between(state.doc, p.pos),
                () => {
                  const box = document.createElement('div');
                  box.className = 'my-3 animate-pulse rounded-md border border-dashed p-4 text-center text-sm text-muted-foreground select-none';
                  box.setAttribute('role', 'status');
                  box.dataset.testid = 'document-picture-adding';
                  box.textContent = 'Adding picture…';
                  return box;
                },
                { key: `incoming-${p.id}`, side: -1, ignoreSelection: true },
              ),
            ),
        ),
    },
  });
}

export const IncomingPictures = Extension.create({ name: 'incomingPictures', addProseMirrorPlugins: () => [incomingPlugin()] });

/**
 * The picture files a paste or a drop brings. Word and Excel put a picture of what was copied beside its text: with
 * text there, the text is what was meant. Files are read from the clipboard itself, so no address is ever fetched.
 */
export function picturesIn(files: ArrayLike<File>, text = ''): File[] {
  return text.trim() ? [] : Array.from(files).filter((file) => file.type.startsWith('image/'));
}
