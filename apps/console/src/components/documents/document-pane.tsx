'use client';

import * as React from 'react';
import { createPortal } from 'react-dom';
import { ArrowLeft, FileText, Loader2, Trash2, X } from 'lucide-react';
import { toast } from 'sonner';

import { EmptyState } from '@/components/shared/empty-state';
import { DeletedNotice } from '@/components/documents/deleted-notice';
import { showsDeleted } from '@/lib/written/deleted';
import { LeaveGuard } from '@/components/shared/leave-guard';
import { QueryError } from '@/components/shared/query-states';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { useLayouts } from '@/hooks/deck-queries';
import { isDeleted, isOffered, useUndelete, useWrittenItem } from '@/hooks/written-queries';
import { together, type Unsaved } from '@/lib/leave';
import type { Layout, WrittenItem } from '@/lib/types/written';
import type { DocumentAsk } from '@/lib/written/ask';
import type { ItemInChat } from '@/lib/written/in-chat';

import { useOpenedDeck } from './deck-editor';
import { useOpenedDocument } from './document-editor';
import { DownloadButton } from './download-button';
import { ToFillButton } from './fill-sheet';

/** An open document says what of it is not stored, and `null` once it is gone. */
type Report = (id: string, doc: Unsaved | null) => void;
/** How the documents ask their chat: absent when the person may not write in it, `busy` while it answers. */
interface Asks {
  onAsk?: (ask: DocumentAsk) => void;
  busy?: boolean;
}

/** The places in the chat's bar (components/chat/chat-bar.tsx) that the open document fills; null until they are drawn. */
export interface BarSlots {
  title: HTMLElement | null;
  /** What is left, the save state and Download. */
  actions: HTMLElement | null;
  end: HTMLElement | null;
}

/** An item's name: what the chat last heard, else read from the item itself. */
function Name({ item }: { item: ItemInChat }) {
  const query = useWrittenItem(item.id, 0, !item.title);
  const title = isDeleted(query.error) ? 'Deleted' : (item.title ?? query.data?.title);
  if (!title && !query.isError) return <Skeleton className="h-4 w-24" />;
  return (
    <span className="min-w-0 truncate" title={title}>
      {title ?? 'Document'}
    </span>
  );
}

interface OpenedProps {
  item: WrittenItem;
  writing: boolean;
  slot: HTMLElement | null;
  report: Report;
  deleted: boolean;
}

function OpenedDocument({ onAsk, ...props }: Asks & OpenedProps) {
  return <Opened doc={useOpenedDocument(props.item, { onAsk, busy: props.busy, templateInBar: true })} {...props} />;
}

function OpenedDeck({ layouts, ...props }: Pick<Asks, 'busy'> & OpenedProps & { layouts: Layout[] }) {
  return <Opened doc={useOpenedDeck(props.item, layouts, { row: true })} {...props} />;
}

/** What an open item gives the pane around it, whether it is a document or a deck. */
type Doc = Pick<ReturnType<typeof useOpenedDocument>, 'unsaved' | 'uploading' | 'failed' | 'save' | 'toFill' | 'canSave' | 'status' | 'bar' | 'sheet'>;

