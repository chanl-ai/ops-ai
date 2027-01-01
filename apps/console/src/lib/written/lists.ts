/**
 * A list's levels. A list is stored flat, with how far in each item sits beside it. The page, its picture and its plain
 * words number it as the Word file does: each list from 1, each level again under every item above, 1 then a then i.
 */
import type { EditorState, Transaction } from '@tiptap/pm/state';

/** The deepest level a list item takes (lib/written/schema.ts). */
const DEEPEST = 5;

const letters = (n: number): string => (n > 26 ? letters(Math.floor((n - 1) / 26)) : '') + 'abcdefghijklmnopqrstuvwxyz'[(n - 1) % 26];
const ROMAN = [['m', 1000], ['cm', 900], ['d', 500], ['cd', 400], ['c', 100], ['xc', 90], ['l', 50], ['xl', 40], ['x', 10], ['ix', 9], ['v', 5], ['iv', 4], ['i', 1]] as const;
const roman = (n: number): string => ROMAN.reduce((out, [mark, value]) => ({ left: out.left % value, said: out.said + mark.repeat(Math.floor(out.left / value)) }), { left: n, said: '' }).said;
const NUMBERED = [String, letters, roman];

/** What stands before each item. */
export function markers(ordered: boolean, levels: number[]): string[] {
  const counts: number[] = [];
  return levels.map((level) => {
    if (!ordered) return '•';
    // Everything deeper starts again.
    counts.length = level + 1;
    counts[level] = (counts[level] ?? 0) + 1;
    return `${NUMBERED[level % NUMBERED.length](counts[level])}.`;
  });
}

/**
 * Tab (`by` 1) or Shift+Tab (-1) on the list items the selection is in. An item goes at most one level under the one
 * above. Null outside a list, and for Shift+Tab at the first level, which takes the item out of the list instead.
 */
export function indented(state: EditorState, by: -1 | 1): Transaction | null {
  const { from, to } = state.selection;
  const tr = state.tr;
  let found = false;
  let deeper = false;
  state.doc.descendants((list, pos) => {
    if (list.type.name !== 'orderedList' && list.type.name !== 'bulletList') return true;
    let above = -1;
    list.forEach((item, offset) => {
      const at = pos + 1 + offset;
      let level = (item.attrs.level as number | null) ?? 0;
      if (at < to && at + item.nodeSize > from) {
        found = true;
        deeper ||= level > 0;
        const next = Math.max(0, Math.min(level + by, by > 0 ? Math.max(level, Math.min(DEEPEST, above + 1)) : DEEPEST));
        if (next !== level) tr.setNodeAttribute(at, 'level', next);
        level = next;
      }
      above = level;
    });
    return false;
  });
  return found && (by > 0 || deeper) ? tr : null;
}

const NESTING = /<(\/?)(ul|ol|li)\b([^>]*)>/gi;

/** A list inside a list has no stored form, so it joins the outer one and each item says its level. */
function flattened(html: string): string {
  if ((html.match(/<(ul|ol)\b/gi)?.length ?? 0) < 2) return html;
  let depth = 0;
  // Whether the item last opened has not been closed yet.
  let open = false;
  return html.replace(NESTING, (tag, closing: string, name: string, attrs: string) => {
    if (name.toLowerCase() !== 'li') {
      depth += closing ? -1 : 1;
      const inner = closing ? depth > 0 : depth > 1;
      if (!inner) return tag;
      const ends = open ? '</li>' : '';
      open = false;
      return ends;
    }
    if (closing) {
      // The end of an item whose list has just been taken into the outer one is already written.
      const written = !open;
      open = false;
      return written ? '' : tag;
    }
    open = true;
    // An item that already says its level, from Word or from a copy of a document, keeps it.
    if (attrs.includes('data-level=')) return tag;
    const said = /aria-level=["']?(\d+)/i.exec(attrs);
    const level = Math.min(DEEPEST, Math.max(0, said ? Number(said[1]) - 1 : depth - 1));
    return `<li data-level="${level}"${attrs}>`;
  });
}

const WORD_ITEM = /<p\b[^>]*mso-list:\s*(l\d+)\s+level(\d+)[^>]*>([\s\S]*?)<\/p>\s*/gi;
const WORD_MARK = /<!(?:--)?\[if !supportLists\](?:--)?>([\s\S]*?)<!(?:--)?\[endif\](?:--)?>/i;

/** What a person reads in a piece of pasted HTML. The page it is read from runs and loads nothing. */
const wordsOf = (html: string): string => new DOMParser().parseFromString(html, 'text/html').body.textContent ?? '';

/** Word copies a list as paragraphs, with the number typed into each. */
function fromWord(html: string): string {
  const items = [...html.matchAll(WORD_ITEM)];
  if (!items.length) return html;
  let out = '';
  let end = 0;
  let open: { id: string; tag: string } | null = null;
  const close = () => {
    if (open) out += `</${open.tag}>`;
    open = null;
  };
  for (const [whole, id, level, body] of items) {
    const at = html.indexOf(whole, end);
    const between = html.slice(end, at);
    if (between.trim()) close();
    out += between;
    const mark = wordsOf(WORD_MARK.exec(body)?.[1] ?? '').trim();
    if (open && open.id !== id) close();
    if (!open) {
      open = { id, tag: /^\(?[\da-z]{1,4}[.)]/i.test(mark) ? 'ol' : 'ul' };
      out += `<${open.tag}>`;
    }
    out += `<li data-level="${Math.min(DEEPEST, Math.max(0, Number(level) - 1))}"><p>${body.replace(WORD_MARK, '')}</p></li>`;
    end = at + whole.length;
  }
  close();
  return out + html.slice(end);
}

/** Pasted HTML with each nested list made one list whose items say their level. */
export const flatLists = (html: string): string => flattened(fromWord(html));
