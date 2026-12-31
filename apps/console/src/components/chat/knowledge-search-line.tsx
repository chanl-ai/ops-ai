'use client';

import { FileText } from 'lucide-react';

import { ChatButton } from '@/components/shared/chat-button';
import { useCan } from '@/hooks/me-queries';
import { type KnowledgeSearch, searchedLine } from '@/lib/knowledge-search';

import type { OpenDocument } from './citation-popover';
import { FinishedLine } from './finished-line';

/**
 * A search the assistant made: which knowledge bases, and the documents found, each opening at its passage. Only a
 * reader who may view knowledge is told their names, as with a source under a reply; undefined while that loads.
 * `listed`: the line above it was already opened, so the documents show at once.
 */
export function KnowledgeSearchLine({ search, listed, onOpenDocument }: { search: KnowledgeSearch; listed?: boolean; onOpenDocument: OpenDocument }) {
  const named = useCan('knowledge', 'view') === true;
  const line = searchedLine([search], named);
  const documents = named && search.documents.length > 0 && (
    <ul className="flex flex-wrap gap-1.5" data-testid="searched-documents">
      {search.documents.map((d) => (
        <li key={d.documentId} className="max-w-full">
          <ChatButton
            variant="outline"
            className="h-auto min-h-7 max-w-full py-1 text-left font-normal whitespace-normal"
            aria-label={`Open ${d.title}`}
            onClick={() => onOpenDocument(d.documentId, d.page, d.pieceNumber ? { number: d.pieceNumber, version: d.version } : undefined)}
            data-testid="searched-document"
          >
            <FileText aria-hidden />
            <span className="min-w-0 [overflow-wrap:anywhere]">{d.title}</span>
          </ChatButton>
        </li>
      ))}
    </ul>
  );
  if (!listed)
    return (
      <FinishedLine small line={line} testId="searched-knowledge">
        {documents || undefined}
      </FinishedLine>
    );
  return (
    <div className="flex flex-col gap-1.5">
      <p className="text-xs text-muted-foreground" data-testid="searched-knowledge">
        {line}
      </p>
      {documents}
    </div>
  );
}