function Opened({ doc, item, writing, busy, slot, report, deleted }: Pick<Asks, 'busy'> & OpenedProps & { doc: Doc }) {
  const { unsaved, failed, canSave, save } = doc;
  const uploading = doc.uploading ? 'picture' : undefined;
  React.useEffect(() => {
    report(item.id, { unsaved, failed, canSave, save, uploading });
    return () => report(item.id, null);
  }, [report, item.id, unsaved, failed, canSave, save, uploading]);
  const status = writing || busy ? (
    <span className="inline-flex items-center gap-1.5 text-xs text-muted-foreground" role="status" data-testid="document-pane-writing">
      <Loader2 className="size-3.5 animate-spin text-primary motion-reduce:animate-none" aria-hidden /> {writing ? 'Writing…' : 'Thinking…'}
    </span>
  ) : (
    doc.status
  );
  return (
    <>
      {slot &&
        createPortal(
          <span className="flex items-center gap-1 sm:gap-2">
            {doc.toFill && <ToFillButton small count={doc.toFill.count} onClick={(e) => doc.toFill!.open(e.currentTarget)} />}
            {status}
            {/* A file made in the middle of a reply would hold half of it. */}
            <DownloadButton small item={item} before={save} onShow={doc.toFill?.open} disabled={writing || busy} />
          </span>,
          slot,
        )}
      <div className="shrink-0 border-b bg-card *:[[role=toolbar]]:px-2">{doc.bar}</div>
      <div className="min-h-0 flex-1 overflow-y-auto bg-muted/40 p-3 lg:p-6">
        {deleted && <DeletedNotice id={item.id} save={doc.save} />}
        {doc.sheet}
      </div>
    </>
  );
}

function Panel({ item, slot, report, unsaved, ...asks }: Asks & { item: ItemInChat; slot: HTMLElement | null; report: Report; /** Words typed here are not stored yet. */ unsaved: boolean }) {
  const query = useWrittenItem(item.id, item.revision);
  const read = query.data;
  const undelete = useUndelete();
  const layouts = useLayouts();
  const deleted = isDeleted(query.error);
  if (showsDeleted(deleted, unsaved && !!read))
    return (
      <div className="min-h-0 flex-1 overflow-y-auto border-t bg-muted/40 p-3 lg:p-6">
        <EmptyState
          icon={Trash2}
          title="Deleted"
          description={read?.kind === 'deck' ? 'These slides were deleted.' : 'This document was deleted.'}
          action={isOffered('undelete') ? { label: 'Bring back', onClick: () => undelete.mutate(item.id, { onSuccess: () => void query.refetch(), onError: (e) => toast.error('Couldn’t bring it back', { description: e.message }) }) } : undefined}
          testId="document-deleted"
        />
      </div>
    );
  const opened = { writing: item.writing, slot, report, deleted };
  if (read?.kind === 'document') return <OpenedDocument item={read} {...opened} {...asks} />;
  if (read?.kind === 'deck' && layouts.data) return <OpenedDeck item={read} layouts={layouts.data} {...opened} busy={asks.busy} />;
  return (
    <div className="min-h-0 flex-1 overflow-y-auto border-t bg-muted/40 p-3 lg:p-6">
      {read?.kind === 'sheet' ? (
        <EmptyState icon={FileText} title="This can’t be opened here yet" description="Only documents and slides open beside the chat today." />
      ) : read && layouts.isError ? (
        <QueryError what="these slides" onRetry={() => void layouts.refetch()} retrying={layouts.isFetching} error={layouts.error} />
      ) : query.isError ? (
        <QueryError what="this document" onRetry={() => void query.refetch()} retrying={query.isFetching} error={query.error} />
      ) : (
        <div className="mx-auto flex min-h-[70vh] max-w-4xl flex-col gap-4 rounded-lg border bg-card p-6 shadow-sm sm:p-10" aria-busy>
          <Skeleton className="h-8 w-2/3" />
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-5/6" />
          <Skeleton className="mt-4 h-40 w-full" />
        </div>
      )}
    </div>
  );
}

/**
 * The documents of a chat, beside the chat that writes them, a numbered tab for each when there are several. Each is
 * read from its service and never from the chat's text; an item's `revision` is the newest the chat has heard of, so an
 * edit shows as soon as the call that made it answers. Its name, save state and buttons stand in the chat's bar, so the
 * page has one header.
 */
