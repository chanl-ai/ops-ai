import type { ChatMessage, ToolCall } from '../types/chat.ts';
import type { WrittenKind } from '../types/written.ts';

/** A document, deck or sheet one reply made or changed, read from the reply's own calls. */
export interface WrittenInReply {
  /** Absent until the call that makes it has answered. */
  id?: string;
  title?: string;
  kind: WrittenKind;
  revision: number;
  /** The number people see. */
  version: number;
  /** This reply made it; otherwise it changed one that existed. */
  made: boolean;
  /** A call that writes it has not answered yet. */
  writing: boolean;
}

const KINDS: readonly unknown[] = ['document', 'deck', 'sheet'];
const answer = (c: ToolCall) => (c.output && typeof c.output === 'object' ? (c.output as Record<string, unknown>) : {});
const text = (v: unknown) => (typeof v === 'string' && v ? v : undefined);

/** Whether a call wrote, or is writing, an item. A refused one is an ordinary step, so its reason can be read. */
export function isWrite(c: ToolCall): boolean {
  if (c.name !== 'create_document' && c.name !== 'edit_document') return false;
  if (c.status === 'running') return c.name === 'create_document' || !!text(c.input.id);
  // Another app may have a tool of the same name: only ours answers an id with a revision.
  return c.status === 'success' && !!text(answer(c).id) && typeof answer(c).revision === 'number';
}

/** The items a reply wrote, each once, in the order it first wrote them. */
export function writtenIn(message: Pick<ChatMessage, 'toolCalls'>): WrittenInReply[] {
  const out: WrittenInReply[] = [];
  for (const c of message.toolCalls ?? []) {
    if (!isWrite(c)) continue;
    const said = answer(c);
    const id = text(said.id) ?? (c.name === 'edit_document' ? text(c.input.id) : undefined);
    const had = id ? out.find((w) => w.id === id) : undefined;
    const running = c.status === 'running';
    const revision = typeof said.revision === 'number' ? said.revision : 0;
    const version = typeof said.version === 'number' ? said.version : 0;
    const title = text(said.title) ?? text(c.input.title);
    if (had) Object.assign(had, { title: title ?? had.title, revision: Math.max(had.revision, revision), version: Math.max(had.version, version), writing: running });
    else out.push({ id, title, kind: ([said.kind, c.input.kind].find((k) => KINDS.includes(k)) as WrittenKind | undefined) ?? 'document', revision, version, made: c.name === 'create_document', writing: running });
  }
  return out;
}

/**
 * Whether the message at a place may be sent again. Regenerate or Retry on a reply that changed a document, and editing
 * a message above it, would replace that reply and apply its change a second time.
 */
export function resendable(messages: ChatMessage[]): (i: number) => boolean {
  const at = lastChangedAt(messages);
  return (i) => i > at;
}

/** Where the last reply that changed a document stands, or -1. */
export function lastChangedAt(messages: ChatMessage[]): number {
  return messages.reduce((at, m, i) => (m.role === 'assistant' && (m.documentChanged || writtenIn(m).some((w) => w.id && !w.writing)) ? i : at), -1);
}

/** What the chat's finished replies wrote, by the turn each save is recorded under. */
export function replyWrites(messages: ChatMessage[]): { turnId: string; documentId: string }[] {
  return messages.flatMap((m) => (m.role === 'assistant' && m.turnId ? writtenIn(m).flatMap((w) => (w.id && !w.writing ? [{ turnId: m.turnId!, documentId: w.id }] : [])) : []));
}

/** The most replies one read of "what did they change" takes (GET /v1/files/written/turns). */
export const MOST_TURNS = 50;

/** The replies to ask about, each once, in as many reads as the route needs. */
export function turnGroups(writes: { turnId: string }[]): string[][] {
  const ids = [...new Set(writes.map((w) => w.turnId))];
  return Array.from({ length: Math.ceil(ids.length / MOST_TURNS) }, (_, i) => ids.slice(i * MOST_TURNS, (i + 1) * MOST_TURNS));
}

/** One of the chat's items, as its tab shows it. */
export interface ItemInChat {
  id: string;
  /** Absent while the chat has not heard its name: one opened from the Library and not changed since. */
  title?: string;
  /** The highest revision the chat has heard of, 0 when none; an open copy older than that reads again. */
  revision: number;
  writing: boolean;
}

/** The chat's items in the order it met them: what it answered with (`known`), then what its replies wrote since, then the open one. */
export function itemsIn(messages: ChatMessage[], known?: string[] | null, openId?: string | null): ItemInChat[] {
  const out = new Map<string, ItemInChat>();
  const add = (id: string) => out.get(id) ?? out.set(id, { id, revision: 0, writing: false }).get(id)!;
  known?.forEach(add);
  for (const m of messages)
    for (const w of m.role === 'assistant' ? writtenIn(m) : []) {
      if (!w.id) continue;
      const item = add(w.id);
      Object.assign(item, { title: w.title ?? item.title, revision: Math.max(item.revision, w.revision), writing: w.writing });
    }
  if (openId) add(openId);
  return [...out.values()];
}

/**
 * The document a chat offers to open: the newest it lists, or, before it lists any, the one the message just sent was
 * written about. A phone's address drops `?document`, so without this there is no way back while the first reply runs.
 */
export function documentToOpen(known: string[] | null | undefined, messages: Pick<ChatMessage, 'role' | 'openDocument'>[]): string | undefined {
  return known?.at(-1) ?? messages.findLast((m) => m.openDocument)?.openDocument;
}

/**
 * A reply that tried to change a document and saved nothing, whatever its words say. A write still running or waiting
 * for approval may yet save, and one made again after failing did.
 */
export function savedNothing({ toolCalls, documentChanged }: Pick<ChatMessage, 'toolCalls' | 'documentChanged'>): boolean {
  const writes = (toolCalls ?? []).filter((c) => c.writesDocument);
  return !documentChanged && writes.length > 0 && writes.every((c) => c.status === 'failed');
}

const HELD_TO_CHOICE ={ outside_choice: 'Only the chosen part could change.', chosen_part_gone: 'The part you chose is no longer in the document.' };

/** Why a reply about a chosen part left the document alone, in words; undefined when it gave no reason. */
export function unchangedWhy(reason: ChatMessage['documentUnchangedReason']): string | undefined {
  return reason ? HELD_TO_CHOICE[reason] : undefined;
}
