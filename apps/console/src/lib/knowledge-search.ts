// A finished search the assistant made of the team's knowledge (tools-service knowledge_tools.py), read from its call.
import type { Citation, ToolCall } from './types/chat.ts';

export interface KnowledgeSearch {
  /** The knowledge bases the passages came from; none when nothing was found, since the answer then names none. */
  bases: string[];
  /** Each document found, once, at its best passage. */
  documents: Pick<Citation, 'documentId' | 'title' | 'page' | 'pieceNumber' | 'version'>[];
}

type Passage = { itemId?: string; title?: string; page?: number | null; pieceNumber?: number | null; version?: string; knowledgeBase?: string };

export function knowledgeSearch(call: Pick<ToolCall, 'name' | 'status' | 'output'>): KnowledgeSearch | undefined {
  const passages = (call.output as { passages?: Passage[] } | null | undefined)?.passages;
  if (call.name !== 'search_knowledge' || call.status !== 'success' || !Array.isArray(passages)) return undefined;
  const documents = new Map<string, KnowledgeSearch['documents'][number]>();
  for (const p of passages) {
    if (p.itemId && p.title && !documents.has(p.itemId)) {
      documents.set(p.itemId, { documentId: p.itemId, title: p.title, page: p.page ?? undefined, pieceNumber: p.pieceNumber ?? undefined, version: p.version ?? '' });
    }
  }
  return { bases: [...new Set(passages.flatMap((p) => p.knowledgeBase ?? []))], documents: [...documents.values()] };
}

/** What was searched, in words. `named`: the reader may see which knowledge bases there are. */
export function searchedLine(searches: KnowledgeSearch[], named: boolean): string {
  const bases = named ? [...new Set(searches.flatMap((s) => s.bases))] : [];
  const found = searches.some((s) => s.documents.length > 0);
  return `Searched ${bases.join(', ') || 'the knowledge'}${found ? '' : ', nothing found'}`;
}