export function DocumentPane({ id, items, bar, narrow, foot, changed, onPick, onClose, onAsk, busy }: Asks & { id: string; items: ItemInChat[]; bar: BarSlots; /** Over the chat, as on a phone, and not beside it. */ narrow?: boolean; /** Under the document. */ foot?: React.ReactNode; /** What the chat's last reply did to the open one, announced when it is new. */ changed?: string;onPick?: (id: string) => void; onClose: () => void }) {
  // One that was looked at stays open behind the others, with its unsaved text, its place and its undo steps.
  const [looked, setLooked] = React.useState([id]);
  if (!looked.includes(id)) setLooked([...looked, id]);
  const [documents, setDocuments] = React.useState<Record<string, Unsaved>>({});
  const report = React.useCallback<Report>((open, doc) => {
    setDocuments(({ [open]: _, ...rest }) => (doc ? { ...rest, [open]: doc } : rest));
  }, []);
  const held = together(Object.values(documents));
  const list = React.useRef<HTMLDivElement>(null);
  const several = items.length > 1;
  React.useEffect(() => {
    list.current?.querySelector('[data-state="active"]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  }, [id, items.length]);

  const close = async () => {
    for (const [open, doc] of Object.entries(documents)) {
      // Closing would drop a picture still uploading, which `canSave` says saving the words does not store.
      if (!doc.unsaved || (doc.canSave && (await doc.save()))) continue;
      onPick?.(open);
      return void toast.error('Your last change is not saved yet', { description: 'Save it or settle it first, then close.' });
    }
    onClose();
  };
  const current = items.find((i) => i.id === id);

  return (
    // Arrows only move along the tabs; Enter or Space opens one, because opening loads a document.
    <Tabs value={id} onValueChange={onPick} activationMode="manual" className="h-full min-h-0 min-w-0 flex-1 gap-0 animate-in fade-in slide-in-from-right-4 duration-300 motion-reduce:animate-none" role="region" aria-label="Documents" data-testid="document-pane" data-covers-chat={narrow || undefined}>
      {/* One for the pane: links, Back and closing the tab hold for every document open in it. */}
      <LeaveGuard unsaved={held.unsaved} failed={held.failed} uploading={held.uploading} autosave={held} param="document" />
      {bar.title &&
        createPortal(
          <>
            {narrow && (
              <Button variant="ghost" size="icon" onClick={() => void close()} aria-label="Back to the chat" title="Back to the chat" data-testid="document-pane-back">
                <ArrowLeft aria-hidden />
              </Button>
            )}
            {several ? (
              <div ref={list} className="min-w-0 flex-1 overflow-x-auto">
                <TabsList data-testid="document-tabs">
                  {items.map((item, n) => (
                    <TabsTrigger key={item.id} value={item.id} className="max-w-48 flex-none" data-testid="document-tab">
                      {item.writing ? <Loader2 className="animate-spin text-primary motion-reduce:animate-none" aria-label="Writing" /> : <span className="tabular-nums text-muted-foreground">{n + 1}</span>}
                      <Name item={item} />
                    </TabsTrigger>
                  ))}
                </TabsList>
              </div>
            ) : (
              <h2 className="flex min-w-0 flex-1 px-1 text-sm font-semibold">{current && <Name item={current} />}</h2>
            )}
          </>,
          bar.title,
        )}
      {!narrow &&
        bar.end &&
        createPortal(
          <Button variant="ghost" size="icon" onClick={() => void close()} aria-label={several ? 'Close the documents' : 'Close the document'} title="Close" data-testid="document-pane-close">
            <X aria-hidden />
          </Button>,
          bar.end,
        )}
      {items
        .filter((i) => looked.includes(i.id))
        .map((item) => (
          <TabsContent key={item.id} value={item.id} forceMount className="flex min-h-0 flex-col p-0 data-[state=inactive]:hidden" {...(several ? {} : { role: undefined, 'aria-labelledby': undefined })}>
            <Panel item={item} slot={item.id === id ? bar.actions : null} report={report} unsaved={!!documents[item.id]?.unsaved} onAsk={onAsk} busy={busy} />
          </TabsContent>
        ))}
      {/* There before the words are, so they are read out when they arrive. */}
      <p className="sr-only" role="status">{changed}</p>
      {foot}
    </Tabs>
  );
}
