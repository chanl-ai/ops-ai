'use client';

import * as React from 'react';
import Link from 'next/link';
import { History, MessageSquare, MoreHorizontal, SquarePen } from 'lucide-react';
import { nanoid } from 'nanoid';
import { useRouter } from 'next/navigation';
import { toast } from 'sonner';

import { PageLayout } from '@/components/page-layout';
import { DeletedNotice } from '@/components/documents/deleted-notice';
import { LeaveGuard } from '@/components/shared/leave-guard';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { RecordActions } from '@/components/shared/record-actions';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { useDocumentChat } from '@/hooks/chat-queries';
import { useLayouts } from '@/hooks/deck-queries';
import { useWide } from '@/hooks/use-wide';
import { isOffered, useCreateWritten } from '@/hooks/written-queries';
import { goUnlessHeld } from '@/lib/leave';
import type { Layout, WrittenItem } from '@/lib/types/written';
import { leaveAsk, type DocumentAsk } from '@/lib/written/ask';

import { useOpenedDeck } from './deck-editor';
import { DeleteDocument } from './delete-document';
import { useOpenedDocument } from './document-editor';
import { DownloadButton } from './download-button';
import { ToFillButton } from './fill-sheet';
import { VersionsSheet } from './versions-sheet';

interface PageProps {
  item: WrittenItem;
  /** Deleted elsewhere while open here. */
  deleted?: boolean;
  onUnsaved?: (unsaved: boolean) => void;
}

/** The Library's page of one document. */
export function DocumentPage({ item, ...page }: PageProps) {
  const router = useRouter();
  const chat = useItemChat(item.id);
  const ask = async (about: DocumentAsk) => {
    const last = await chat.last();
    const href = chat.href(last);
    // The message is left for the chat only as the page goes, so a person who stays never sends it later.
    goUnlessHeld(href, () => { leaveAsk(last?.id ?? 'new', about); router.push(href); });
  };
  const doc = useOpenedDocument(item, { onAsk: (about) => void ask(about) });
  const slides = useMakeSlides(item, doc.save);
  return (
    <WrittenPage
      item={item}
      doc={doc}
      chat={chat}
      menu={[
        ...(slides ? [{ label: 'Make slides', testId: 'document-make-slides', run: slides.make, disabled: slides.making }] : []),
        ...(doc.saveAsTemplate ? [{ label: 'Save template', testId: 'document-save-as-template', run: doc.saveAsTemplate }] : []),
      ]}
      {...page}
    />
  );
}

/** The Library's page of one deck. */
export function DeckPage({ item, ...page }: PageProps) {
  const layouts = useLayouts();
  if (layouts.data) return <OpenedDeck item={item} layouts={layouts.data} {...page} />;
  return (
    <PageLayout compact toolbar={null} title={item.title} backHref="/work/library">
      {layouts.isError ? <QueryError what="these slides" onRetry={() => void layouts.refetch()} retrying={layouts.isFetching} error={layouts.error} /> : <PageSkeleton statCards={0} tableRows={6} />}
    </PageLayout>
  );
}

function OpenedDeck({ item, layouts, ...page }: PageProps & { layouts: Layout[] }) {
  const doc = useOpenedDeck(item, layouts);
  const chat = useItemChat(item.id);
  return <WrittenPage item={item} doc={doc} chat={chat} {...page} />;
}

/** Makes a deck from a document and opens it. Absent where the person may not make one. */
function useMakeSlides(item: WrittenItem, save: () => Promise<boolean>) {
  const router = useRouter();
  const create = useCreateWritten();
  // One key for one version, so pressing again after a lost answer opens the deck already made.
  const attempt = React.useRef({ revision: -1, key: '' });
  const [making, setMaking] = React.useState(false);
  if (!isOffered('layouts') || !item.mayEdit) return null;
  const make = async () => {
    setMaking(true);
    try {
      if (!(await save())) return void toast.error('Your last change is not saved yet', { description: 'Save it or settle it first, then make slides.' });
      if (attempt.current.revision !== item.revision) attempt.current = { revision: item.revision, key: nanoid() };
      const deck = await create.mutateAsync({ kind: 'deck', title: item.title, fieldsFrom: item.id, key: attempt.current.key });
      const href = `/work/library/${encodeURIComponent(deck.id)}`;
      goUnlessHeld(href, () => router.push(href));
    } catch (e) {
      toast.error('Couldn’t make the slides', { description: (e as Error).message });
    } finally {
      setMaking(false);
    }
  };
  return { making, make: () => void make() };
}

