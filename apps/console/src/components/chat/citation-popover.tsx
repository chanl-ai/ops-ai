'use client';

import Link from 'next/link';
import { ExternalLink, FileText, ListTree } from 'lucide-react';

import { ChatButton, chatQuiet } from '@/components/shared/chat-button';
import { CitationFlags } from '@/components/knowledge/citation-flags';
import { Badge } from '@/components/ui/badge';
import { HoverPopover } from '@/components/shared/hover-popover';
import type { Citation, CitedPiece } from '@/lib/types/chat';
import { cn } from '@/lib/utils';

/** A passage from a file attached in the conversation opens that file in Files, at the cited page; a knowledge passage opens its item. */
const fileHref = (c: Citation) => (c.fileId ? `/data/files/${encodeURIComponent(c.fileId)}${c.page ? `?page=${c.page}` : ''}` : undefined);

const flagWords = (c: Citation) => [c.stale && 'stale', c.connectionRevoked && 'connection revoked'].filter(Boolean).join(', ');

/** Where a citation's document opens: the cited piece when the citation names one, else the cited page. */
export type OpenDocument = (documentId: string, page?: number, piece?: CitedPiece) => void;

const citedPiece = (c: Citation): CitedPiece | undefined => (c.pieceNumber ? { number: c.pieceNumber, version: c.version } : undefined);

/** The document route refuses a reader without knowledge.view, so the citation offers a way to it only when the
 *  server said this reader may open it; an unset value (a frame that was not stamped) offers none. */
const opensDocument = (c: Citation) => c.mayOpenDocument === true;

/** `onOpenDocument` gets the cited page and piece too, so the document opens where the passage is. */
export function CitationPopover({ citation, onOpenDocument, onOpenTrace }: { citation: Citation; onOpenDocument: OpenDocument; onOpenTrace?: () => void }) {
  const location = [citation.section, citation.page ? `p.${citation.page}` : undefined, citation.pieceNumber ? `chunk ${citation.pieceNumber}` : undefined, citation.version].filter(Boolean).join(' · ');
  return (
    <HoverPopover
      className="w-80 space-y-3 p-3"
      trigger={
        <button
          type="button"
          className={cn(
            'mx-0.5 inline-flex h-4 min-w-4 -translate-y-0.5 items-center justify-center rounded bg-primary/10 px-1 align-middle text-xs font-semibold tabular-nums text-primary hover:bg-primary/20',
            citation.connectionRevoked ? 'ring-1 ring-destructive/50' : citation.stale && 'ring-1 ring-warning',
          )}
          aria-label={`Citation ${citation.n}: ${citation.title}${flagWords(citation) ? ` (${flagWords(citation)})` : ''}`}
        >
          {citation.n}
        </button>
      }
    >
      <div className="flex items-start gap-2">
        <FileText className="mt-0.5 size-4 shrink-0 text-muted-foreground" />
        <div className="min-w-0">
          <p className="text-sm font-medium wrap-anywhere">{citation.title}</p>
          <p className="text-xs text-muted-foreground" data-testid="citation-location">{location}</p>
          <CitationFlags citation={citation} className="mt-1" />
        </div>
      </div>
      <blockquote className="border-l-2 pl-3 text-xs text-muted-foreground">{citation.snippet}</blockquote>
      {citation.precedenceNote && <p className="text-xs text-muted-foreground">{citation.precedenceNote}</p>}
      <div className="flex flex-wrap gap-2">
        {fileHref(citation) ? (
          <ChatButton asChild variant="outline">
            <Link href={fileHref(citation)!}>Open in Files</Link>
          </ChatButton>
        ) : opensDocument(citation) ? (
          <ChatButton variant="outline" onClick={() => onOpenDocument(citation.documentId, citation.page, citedPiece(citation))}>
            {citation.pieceNumber ? `Open at chunk ${citation.pieceNumber}` : citation.page ? `Open at p.${citation.page}` : 'Open document'}
          </ChatButton>
        ) : null}
        {onOpenTrace && (
          <ChatButton variant="outline" onClick={onOpenTrace}>
            <ListTree className="size-3" /> How it was found
          </ChatButton>
        )}
        {citation.url && (
          <ChatButton asChild variant="outline">
            <a href={citation.url} target="_blank" rel="noreferrer">
              Open at source <ExternalLink className="size-3" />
            </a>
          </ChatButton>
        )}
      </div>
    </HoverPopover>
  );
}

// A long title wraps inside its pill: the name is what tells one source from another.
const SOURCE = 'h-auto min-h-7 max-w-full shrink rounded-2xl py-1 text-left font-normal whitespace-normal';

/** The documents an answer cites, listed under it so they can be opened without hunting for the markers. */
export function SourcesList({ citations, onOpenDocument }: { citations: Citation[]; onOpenDocument: OpenDocument }) {
  const seen = new Set<string>();
  const docs = citations.filter((c) => (seen.has(c.documentId) ? false : (seen.add(c.documentId), true)));
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <span className="text-xs text-muted-foreground">Sources</span>
      {docs.map((c) => {
        const label = `Open ${c.title}${flagWords(c) ? ` (${flagWords(c)})` : ''}`;
        const chip = (
          <>
            <span className="tabular-nums text-primary">{c.n}</span>
            <span className="min-w-0 wrap-anywhere">{c.title}</span>
            <CitationFlags citation={c} />
          </>
        );
        const href = fileHref(c);
        return href ? (
          <ChatButton key={c.documentId} asChild variant="outline" className={cn(SOURCE, chatQuiet)}>
            <Link href={href} aria-label={label}>
              {chip}
            </Link>
          </ChatButton>
        ) : opensDocument(c) ? (
          <ChatButton key={c.documentId} variant="outline" className={cn(SOURCE, chatQuiet)} aria-label={label} onClick={() => onOpenDocument(c.documentId, c.page, citedPiece(c))}>
            {chip}
          </ChatButton>
        ) : (
          <Badge key={c.documentId} variant="outline" className={cn(SOURCE, 'gap-1 px-2.5 text-xs text-muted-foreground')}>
            {chip}
          </Badge>
        );
      })}
    </div>
  );
}
