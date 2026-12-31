/** Asking the agent to change the part of a document the cursor is in or the selection covers. */
import type { Editor } from '@tiptap/core';
import { TextSelection } from '@tiptap/pm/state';

import type { SendInput } from '../types/chat.ts';
import { eachBlock } from './walk.ts';

/** A message left for a chat: about a part of a document, or asking for a new one (no `openDocument`). */
export type DocumentAsk = Pick<SendInput, 'content' | 'selection'> & { openDocument?: string };

/** The most pieces and characters of chosen text one message names (SendInput.selection); past them it is about the whole document. */
const MOST_PIECES = 200;
const MOST_WORDS = 4_000;
const QUOTED = 90;

export function askAbout({ state: { doc, selection } }: Editor, openDocument: string, request: string): DocumentAsk {
  const { from, to } = selection;
  const chosen: { key: string; text: string }[] = [];
  let after: { key: string; text: string } | undefined;
  // In columns it is the part that is asked about, so the columns block itself is passed over.
  eachBlock(doc, (node, pos) => {
    if (node.type.name === 'columns') return;
    // An empty line is not stored, so the agent knows it only by the piece above it.
    if (node.isTextblock && !node.content.size) return;
    const block = { key: node.attrs.key as string, text: node.textContent };
    if (pos < to && pos + node.nodeSize > from) chosen.push(block);
    else if (pos < from) after = block;
  });
  const all = chosen.map((b) => b.text).join(' ');
  const words = selection instanceof TextSelection && !selection.empty ? doc.textBetween(from, to, ' ').trim() : '';
  const some = words && words.length < all.trim().length && words.length <= MOST_WORDS ? words : undefined;
  const quote = (some ?? (chosen.length ? all : (after?.text ?? ''))).trim();
  const quoted = quote ? `\n${chosen.length ? '' : 'After: '}“${quote.length > QUOTED ? `${quote.slice(0, QUOTED).trimEnd()}…` : quote}”` : '';
  const place = chosen.length ? { pieces: chosen.map((b) => b.key), words: some } : after && { after: after.key };
  return { openDocument, content: `${request}${quoted}`, selection: chosen.length > MOST_PIECES ? undefined : place };
}

/** An ask made on the Library's page, taken once by the chat it opens: a chat's id, or `new`. */
let waiting: { chat: string; ask: DocumentAsk } | null = null;
export const leaveAsk = (chat: string, ask: DocumentAsk) => void (waiting = { chat, ask });
export function takeAsk(chat: string): DocumentAsk | null {
  const ask = waiting?.chat === chat ? waiting.ask : null;
  waiting = null;
  return ask;
}
