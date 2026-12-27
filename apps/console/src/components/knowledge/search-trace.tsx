'use client';

import type { ColumnDef } from '@tanstack/react-table';
import { AlertTriangle, BadgeCheck, MinusCircle } from 'lucide-react';

import { DataTableWithViews } from '@/components/data-table-with-views';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { refusalWhy } from '@/lib/embedding-refusal';
import { count, ms } from '@/lib/format';
import { questionCost, searchNumbers, TRACE_WORDS } from '@/lib/knowledge-words';
import { refusalClause } from '@/lib/model-refusals';
import type { PlaygroundAnswer, RetrievalSettings, SearchPassage } from '@/lib/types/knowledge';

const LANE: Record<string, string> = { keyword: 'Keyword', meaning: 'Meaning' };
const laneWord = (l: string) => LANE[l] ?? l;
const MATCHED: Record<string, string> = { self: 'Passage text', question: 'Question', faq: 'FAQ pair', child: 'Part of the passage' };

/** Why a lane was skipped, in words; the code itself follows for anything else. */
function skipReason(reason: string) {
  if (reason === 'no_embedding_model') return 'no model for reading meaning is set up';
  if (reason === 'no_vector_store') return 'this installation keeps no stored meanings';
  if (reason === 'no_vectors') return 'no passage of this base has been read for meaning yet';
  if (reason.startsWith('embedding_unavailable')) return refusalWhy(reason.split(':').slice(1).join(':').trim() || 'unavailable');
  return reason;
}

const score = (n: number | undefined) => (n === undefined ? '—' : n.toFixed(n < 0.1 ? 4 : 2));

const COLUMNS: ColumnDef<SearchPassage>[] = [
  {
    id: 'piece',
    header: 'Passage',
    cell: ({ row }) => (
      <div className="max-w-sm min-w-56 whitespace-normal">
        <div className="font-medium">{row.original.section || row.original.title}</div>
        <div className="flex items-center gap-1 text-xs text-muted-foreground">
          {row.original.title} · {row.original.version}
          {row.original.page ? ` · page ${row.original.page}` : ''}
          {row.original.verified && <BadgeCheck className="size-3 text-success-text" aria-label="Verified" />}
        </div>
      </div>
    ),
  },
  { id: 'matched', header: 'Best match', cell: ({ row }) => <span className="text-sm whitespace-nowrap">{MATCHED[row.original.matched ?? 'self'] ?? row.original.matched}</span> },
  { id: 'keyword', header: 'Keyword', cell: ({ row }) => <span className="tabular-nums">{score(row.original.lanes?.keyword)}</span> },
  { id: 'meaning', header: 'Meaning', cell: ({ row }) => <span className="tabular-nums">{score(row.original.lanes?.meaning)}</span> },
  { id: 'fused', header: 'Match', cell: ({ row }) => <span className="font-medium tabular-nums">{score(row.original.score)}</span> },
];
const RERANKED: ColumnDef<SearchPassage> = { id: 'reranked', header: 'Model score', cell: ({ row }) => <span className="font-medium tabular-nums">{row.original.reranked === undefined ? '—' : `${row.original.reranked} of 10`}</span> };

// A model's score is the one the order follows, so it sits beside the passage: at phone width the columns after the
// first two are past the table's edge.
const RERANK_SHOWN = { reranked: true };

/** Why a model step around the search, or the base's written answer, did not run, in words. */
export function stepReason(reason: string) {
  if (reason === 'no_query_model') return 'this installation has no models-service for kb-service';
  if (reason === 'timeout') return 'the model took longer than the search may wait';
  if (reason === 'unreadable_answer') return 'the model’s answer could not be read';
  if (reason.startsWith('model_unavailable')) {
    const code = reason.split(':').slice(1).join(':').trim();
    return refusalClause(code) ?? `the model did not answer (${code || 'unavailable'})`;
  }
  return reason;
}

/**
 * What one search of a base did, as kb-service reports it: the lanes asked, run and skipped with the reason, each
 * passage's score per lane and fused, and the embedding tokens the question cost. Nothing here is worked out in the
 * browser; the settings line is the base's own saved retrieval.
 */
