'use client';

import * as React from 'react';
import { CircleAlert, Equal, Eye, FileText, Loader2 } from 'lucide-react';
import { toast } from 'sonner';

import { DocumentText } from '@/components/knowledge/document-text';
import { PageStepper } from '@/components/knowledge/page-stepper';
import { EmptyState } from '@/components/shared/empty-state';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { QueryError } from '@/components/shared/query-states';
import { SearchSelect } from '@/components/shared/search-select';
import { STRATEGY_LABEL } from '@/components/sources/ingest-meta';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Skeleton } from '@/components/ui/skeleton';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { useSettingsPreview, useSourceItems, useSyncSource } from '@/hooks/knowledge-queries';
import { sourceDocumentOptions } from '@/hooks/options-queries';
import { ApiError } from '@/lib/api/contract';
import { count, plural } from '@/lib/format';
import type { PreviewedChunk, SettingsPreview, SettingsTried } from '@/lib/types/knowledge';
import type { IngestStrategy } from '@/lib/types/knowledge-ingest';
import { cn } from '@/lib/utils';

const CHANGE_LABEL = { new: 'New', shorter: 'Shorter', changed: 'Changed' } as const;
const FIRST = { page: 1, pageSize: 1, filters: { status: ['indexed'] } };

/**
 * One document of a source as it is split now beside how the settings on the page would split it, and its text with
 * what cleaning would remove. The service compares the two and saves nothing. A model is called only when a person asks
 * to try AI cleaning (`aiCleaning`: the settings have it on; `asksAtOnce`: the press that opened this asked for it, on
 * the document it opens on).
 */
export function SettingsPreviewSheet({ sourceId, tried, aiCleaning, asksAtOnce, open, onOpenChange }: { sourceId: string; tried: SettingsTried; aiCleaning: boolean; asksAtOnce: boolean; open: boolean; onOpenChange: (open: boolean) => void }) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full gap-0 sm:max-w-4xl" data-testid="settings-preview">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            <Eye className="size-4 shrink-0" /> Preview your changes
          </SheetTitle>
          <SheetDescription>One document, read again with the settings on this page. Nothing is saved.</SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto p-4">{open && <PreviewPanel sourceId={sourceId} tried={tried} aiCleaning={aiCleaning} asksAtOnce={asksAtOnce} />}</div>
      </SheetContent>
    </Sheet>
  );
}

