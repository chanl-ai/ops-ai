'use client';

import type { ColumnDef } from '@tanstack/react-table';
import { AlertTriangle, BadgeCheck, MinusCircle } from 'lucide-react';

import { DataTableWithViews } from '@/components/data-table-with-views';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { count, ms } from '@/lib/format';
import { pagesOf, questionCost, searchNumbers, TRACE_WORDS } from '@/lib/knowledge-words';
import type { PlaygroundAnswer, RetrievalSettings, SearchPassage } from '@/lib/types/knowledge';

import { LANE_LABEL, laneScore, passageScore, RANK_LABEL, RERANK_LABEL } from './passage-score';
import { skipReason, stepReason } from './skip-reason';

export { stepReason };

const laneWord = (l: string) => LANE_LABEL[l] ?? l;
const MATCHED: Record<string, string> = { self: 'Chunk text', question: 'Question', faq: 'FAQ pair', child: 'Part of the chunk' };

const lane = (n: number | undefined) => <span className="tabular-nums">{laneScore(n)}</span>;

/** The score that set each passage's place, under the name of what it is; the lane scores stay as their own columns. */
const decided = (reranked: boolean): ColumnDef<SearchPassage> => ({
  id: 'decided',
  header: reranked ? RERANK_LABEL : RANK_LABEL,
  cell: ({ row }) => {
    const shown = passageScore(row.original, row.index + 1);
    return (
      <span className="font-medium tabular-nums" title={shown.detail || undefined}>
        {shown.value}
        {/* A passage the model gave no score keeps its rank, and says so under a column named for the model's score. */}
        {reranked && shown.label !== RERANK_LABEL && <span className="font-normal text-muted-foreground"> {shown.label.toLowerCase()}</span>}
      </span>
    );
  },
});

const COLUMNS: ColumnDef<SearchPassage>[] = [
  {
    id: 'piece',
    header: 'Chunk',
    cell: ({ row }) => (
      <div className="max-w-sm min-w-56 whitespace-normal">
        <div className="font-medium">{row.original.section || row.original.title}</div>
        <div className="flex items-center gap-1 text-xs text-muted-foreground">
          {row.original.title} · {row.original.version}
          {row.original.page ? ` · ${pagesOf(row.original.page, row.original.pageEnd)}` : ''}
          {row.original.verified && <BadgeCheck className="size-3 text-success-text" aria-label="Verified" />}
        </div>
      </div>
    ),
  },
  { id: 'matched', header: 'Best match', cell: ({ row }) => <span className="text-sm whitespace-nowrap">{MATCHED[row.original.matched ?? 'self'] ?? row.original.matched}</span> },
  { id: 'keyword', header: LANE_LABEL.keyword, cell: ({ row }) => lane(row.original.lanes?.keyword) },
  { id: 'meaning', header: LANE_LABEL.meaning, cell: ({ row }) => lane(row.original.lanes?.meaning) },
];

// The score the order follows sits beside the passage: at phone width the columns after the first two are past the
// table's edge.
const DECIDED_SHOWN = { decided: true };

/**
 * What one search of a base did, as kb-service reports it: the lanes asked, run and skipped with the reason, each
 * passage's score per lane and the score that set its place, and the tokens each step of the question cost. Nothing
 * here is worked out in the browser; the settings line is the base's own saved retrieval.
 */
export function SearchTrace({ result, settings }: { result: PlaygroundAnswer; settings: RetrievalSettings }) {
  const lanes = result.lanes ?? { asked: [], ran: [], skipped: [] };
  const passages = result.passages ?? [];
  const onlyLane = lanes.skipped.length > 0 && lanes.ran.length === 1 ? lanes.ran[0] : null;
  const { rewrite, rerank } = result;
  const cost = questionCost(result.cost);
  const columns = [COLUMNS[0], decided(!!rerank?.ran), ...COLUMNS.slice(1)];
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
          <span data-testid="search-cost">{cost.said}</span>
          {cost.partial && <span className="text-warning-text" data-testid="search-cost-partial">{cost.partial}</span>}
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
                A model re-ordered {count(rerank.scored)} chunks ({rerank.model})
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
          <AlertDescription>No chunk in this knowledge base was close enough to the question. An agent says its no-answer message. To find more, add documents that cover the question, or let weaker matches through in Settings.</AlertDescription>
        </Alert>
      ) : (
        <DataTableWithViews columns={columns} initialColumnVisibility={DECIDED_SHOWN} data={passages} getRowId={(p) => `${p.itemId}-${p.section}-${p.score}`} hideViewSwitcher hidePaginationOnOnePage rowNoun="chunk" />
      )}
    </div>
  );
}