export function SearchTrace({ result, settings }: { result: PlaygroundAnswer; settings: RetrievalSettings }) {
  const lanes = result.lanes ?? { asked: [], ran: [], skipped: [] };
  const passages = result.passages ?? [];
  const onlyLane = lanes.skipped.length > 0 && lanes.ran.length === 1 ? lanes.ran[0] : null;
  const { rewrite, rerank } = result;
  const columns = rerank?.ran ? [COLUMNS[0], RERANKED, ...COLUMNS.slice(1)] : COLUMNS;
  return (
    <div className="flex flex-col gap-3" data-testid="search-trace">
      <div className="flex flex-col gap-2 rounded-md border bg-muted/20 p-3">
        <div className="flex flex-wrap items-center gap-1.5 text-sm">
          <span className="text-muted-foreground">{TRACE_WORDS.searchesLabel}</span>
          {lanes.asked.map((l) => {
            const skipped = lanes.skipped.find((s) => s.lane === l);
            return lanes.ran.includes(l) ? (
              <Badge key={l} variant="secondary" className="font-normal">
                {laneWord(l)} search ran
              </Badge>
            ) : (
              <Badge key={l} variant="outline" className="border-warning/40 bg-warning/10 font-normal text-warning-text" title={skipped ? skipReason(skipped.reason) : undefined}>
                {laneWord(l)} search skipped
              </Badge>
            );
          })}
          <Collapsible className="w-full">
            <CollapsibleTrigger className="text-xs text-muted-foreground underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" data-testid="search-trace-details">
              {TRACE_WORDS.detailsLabel}
            </CollapsibleTrigger>
            <CollapsibleContent className="mt-1 text-xs text-muted-foreground">{searchNumbers(settings)}</CollapsibleContent>
          </Collapsible>
        </div>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
          <span>{questionCost(result.cost?.embeddingTokens ?? 0)}</span>
          <span>Searched in {ms(result.retrievalMs)}</span>
          {rewrite && <span>Rewrite {ms(rewrite.ms)}</span>}
          {rerank && <span>Rerank {ms(rerank.ms)}</span>}
        </div>
        {rewrite && (
          <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-sm" data-testid="search-rewrite">
            <dt className="text-muted-foreground">Asked</dt>
            <dd>{rewrite.asked}</dd>
            <dt className="text-muted-foreground">Searched</dt>
            <dd>{rewrite.rewritten ?? <span className="text-warning-text">As asked: the rewrite was skipped, {stepReason(rewrite.skipped ?? '')}</span>}</dd>
          </dl>
        )}
        {rerank && (
          <div className="flex flex-wrap items-center gap-1.5 text-sm" data-testid="search-rerank">
            {rerank.ran ? (
              <Badge variant="secondary" className="font-normal">
                A model re-ordered {count(rerank.scored)} passages ({rerank.model})
              </Badge>
            ) : (
              <Badge variant="outline" className="border-warning/40 bg-warning/10 font-normal text-warning-text">
                Re-ordering by a model was skipped
              </Badge>
            )}
            {!rerank.ran && rerank.skipped && <span className="text-xs text-muted-foreground">The search order was kept: {stepReason(rerank.skipped)}.</span>}
          </div>
        )}
      </div>

      {onlyLane && (
        <Alert data-testid="search-lane-skipped">
          <AlertTriangle className="size-4" />
          <AlertTitle>{laneWord(onlyLane)} search only for this question</AlertTitle>
          <AlertDescription>
            {lanes.skipped.map((s) => `${laneWord(s.lane)} search was skipped: ${skipReason(s.reason)}.`).join(' ')} Results come from {laneWord(onlyLane).toLowerCase()} search alone.
          </AlertDescription>
        </Alert>
      )}

      {passages.length === 0 ? (
        <Alert>
          <MinusCircle className="size-4" />
          <AlertTitle>Nothing matched closely enough</AlertTitle>
          <AlertDescription>No passage in this knowledge base was close enough to the question. An agent says its no-answer message. To find more, add documents that cover the question, or let weaker matches through in Settings.</AlertDescription>
        </Alert>
      ) : (
        <DataTableWithViews columns={columns} initialColumnVisibility={RERANK_SHOWN} data={passages} getRowId={(p) => `${p.itemId}-${p.section}-${p.score}`} hideViewSwitcher hidePaginationOnOnePage rowNoun="passage" />
      )}
    </div>
  );
}