function PreviewPanel({ sourceId, tried, aiCleaning, asksAtOnce }: { sourceId: string; tried: SettingsTried; aiCleaning: boolean; asksAtOnce: boolean }) {
  const [chosen, setChosen] = React.useState<{ id: string; label: string } | null>(null);
  const [page, setPage] = React.useState(1);
  const [asked, setAsked] = React.useState(aiCleaning && asksAtOnce);
  const documents = React.useMemo(() => sourceDocumentOptions(sourceId), [sourceId]);
  // Opens on the source's first document, so there is something to compare before anything is chosen.
  const first = useSourceItems(sourceId, FIRST);
  const opening = first.data?.data[0];
  const doc = chosen ?? (opening ? { id: opening.id, label: opening.title } : null);
  const preview = useSettingsPreview(sourceId, doc?.id ?? '', tried, page, asked);
  const seen = preview.data;

  if (first.isError) return <QueryError what="this source’s documents" onRetry={() => first.refetch()} retrying={first.isFetching} error={first.error} />;
  if (first.data && !opening) return <EmptyState icon={FileText} title="No documents to preview" description="This source has no document in search yet. Sync it, then preview your changes." testId="settings-preview-none" />;

  return (
    <Tabs defaultValue={asksAtOnce ? 'text' : 'chunks'} className="flex flex-col gap-4">
      <div className="flex flex-wrap items-end gap-4">
        <FormField id="preview-document" label="Document" className="min-w-0 flex-1 basis-64">
          <SearchSelect
            id="preview-document"
            source={documents}
            value={doc}
            onChange={(id, o) => {
              setChosen(o ? { id, label: o.label } : null);
              setPage(1);
              setAsked(false);
            }}
            placeholder="Choose a document"
            searchPlaceholder="Search documents…"
            emptyText="No document matches."
            className="w-full max-w-md"
            testId="preview-document"
          />
        </FormField>
        <TabsList>
          <TabsTrigger value="chunks">Chunks</TabsTrigger>
          <TabsTrigger value="text">Text</TabsTrigger>
        </TabsList>
      </div>
      {aiCleaning && (
        <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border p-3 text-sm" data-testid="preview-ai-cleaning">
          <p className="min-w-0 flex-1 text-muted-foreground">
            {!asked ? 'Try AI cleaning on this document. It calls the source’s model a few times.' : preview.isFetching ? 'Asking the model…' : [...(seen?.notes ?? []), 'The Text tab marks what cleaning removes.'].join(' ')}
          </p>
          {!asked && (
            <Button type="button" variant="outline" size="sm" onClick={() => setAsked(true)} data-testid="try-ai-cleaning">
              Try it
            </Button>
          )}
        </div>
      )}
      {preview.isError ? (
        <Refused sourceId={sourceId} error={preview.error} onRetry={() => preview.refetch()} retrying={preview.isFetching} />
      ) : !seen ? (
        <div className="flex flex-col gap-3" data-testid="settings-preview-working">
          <p className="flex items-center gap-2 text-sm text-muted-foreground" role="status">
            <Loader2 className="size-4 animate-spin" /> Splitting the document…
          </p>
          {[0, 1, 2].map((i) => (
            <Skeleton key={i} className="h-20 w-full" />
          ))}
        </div>
      ) : (
        <>
          <TabsContent value="chunks" className="mt-0">
            <Chunks seen={seen} waits={aiCleaning && !asked} />
          </TabsContent>
          <TabsContent value="text" className="mt-0 flex flex-col gap-3">
            <p className="text-sm text-muted-foreground" role="status" data-testid="settings-preview-removed">
              {removedText(seen)}
            </p>
            {seen.text.paged && seen.text.pages.length > 1 && <PageStepper page={seen.text.page ?? page} pages={seen.text.pages.length} onPage={setPage} />}
            <DocumentText text={seen.text} selected={null} drawn={false} />
          </TabsContent>
        </>
      )}
    </Tabs>
  );
}

/** What cleaning removes from the whole document, and how much of it only the settings on the page remove. */
function removedText({ removed }: SettingsPreview): string {
  if (!removed.count) return 'Cleaning removes nothing from this document.';
  const all = `${plural(removed.count, 'part')} of the text removed.`;
  if (!removed.added) return `${all} None of it only with your changes.`;
  return removed.added === removed.count ? `${all} All of it only with your changes.` : `${all} ${count(removed.added)} only with your changes.`;
}

/** `waits`: AI cleaning is on and has not been tried here, so "the same" would be said too early. */
function Chunks({ seen, waits }: { seen: SettingsPreview; waits: boolean }) {
  const { now, then, notApplied } = seen;
  if (seen.same)
    return (
      <div className="rounded-md border">
        {waits ? (
          <EmptyState icon={Equal} title="AI cleaning is not in this preview yet" description="Without it, this document stays the same. Press Try it to ask the model." testId="settings-preview-waits" />
        ) : (
          <EmptyState icon={Equal} title="This document stays the same" description="The changes make no difference to it. Choose another document to compare." testId="settings-preview-same" />
        )}
      </div>
    );
  const chunks = now.count === then.count ? `${plural(then.count, 'chunk')}, as now.` : `${plural(then.count, 'chunk')} instead of ${count(now.count)}.`;
  const size = now.averageTokens === then.averageTokens ? `Chunks average ${count(then.averageTokens)} tokens, as now.` : `Chunks average ${count(then.averageTokens)} tokens instead of ${count(now.averageTokens)}.`;
  const marked = now.count !== then.count || then.chunks.some((c) => c.change);
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-col gap-1 text-sm text-muted-foreground">
        <p role="status" data-testid="settings-preview-counts">
          {chunks} {size}
        </p>
        {!marked && <p>{then.count > then.chunks.length ? 'The chunks shown read the same. The difference is further on, or in what search matches.' : 'The chunks read the same. What search matches them by is different.'}</p>}
        {notApplied.length > 0 && <p>Left out, because a model writes them: {notApplied.map((s) => (STRATEGY_LABEL[s as IngestStrategy] ?? s).toLowerCase()).join(', ')}.</p>}
      </div>
      {/* On a phone the two lists stack, the changes first. */}
      <div className="flex flex-col-reverse gap-6 md:flex-row">
        <Side title="Now" side={now} testId="settings-preview-now" />
        <Side title="With your changes" side={then} testId="settings-preview-then" />
      </div>
    </div>
  );
}

