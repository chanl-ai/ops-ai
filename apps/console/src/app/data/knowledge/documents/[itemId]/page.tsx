'use client';

import * as React from 'react';
import Link from 'next/link';
import { useParams, usePathname, useRouter, useSearchParams } from 'next/navigation';
import { Folder, Sparkles, Type } from 'lucide-react';
import { toast } from 'sonner';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { PageLayout } from '@/components/page-layout';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { QueryError } from '@/components/shared/query-states';
import { SplitView } from '@/components/shared/setting/split-view';
import { DocumentCard } from '@/components/knowledge/document-card';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { useWide } from '@/hooks/use-wide';
import { ApiError } from '@/lib/api/contract';
import { documentCore } from '@/components/knowledge/document-core';
import { drawnAsPages, isWebPage, noPreviewReason, previewKind } from '@/components/shared/document-preview';
import { DocumentBadges, DocumentNotices } from '@/components/knowledge/document-notices';
import { DocumentTrustActions, downloadAction } from '@/components/knowledge/document-trust';
import { useFileDownload } from '@/components/files/file-actions';
import { FileViewer } from '@/components/files/file-viewer';
import { READ_BY } from '@/components/knowledge/document-sheet';
import { blockById, DocumentText, RemovedTextSwitch, textBoxes } from '@/components/knowledge/document-text';
import { MimeIcon } from '@/components/knowledge/knowledge-meta';
import { useLeaveOut } from '@/components/knowledge/leave-out';
import { PageStepper } from '@/components/knowledge/page-stepper';
import { useFile } from '@/hooks/file-queries';
import { useItem, useItemPieces, useItemText } from '@/hooks/knowledge-queries';
import { mimeLabel, plural, shortDate } from '@/lib/format';
import type { ItemText, ItemTextBlock } from '@/lib/types/knowledge';

/** The original's pages one at a time, with the text's highlights on the page shown. A Word file or deck shows the PDF it
 * was drawn into, when it was; else the viewer says it shows PDFs and images and the text stays on the right. */
function Original({ fileId, text, page, onPage, selected, lit, onSelect, stepper }: { fileId: string; text: ItemText | undefined; page: number; onPage: (n: number) => void; selected: string | null; lit: string[]; onSelect: (key: string) => void; stepper: boolean }) {
  const file = useFile(fileId);
  // The pager turns the text's pages, so a file that is not drawn has it too.
  const pages = documentCore.stepPages(text);
  if (file.isError) return <p className="rounded-lg border p-6 text-sm text-muted-foreground">The original could not be shown. Download it to open it.</p>;
  if (!file.data) return <Skeleton className="h-[min(78vh,960px)] w-full rounded-lg" data-testid="document-original-loading" />;
  return (
    <div className="flex flex-col gap-2">
      {stepper && pages > 1 && <PageStepper page={page} pages={pages} onPage={onPage} />}
      <FileViewer file={file.data} boxes={text ? textBoxes(text) : []} selected={selected} lit={lit} onSelect={onSelect} page={pages > 1 ? page : undefined} />
    </div>
  );
}

/**
 * One knowledge document: the original on the left, what was read from it on the right, section by section.
 * Choosing a paragraph turns to its page and highlights its lines; choosing a highlight selects its paragraph.
 * `?page=` opens at a cited page, and `?piece=` selects the paragraph that passage of the current version is in.
 */
