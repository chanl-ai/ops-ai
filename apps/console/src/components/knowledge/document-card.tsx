'use client';

import { Sparkles } from 'lucide-react';
import Link from 'next/link';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { QueryError } from '@/components/shared/query-states';
import { Skeleton } from '@/components/ui/skeleton';
import { cardState } from './document-card-state';
import { useItemCard } from '@/hooks/knowledge-queries';

/** What the document is, written by a model from the document itself: type, author, date, a summary, and the claims it
 *  makes, each opening the page that states it. Says why when a card was asked for and is not there (steps not approved,
 *  nothing written yet), with a link where the source's settings change that; a source with cards off shows nothing. */
export function DocumentCard({ itemId, sourceId, onOpen }: { itemId: string; sourceId: string; onOpen: (claim: { page: number | null; quote: string }) => void }) {
  const card = useItemCard(itemId);
  const state = cardState(card);
  if (state === 'loading') return <Skeleton className="h-24 w-full" data-testid="document-card-loading" />;
  if (state === 'error') return <QueryError what="the document card" onRetry={() => card.refetch()} retrying={card.isFetching} error={card.error} testId="document-card-error" />;
  if (state === 'empty' || !card.data) return null;
  const c = card.data;
  if (c.status === 'none') {
    if (c.reasonCode === 'off') return null;
    return (
      <p className="rounded-lg border p-3 text-sm text-muted-foreground" data-testid="document-card-none">
        {c.reason}
        {c.reasonCode === 'not_approved' && (
          <>
            {' '}
            <Link href={`/data/sources/${sourceId}?tab=settings&section=settings-questions`} className="underline underline-offset-4" data-testid="document-card-settings">
              Open the source&apos;s settings
            </Link>
          </>
        )}
      </p>
    );
  }
  const facts = [c.type, c.author && `by ${c.author}`, c.date].filter(Boolean);
  return (
    <section className="grid gap-2 rounded-lg border p-3" data-testid="document-card" aria-label="Document card">
      <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground">
        <Badge variant="outline" className="gap-1 border-success/40 font-normal text-success-text">
          <Sparkles className="size-3" /> Written by a model
        </Badge>
        {facts.map((f) => (
          <span key={f}>{f}</span>
        ))}
      </div>
      <p className="text-sm" data-testid="document-card-summary">{c.summary}</p>
      {c.claims.length > 0 && (
        <ul className="grid gap-1 text-sm" data-testid="document-card-claims">
          {c.claims.map((claim) => (
            <li key={`${claim.pieceId}-${claim.text}`} className="flex flex-wrap items-baseline gap-x-2">
              <span>{claim.text}</span>
              <Button variant="link" size="sm" onClick={() => onOpen({ page: claim.page ?? null, quote: claim.quote })} data-testid="document-card-open">
                {claim.page ? `Page ${claim.page}` : 'Show in text'}
              </Button>
            </li>
          ))}
        </ul>
      )}
    </section>
  );
}