function Side({ title, side, testId }: { title: string; side: SettingsPreview['now']; testId: string }) {
  return (
    <section className="min-w-0 flex-1" aria-label={title} data-testid={testId}>
      <div className="flex flex-wrap items-baseline justify-between gap-2 border-b pb-2">
        <h3 className="text-sm font-semibold">{title}</h3>
        <span className="text-xs text-muted-foreground tabular-nums">{plural(side.count, 'chunk')}</span>
      </div>
      <ol className="divide-y">
        {side.chunks.map((c) => (
          <Chunk key={c.position} chunk={c} />
        ))}
        {side.count === 0 && <li className="py-6 text-center text-sm text-muted-foreground">No chunks.</li>}
      </ol>
      {side.count > side.chunks.length && <p className="border-t py-3 text-sm text-muted-foreground tabular-nums">The first {count(side.chunks.length)} are shown.</p>}
    </section>
  );
}

function Chunk({ chunk: c }: { chunk: PreviewedChunk }) {
  return (
    <li className={cn('flex flex-col gap-1.5 py-3', c.change && '-mx-2 rounded-md bg-primary/5 px-2')}>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground tabular-nums">
        <span>Chunk {c.position + 1}</span>
        {c.page != null && <span>Page {c.page}</span>}
        <span>{plural(c.tokens, 'token')}</span>
        {c.change && <Badge variant="secondary">{CHANGE_LABEL[c.change]}</Badge>}
      </div>
      {c.section && <div className="text-sm font-medium wrap-break-word">{c.section}</div>}
      <p className="text-sm leading-relaxed wrap-break-word whitespace-pre-wrap">{c.text}</p>
    </li>
  );
}

/** Why this document cannot be previewed, with the way on; any other failure is the shared error state. */
function Refused({ sourceId, error, onRetry, retrying }: { sourceId: string; error: Error; onRetry: () => void; retrying: boolean }) {
  const sync = useSyncSource();
  const code = error instanceof ApiError ? error.code : undefined;
  if (code === 'no_reading')
    return (
      <Alert data-testid="settings-preview-no-reading">
        <CircleAlert className="size-4" />
        <AlertTitle>No reading is kept for this document</AlertTitle>
        <AlertDescription className="flex flex-col items-start gap-2">
          <p>There is no reading to split again. Sync the source once, then preview it.</p>
          <LoadingButton type="button" variant="outline" size="sm" isLoading={sync.isPending} onClick={() => sync.mutate({ id: sourceId }, { onError: (e) => toast.error('Couldn’t sync the source', { description: e.message }) })}>
            Sync now
          </LoadingButton>
        </AlertDescription>
      </Alert>
    );
  if (code === 'reading' || code === 'invalid_settings')
    return (
      <Alert data-testid="settings-preview-refused">
        <CircleAlert className="size-4" />
        <AlertTitle>{code === 'reading' ? 'This document is still being read' : 'These settings can’t be used'}</AlertTitle>
        <AlertDescription className="flex flex-col items-start gap-2">
          <p>{code === 'reading' ? 'Preview it when the reading ends.' : error.message}</p>
          {code === 'reading' && (
            <LoadingButton type="button" variant="outline" size="sm" isLoading={retrying} onClick={onRetry}>
              Try again
            </LoadingButton>
          )}
        </AlertDescription>
      </Alert>
    );
  return <QueryError what="the preview" onRetry={onRetry} retrying={retrying} error={error} />;
}