/** The chat about an item, as it was left; on a phone the item would cover it, so the chat shows first. */
function useItemChat(id: string) {
  const router = useRouter();
  const wide = useWide();
  const chat = useDocumentChat(id);
  const beside = `?document=${encodeURIComponent(id)}`;
  const href = (last?: { id: string } | null) => (last ? `/chat/${last.id}${wide ? beside : ''}` : `/chat${beside}`);
  /** Waits for the chat to be known, so none is started beside one there is. */
  const last = async () => (chat.isPending ? (await chat.refetch({ cancelRefetch: false })).data : chat.data);
  const open = (e: React.MouseEvent) => {
    if (!chat.isPending || e.metaKey || e.ctrlKey) return;
    e.preventDefault();
    void last().then((found) => goUnlessHeld(href(found), () => router.push(href(found))));
  };
  return { data: chat.data, beside, href, last, open };
}

/** What an open item gives the page around it, whether it is a document or a deck. */
type Opened = Pick<ReturnType<typeof useOpenedDocument>, 'version' | 'unsaved' | 'uploading' | 'failed' | 'save' | 'toFill' | 'canSave' | 'status' | 'bar' | 'sheet'>;

function WrittenPage({ item, doc, chat, menu = [], deleted, onUnsaved }: PageProps & { doc: Opened; chat: ReturnType<typeof useItemChat>; /** What this kind of item offers under "More", over Delete. */ menu?: { label: string; testId: string; run: () => void; disabled?: boolean }[] }) {
  const router = useRouter();
  React.useEffect(() => {
    onUnsaved?.(doc.unsaved);
  }, [onUnsaved, doc.unsaved]);
  const [versions, setVersions] = React.useState(false);
  const [deleting, setDeleting] = React.useState(false);
  const canDelete = isOffered('remove') && item.can?.delete.ok !== false;
  return (
    <PageLayout
      compact
      // The buttons start under the title, past the back arrow.
      toolbar={doc.bar && <div className="sm:*:[[role=toolbar]]:pl-9">{doc.bar}</div>}
      backHref="/work/library"
      title={item.title}
      badge={
        doc.version ? (
          <Badge variant="outline" className="hidden tabular-nums sm:inline-flex" data-testid="document-version">
            Version {doc.version}
          </Badge>
        ) : undefined
      }
      actions={
        <RecordActions
          status={doc.status}
          primary={
            <Button asChild>
              <Link
                href={chat.href(chat.data)}
                onClick={chat.open}
                data-testid="document-ask-in-chat"
              >
                <MessageSquare aria-hidden /> Open chat
              </Link>
            </Button>
          }
          menu={
            <>
              {isOffered('versions') && (
                <Button variant="outline" onClick={() => void doc.save().then(() => setVersions(true))} aria-label="Versions" data-testid="document-versions">
                  <History aria-hidden /> <span className="hidden sm:inline">Versions</span>
                </Button>
              )}
              {doc.toFill && <ToFillButton count={doc.toFill.count} onClick={(e) => doc.toFill!.open(e.currentTarget)} />}
              <DownloadButton item={item} before={doc.save} onShow={doc.toFill?.open} />
              {chat.data && (
                <Button variant="outline" size="icon" asChild>
                  <Link href={`/chat${chat.beside}`} aria-label="New chat about this document" title="New chat about this document" data-testid="document-new-chat">
                    <SquarePen aria-hidden />
                  </Link>
                </Button>
              )}
              {(canDelete || menu.length > 0) && (
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="outline" size="icon" aria-label="More" data-testid="document-more-actions">
                      <MoreHorizontal aria-hidden />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {menu.map(({ label, testId, run, disabled }) => (
                      <DropdownMenuItem key={testId} onSelect={run} disabled={disabled} data-testid={testId}>
                        {label}
                      </DropdownMenuItem>
                    ))}
                    {canDelete && menu.length > 0 && <DropdownMenuSeparator />}
                    {canDelete && (
                      <DropdownMenuItem className="text-destructive-text" onSelect={() => setDeleting(true)} data-testid="document-delete">
                        Delete
                      </DropdownMenuItem>
                    )}
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </>
          }
        />
      }
    >
      <LeaveGuard unsaved={doc.unsaved} failed={doc.failed} uploading={doc.uploading ? 'picture' : undefined} autosave={{ save: doc.save, canSave: doc.canSave, failed: doc.failed }} />
      {deleted && <DeletedNotice id={item.id} save={doc.save} />}
      {doc.sheet}
      {isOffered('versions') && <VersionsSheet item={item} open={versions} onOpenChange={setVersions} save={doc.save} />}
      <DeleteDocument item={item} open={deleting} onOpenChange={setDeleting} before={doc.save} onDeleted={() => router.replace('/work/library')} />
    </PageLayout>
  );
}