export default function KnowledgeDocumentPage() {
  const { itemId } = useParams<{ itemId: string }>();
  const address = useSearchParams();
  const asked = Math.max(1, Math.floor(Number(address.get('page'))) || 1);
  // A found passage's link names it (`?piece=`): its paragraph is selected in the page's own text, as a card's claim is.
  const askedPiece = Math.floor(Number(address.get('piece'))) || 0;
  const askedPage = address.get('page') !== null;
  const item = useItem(itemId);
  const leaveOut = useLeaveOut(item.data?.sourceId);
  const download = useFileDownload();
  const [page, setPage] = React.useState(asked);
  const router = useRouter();
  const pathname = usePathname();
  // The page is part of the address, so a reload or a shared link opens the same page.
  const goTo = React.useCallback(
    (n: number) => {
      setPage(n);
      router.replace(`${pathname}?page=${n}`, { scroll: false });
    },
    [pathname, router],
  );
  // The text is asked for only once the item answers, so a document the person cannot see makes one request, not two.
  const [removed, setRemoved] = React.useState(false);
  const text = useItemText(itemId, page, !!item.data, removed);
  // The words to find on the page: a claim's quote, held by one paragraph, or a passage, which shares a run of words with it.
  const [wanted, setWanted] = React.useState<{ words: string; passage?: boolean } | null>(null);
  const [selected, setSelected] = React.useState<string | null>(null);
  // The chunk the link names, kept while its pages are turned; choosing another paragraph lets go of it.
  const [cited, setCited] = React.useState<{ itemId: string; words: string; page: number; pageEnd: number } | null>(null);
  const chunk = cited?.itemId === itemId && page >= cited.page && page <= cited.pageEnd ? cited : null;
  const lit = React.useMemo(
    () => (chunk && text.data && !text.isPlaceholderData ? documentCore.passageBlocks(text.data.sections.flatMap((s) => s.blocks.filter((b) => !b.removed)), chunk.words) : []),
    [chunk, text.data, text.isPlaceholderData],
  );
  React.useEffect(() => {
    // Select the paragraph once the page it is on has been read (not the page before it).
    const data = text.data;
    if (!wanted || !data) return;
    const blocks = data.sections.flatMap((sec) => sec.blocks.filter((b) => !b.removed));
    const target = wanted.passage ? documentCore.passageTarget(blocks, wanted.words, text.isPlaceholderData) : documentCore.claimTarget(blocks, wanted.words, text.isPlaceholderData);
    if (target.state === 'wait') return;
    if (target.id) setSelected(target.id);
    setWanted(null);
  }, [wanted, text.data, text.isPlaceholderData]);
  const wide = useWide();
  // Set once the person picks a tab; until then a drawn original opens first (see `view` below).
  const [picked, setView] = React.useState<string | null>(null);
  // The passage itself comes from the document's passages, on the page of that list holding it.
  const pieces = useItemPieces(itemId, '', askedPiece > 0 && !!item.data, askedPiece || undefined);
  const passage = askedPiece > 0 ? pieces.rows.find((c) => c.pieceNumber === askedPiece) : undefined;
  const opened = React.useRef<string | null>(null);
  React.useEffect(() => {
    // Once for each link: turning the pages afterwards does not select the passage again.
    const link = `${itemId}:${askedPiece}`;
    if (!passage || opened.current === link) return;
    opened.current = link;
    if (!askedPage && passage.page) setPage(passage.page);
    setWanted({ words: passage.text, passage: true });
    const first = passage.page ?? 1;
    setCited({ itemId, words: passage.text, page: first, pageEnd: passage.pageEnd ?? first });
    setView('text');
  }, [passage, itemId, askedPiece, askedPage]);
  React.useEffect(() => {
    setPage(asked);
  }, [asked, itemId]);
  // A page past the last (an old link, ?page=999) is answered as the last; follow it so the original matches.
  const answered = text.data?.page;
  React.useEffect(() => {
    if (answered != null && answered !== page && !text.isPlaceholderData) setPage(answered);
  }, [answered, page, text.isPlaceholderData]);

  const stepPages = documentCore.stepPages(text.data);
  // Arrow keys and Page Up and Down turn the pages from anywhere on the page except a field, a tab or a divider.
  React.useEffect(() => {
    if (stepPages < 2) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.metaKey || e.ctrlKey || e.altKey || e.shiftKey) return;
      if ((e.target as HTMLElement | null)?.closest('input, textarea, select, [contenteditable="true"], [role="tab"], [role="separator"], [role="slider"]')) return;
      const step = e.key === 'ArrowRight' || e.key === 'PageDown' ? 1 : e.key === 'ArrowLeft' || e.key === 'PageUp' ? -1 : 0;
      if (!step || page + step < 1 || page + step > stepPages) return;
      e.preventDefault();
      goTo(page + step);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [stepPages, page, goTo]);

  if (item.isPending) return <PageLayout title="Document" backHref="/data/knowledge"><PageSkeleton tableRows={6} showToolbar={false} /></PageLayout>;
  if (item.isError && item.error instanceof ApiError && (item.error.status === 403 || item.error.status === 404))
    return (
      <PageLayout title="Document" backHref="/data/knowledge">
        <p className="rounded-lg border p-6 text-sm" data-testid="document-refused" role="alert" data-not-found={item.error.status === 404 ? `/v1/items/${itemId}` : undefined}>
          {documentCore.refusal(item.error.status)}
        </p>
      </PageLayout>
    );
  if (item.isError)
    return (
      <PageLayout title="Document" backHref="/data/knowledge">
        <QueryError what="this document" onRetry={() => item.refetch()} retrying={item.isFetching} error={item.error} back={{ label: 'Back to knowledge bases', href: '/data/knowledge' }} />
      </PageLayout>
    );

  const it = item.data;
  const t = text.data;
  const readBy = [...new Set((t?.pages ?? []).map((p) => p.readBy).filter((r) => r !== 'none'))];
  // The original is drawn from a rendition (a PDF) when a Word file or deck has one.
  // Pages, a page's boxes and the page turner exist only for a file drawn as pages; text, markdown and tables have none of them.
  const kind = previewKind(t?.renditionId ? 'application/pdf' : it.mimeType, it.path);
  const drawn = drawnAsPages(kind);
  // At phone width the original sits behind a tab, so opening on the text left a phone with no viewer. A drawn original opens
  // first; an office file opens on its text, because its drawing is a rendition that only arrives with the text. A web
  // page's original is its code, so at every width it opens on the text with the code behind the tab.
  const webPage = isWebPage(it.mimeType, it.path);
  const view = picked ?? (it.fileId && !webPage && previewKind(it.mimeType, it.path) !== 'none' ? 'original' : 'text');
  const choose = (b: ItemTextBlock) => {
    setCited(null);
    // Choosing the chosen paragraph again clears it, so Enter then Space leaves nothing selected.
    if (selected === b.id) return setSelected(null);
    setSelected(b.id);
    if (b.page) goTo(b.page);
    // At phone width the original is on another tab: say the page turned there, with a way to see it.
    if (!wide && drawn && b.page && b.page !== page) toast.message(`The original turned to page ${b.page}`, { action: { label: 'Show', onClick: () => setView('original') } });
  };
  // A card's claim opens the paragraph holding its words: the page first, then the paragraph on that page's text.
  const openClaim = (claim: { page: number | null; quote: string }) => {
    if (claim.page) goTo(claim.page);
    setCited(null);
    setWanted({ words: claim.quote });
    setView('text');
  };
  const fromBox = (key: string) => {
    if (!t || !blockById(t, key)) return;
    setCited(null);
    setSelected((cur) => (cur === key ? null : key));
  };
  const facts = [mimeLabel(it.mimeType), it.pageCount ? plural(it.pageCount, 'page') : null, it.version && it.version !== 'v0' ? `version ${it.version}` : null, it.modifiedAt ? `changed ${shortDate(it.modifiedAt)}` : null].filter(Boolean).join(' · ');

  const originalPane = it.fileId ? <Original fileId={t?.renditionId ?? it.fileId} text={t} page={page} onPage={goTo} selected={selected} lit={lit} onSelect={fromBox} stepper={wide} /> : <p className="rounded-lg border p-6 text-sm text-muted-foreground">This document has no original file; its text is on the right.</p>;
  const textPane = (
          text.isError ? (
            <QueryError what="the text read from this document" onRetry={() => text.refetch()} retrying={text.isFetching} error={text.error} />
          ) : !t ? (
            <div className="flex flex-col gap-3" data-testid="document-text-loading">
              <Skeleton className="h-5 w-40" />
              <Skeleton className="h-20" />
              <Skeleton className="h-20" />
            </div>
          ) : (
            <div className="flex flex-col gap-3">
              {chunk && chunk.pageEnd > chunk.page && (
                <div className="flex flex-wrap items-center gap-2 text-sm text-muted-foreground" data-testid="chunk-pages">
                  {page > chunk.page && (
                    <>
                      <span>This chunk starts on page {chunk.page}.</span>
                      <Button variant="outline" size="sm" onClick={() => goTo(chunk.page)}>Go back</Button>
                    </>
                  )}
                  {page < chunk.pageEnd && (
                    <>
                      <span>This chunk continues on page {page + 1}.</span>
                      <Button variant="outline" size="sm" onClick={() => goTo(page + 1)}>Continue</Button>
                    </>
                  )}
                </div>
              )}
              <RemovedTextSwitch text={t} shown={removed} onShown={setRemoved} />
              <DocumentText text={t} selected={selected} lit={lit} onSelect={choose} drawn={drawn} leaveOut={leaveOut.offer} />
            </div>
          )
  );

  return (
    <PageLayout
      icon={<MimeIcon mime={it.mimeType} />}
      title={it.title}
      recordName={it.title}
      backHref="/data/knowledge"
      description={
        <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <span>{facts}</span>
          <DocumentBadges item={it} />
          <Link href={`/data/sources/${it.sourceId}`} className="inline-flex items-center gap-1 rounded-md hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
            <Folder className="size-3.5" /> {it.sourceName}
          </Link>
          {readBy.length > 0 && (
            <span className="flex flex-wrap items-center gap-1" data-testid="document-read-by">
              Read by
              {readBy.map((r) => (
                <Badge key={r} variant="outline" className={r === 'model' ? 'gap-1 border-success/40 font-normal text-success-text' : 'gap-1 font-normal'}>
                  {r === 'model' ? <Sparkles className="size-3" /> : <Type className="size-3" />} {r === 'model' ? 'A model' : READ_BY[r] ?? r}
                </Badge>
              ))}
            </span>
          )}
        </span>
      }
      actions={
        <div className="flex flex-wrap gap-2">
          <DocumentTrustActions item={it} more={it.fileId ? [downloadAction(download, it.fileId, it.path.split('/').pop() ?? it.title)] : []} />
        </div>
      }
    >
      <DocumentNotices item={it} />
      {leaveOut.dialog}
      <DocumentCard itemId={itemId} sourceId={it.sourceId} onOpen={openClaim} />
      {!wide && it.fileId && kind === 'none' && view === 'text' && (
        <p className="rounded-lg border p-3 text-sm text-muted-foreground" data-testid="document-undrawn-note">{noPreviewReason(it.mimeType, it.path)}</p>
      )}
      {wide && !webPage ? (
        <SplitView id="knowledge-document" bare defaultLeft={45} leftMin="30" rightMin="35" left={originalPane} right={textPane} />
      ) : (
        <Tabs value={view} onValueChange={setView} data-testid="document-switch" className={stepPages > 1 ? 'pb-24' : undefined}>
          <TabsList className="w-full">
            <TabsTrigger value="text" className="flex-1">
              Text
            </TabsTrigger>
            <TabsTrigger value="original" className="flex-1">
              Original
            </TabsTrigger>
          </TabsList>
          <TabsContent value="text" className="pt-3">
            {textPane}
          </TabsContent>
          <TabsContent value="original" className="pt-3">
            {originalPane}
          </TabsContent>
        </Tabs>
      )}
      {!wide && stepPages > 1 && <PageStepper page={page} pages={stepPages} onPage={goTo} floating />}
    </PageLayout>
  );
}
