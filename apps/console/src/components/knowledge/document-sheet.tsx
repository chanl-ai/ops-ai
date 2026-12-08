'use client';

import * as React from 'react';
import Link from 'next/link';
import { AlertTriangle, BadgeCheck, BookOpen, Copy, ExternalLink, History, MinusCircle, PauseCircle, Search, Trash2, UserRound } from 'lucide-react';

import { FileDownloadButton } from '@/components/files/file-actions';
import { DetailSheet, type DetailSheetNavigation } from '@/components/shared/detail-sheet';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { DialogShell } from '@/components/shared/dialog-shell';
import { FieldRow, FieldSectionLabel } from '@/components/shared/field-row';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { QueryError } from '@/components/shared/query-states';
import { useItemPieces } from '@/hooks/knowledge-queries';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { bytes, count, mimeLabel, plural, shortDate, dateOnly } from '@/lib/format';
import type { CitedPiece, ItemWithDetail } from '@/lib/types/knowledge';
import { cn } from '@/lib/utils';

import { PRESET_LABEL, STRATEGY_LABEL } from '@/components/sources/ingest-meta';

import { ERROR_CLASS_LABEL, FreshnessBadge, ItemStatusBadge, MimeIcon, SensitivityBadge } from './knowledge-meta';

export const READ_BY: Record<string, string> = { text: 'Text', ocr: 'OCR', mixed: 'Mixed: text and OCR', model: 'Read by a model' };
/** The document view of an item, opened at `page` when a citation names one. */
export const documentHref = (id: string, page?: number) => `/data/knowledge/documents/${id}${page ? `?page=${page}` : ''}`;
const BLOCK_WORD: Record<string, [string, string]> = { title: ['title', 'titles'], heading: ['heading', 'headings'], paragraph: ['paragraph', 'paragraphs'], table: ['table', 'tables'], list: ['list', 'lists'], image: ['image', 'images'] };

/** A page's kept blocks in words, such as "1 title, 2 headings, 6 paragraphs". */
const blocksText = (blocks: Record<string, number>) =>
  Object.entries(blocks)
    .map(([k, n]) => plural(n, BLOCK_WORD[k]?.[0] ?? k, BLOCK_WORD[k]?.[1]))
    .join(', ') || 'No text';

/** What search matches a piece as, counted by kind: "1 piece · 3 questions". */
function unitsText(units: { kind: string }[]) {
  const by = units.reduce<Record<string, number>>((m, u) => ({ ...m, [u.kind]: (m[u.kind] ?? 0) + 1 }), {});
  const word: Record<string, [string, string]> = { self: ['passage', 'passages'], text: ['passage', 'passages'], child: ['child', 'children'], question: ['question', 'questions'], faq: ['FAQ pair', 'FAQ pairs'] };
  return Object.entries(by).map(([k, n]) => plural(n, word[k]?.[0] ?? k, word[k]?.[1])).join(' · ') || 'Its text';
}

const VERSION_TONE = { current: 'border-success/40 text-success-text', superseded: 'text-muted-foreground', scheduled: 'border-blue-200 text-blue-700 dark:border-blue-900 dark:text-blue-300' } as const;
const VERSION_LABEL = { current: 'In force', superseded: 'Superseded', scheduled: 'Scheduled' } as const;

/** One document or source item, all from `GET /v1/items/{id}`: the reading page by page, its pieces with what each is searched as, its questions, metadata and versions. */
export function DocumentSheet({
  open,
  item,
  loading,
  error,
  onOpenChange,
  navigation,
  owners,
  busy,
  onVerify,
  onSetOwner,
  onDelete,
  onOpenItem,
  page,
  piece,
}: {
  open: boolean;
  item?: ItemWithDetail;
  loading: boolean;
  error?: string;
  onOpenChange: (open: boolean) => void;
  navigation?: DetailSheetNavigation;
  owners: string[];
  busy: boolean;
  onVerify: (verified: boolean) => void;
  onSetOwner: (owner: string) => Promise<unknown>;
  /** Deletes the document; the sheet closes when it resolves. */
  onDelete: () => Promise<unknown>;
  /** Opens another item in this sheet, such as an earlier version. */
  onOpenItem?: (id: string) => void;
  /** Opens on the Passages tab at the first passage of this page, marked as the cited page. */
  page?: number;
  /** Opens on the Passages tab at this passage, marked as the cited passage, while the cited version is the item's current one; otherwise `page` decides. */
  piece?: CitedPiece;
}) {
  const [chunkQuery, setChunkQuery] = React.useState('');
  const [ownerOpen, setOwnerOpen] = React.useState(false);
  const [deleteOpen, setDeleteOpen] = React.useState(false);
  const [deleting, setDeleting] = React.useState(false);
  const [owner, setOwner] = React.useState('');
  const [tab, setTab] = React.useState('content');
  // A piece number names a piece of one version; once the document has a newer version it may point elsewhere, so the cited page is shown instead.
  const citedPiece = piece && item && piece.version === item.version ? piece.number : undefined;
  React.useEffect(() => {
    setChunkQuery('');
    setTab(citedPiece || page ? 'pieces' : 'content');
  }, [item?.id, page, citedPiece]);
  const citedRef = React.useRef<HTMLLIElement>(null);
  const cited = citedPiece ?? (page ? item?.detail?.chunks.find((c) => c.page === page)?.pieceNumber : undefined);
  const isCited = (c: { page?: number | null; pieceNumber: number }) => (citedPiece ? c.pieceNumber === citedPiece : !!page && c.page === page);

  const d = item?.detail;
  const synced = item && !['file', 'text'].includes(item.sourceType);
  const questions = (d?.chunks ?? []).flatMap((c) => (c.units ?? []).filter((u) => u.kind === 'question').map((u) => ({ text: u.text, piece: c })));
  const pieces = useItemPieces(item?.id, chunkQuery, open && tab === 'pieces', citedPiece);
  const chunks = pieces.rows;
  // The pieces arrive after the tab opens, so the cited one is scrolled to once its page has loaded.
  React.useEffect(() => {
    if (tab === 'pieces' && cited !== undefined) citedRef.current?.scrollIntoView({ block: 'center' });
  }, [tab, cited, chunks.length]);

  return (
    <>
      <DetailSheet
        open={open}
        onOpenChange={onOpenChange}
        title={item ? <span className="flex items-center gap-2"><MimeIcon mime={item.mimeType} /> <span className="truncate">{item.title}</span></span> : loading ? 'Loading document…' : 'Document'}
        description={item ? <span className="font-mono text-xs">{item.path}</span> : undefined}
        tags={
          item && (
            <>
              <ItemStatusBadge status={item.status} />
              <SensitivityBadge level={item.sensitivity} />
              <FreshnessBadge reviewBy={item.reviewBy} freshness={item.freshness} />
              {item.verified && (
                <Badge variant="outline" className="gap-1 font-normal">
                  <BadgeCheck className="size-3 text-success-text" /> Verified
                </Badge>
              )}
              <Badge variant="outline" className="font-mono text-[11px] font-normal">
                {item.version}
              </Badge>
            </>
          )
        }
        navigation={navigation}
        scrollKey={item?.id}
        testId="document-sheet"
        footerActions={
          item && (
            <>
              <Button size="sm" variant="outline" asChild>
                <Link href={documentHref(item.id, page)}>
                  <BookOpen className="size-3.5" /> Open document
                </Link>
              </Button>
              {item.fileId && <FileDownloadButton fileId={item.fileId} name={item.path.split('/').pop() ?? item.title} label="Download original" />}
              <Button size="sm" variant="outline" disabled={busy} onClick={() => onVerify(!item.verified)}>
                <BadgeCheck className="size-3.5" /> {item.verified ? 'Remove verification' : 'Mark verified'}
              </Button>
              <Button
                size="sm"
                variant="outline"
                disabled={busy}
                onClick={() => {
                  setOwner(item.owner);
                  setOwnerOpen(true);
                }}
              >
                <UserRound className="size-3.5" /> Set owner
              </Button>
              <Button size="sm" variant="outline" disabled={busy} onClick={() => setDeleteOpen(true)} data-testid="document-delete">
                <Trash2 className="size-3.5" /> Delete
              </Button>
            </>
          )
        }
      >
        {error ? (
          <p className="text-sm text-destructive-text">{error}</p>
        ) : !item || !d ? (
          <div className="flex flex-col gap-3">
            <Skeleton className="h-6 w-48" />
            <Skeleton className="h-40" />
            <Skeleton className="h-24" />
          </div>
        ) : (
          <div className="flex flex-col gap-4">
            {item.status === 'failed' && (
              <Alert variant="destructive">
                <AlertTriangle className="size-4" />
                <AlertTitle>{item.error}</AlertTitle>
                <AlertDescription>
                  {item.errorClass ? `${ERROR_CLASS_LABEL[item.errorClass]} error. ` : ''}Fix the file at the source or upload an unlocked copy, then sync the source.
                </AlertDescription>
              </Alert>
            )}
            {item.status === 'held' && item.held && (
              <Alert>
                <PauseCircle className="size-4" />
                <AlertTitle>Held: missing {item.held.missing.join(', ')}</AlertTitle>
                <AlertDescription>
                  {item.held.kbNames.join(', ')} {item.held.kbNames.length === 1 ? 'requires' : 'require'} these fields, so this document is stored but not indexed or searched.
                </AlertDescription>
              </Alert>
            )}
            {item.status === 'excluded' && (
              <Alert>
                <MinusCircle className="size-4" />
                <AlertTitle>{item.excludedBy ?? 'Excluded'}</AlertTitle>
                <AlertDescription>Change the source’s rules to bring it back; the next sync then indexes it.</AlertDescription>
              </Alert>
            )}
            {item.duplicateOf && (
              <Alert>
                <Copy className="size-4" />
                <AlertTitle>Indexed once, as {item.duplicateCopy?.title ?? 'another document'}</AlertTitle>
                <AlertDescription className="flex flex-col items-start gap-2">
                  <p>
                    {item.duplicateCopy
                      ? `The content is identical to the copy in ${item.duplicateCopy.sourceName}, so search returns that one.`
                      : "The content is identical to another document's, so search returns that one."}
                  </p>
                  {onOpenItem && (
                    <Button size="sm" variant="outline" onClick={() => onOpenItem(item.duplicateOf!)}>
                      Open the indexed copy
                    </Button>
                  )}
                </AlertDescription>
              </Alert>
            )}
            {item.versionStatus === 'superseded' && (
              <Alert>
                <History className="size-4" />
                <AlertTitle>Superseded by {item.supersededBy}</AlertTitle>
                <AlertDescription>Kept and searchable only for questions asked as of a date when this version was in force.</AlertDescription>
              </Alert>
            )}
            {item.url && (
              <Button asChild size="sm" variant="outline" className="w-fit">
                <a href={item.url} target="_blank" rel="noreferrer">
                  <ExternalLink className="size-3.5" /> Open at source
                </a>
              </Button>
            )}
            <Tabs value={tab} onValueChange={setTab}>
              <TabsList>
                <TabsTrigger value="content">Content</TabsTrigger>
                <TabsTrigger value="pieces">
                  Passages <span className="ml-1 text-muted-foreground">{d.chunks.length}</span>
                </TabsTrigger>
                <TabsTrigger value="questions">
                  Questions <span className="ml-1 text-muted-foreground">{questions.length}</span>
                </TabsTrigger>
                <TabsTrigger value="metadata">Metadata</TabsTrigger>
                <TabsTrigger value="history">
                  Versions <span className="ml-1 text-muted-foreground">{d.versions.length}</span>
                </TabsTrigger>
              </TabsList>

              <TabsContent value="content" className="flex flex-col gap-3 pt-3">
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted-foreground">
                  {item.pageCount && <span>{item.pageCount} pages</span>}
                  <span>
                    {mimeLabel(item.mimeType)} · {bytes(item.sizeBytes)}
                  </span>
                  <span>Modified at source {shortDate(item.modifiedAt)}</span>
                  <span>From {item.sourceName}</span>
                </div>
                {item.settingsUsed && (
                  <div className="flex flex-col">
                    <FieldRow label="Settings used" value={`${PRESET_LABEL[item.settingsUsed.preset as keyof typeof PRESET_LABEL] ?? item.settingsUsed.preset} · ${item.settingsUsed.strategies.map((x) => STRATEGY_LABEL[x as keyof typeof STRATEGY_LABEL] ?? x).join(', ')}`} />
                    <FieldRow label="Split under" value={item.settingsUsed.current ? 'The source’s current settings' : 'Earlier settings; it is split again on the next rebuild'} />
                  </div>
                )}
                {item.reading ? (
                  <div className="flex flex-col gap-1.5" data-testid="item-reading">
                    <p className="text-sm font-medium">
                      The reading · OCR {item.reading.ocr}
                      {item.reading.readerVersion ? <span className="font-normal text-muted-foreground"> · {item.reading.readerVersion}</span> : null}
                    </p>
                    <div className="rounded-md border">
                      <Table>
                        <TableHeader>
                          <TableRow>
                            <TableHead>Page</TableHead>
                            <TableHead>Read by</TableHead>
                            <TableHead>Blocks</TableHead>
                            <TableHead className="text-right">Removed by cleaning</TableHead>
                          </TableRow>
                        </TableHeader>
                        <TableBody>
                          {item.reading.pages.map((pg) => (
                            <TableRow key={pg.number}>
                              <TableCell className="tabular-nums">{pg.number}</TableCell>
                              <TableCell>
                                <Badge variant="outline" className="font-normal">
                                  {READ_BY[pg.readBy ?? ''] ?? pg.readBy ?? 'Text'}
                                  {pg.ocrConfidence !== undefined ? ` · ${pg.ocrConfidence.toFixed(2)}` : ''}
                                </Badge>
                              </TableCell>
                              <TableCell className="text-xs whitespace-normal">{blocksText(pg.blocks)}</TableCell>
                              <TableCell className="text-right text-xs tabular-nums">{pg.removedChars ? `${count(pg.removedChars)} characters` : 'Nothing'}</TableCell>
                            </TableRow>
                          ))}
                        </TableBody>
                      </Table>
                    </div>
                  </div>
                ) : (
                  <p className="text-xs text-muted-foreground" data-testid="item-no-reading">
                    No page-by-page reading is kept for this item: it has no file, or its reading is not finished. The text below is what was indexed.
                  </p>
                )}
                <article className="text-sm">
                  {d.content.split('\n').map((line, i) =>
                    line.startsWith('# ') ? (
                      <h2 key={i} className="mt-2 text-base font-semibold">
                        {line.slice(2)}
                      </h2>
                    ) : line.startsWith('## ') ? (
                      <h3 key={i} className="mt-4 text-sm font-semibold">
                        {line.slice(3)}
                      </h3>
                    ) : line.startsWith('|') ? (
                      <pre key={i} className="overflow-x-auto font-mono text-[11px]">
                        {line}
                      </pre>
                    ) : line ? (
                      <p key={i} className="my-1.5 leading-relaxed">
                        {line}
                      </p>
                    ) : null,
                  )}
                </article>
              </TabsContent>

              <TabsContent value="pieces" className="flex flex-col gap-2 pt-3">
                <div className="relative">
                  <Search className="pointer-events-none absolute top-2 left-2.5 size-3.5 text-muted-foreground" />
                  <Input value={chunkQuery} onChange={(e) => setChunkQuery(e.target.value)} placeholder="Search within passages" className="h-8 pl-8" aria-label="Search within passages" />
                </div>
                {pieces.hasPreviousPage && (
                  <Button variant="ghost" size="sm" className="self-start" disabled={pieces.isFetchingPreviousPage} onClick={() => void pieces.fetchPreviousPage()}>
                    Show earlier
                  </Button>
                )}
                <ol className="divide-y" data-testid="item-pieces">
                  {chunks.map((c) => (
                    <li
                      key={c.index}
                      ref={c.pieceNumber === cited ? citedRef : undefined}
                      className={cn('flex flex-col gap-1.5 py-3', isCited(c) && '-mx-2 rounded-md bg-primary/5 px-2')}
                      data-testid={isCited(c) ? (citedPiece ? 'cited-piece' : 'cited-page-chunk') : undefined}
                    >
                      <div className="flex flex-wrap items-center gap-2 text-[11px] text-muted-foreground">
                        <span className="font-mono">#{c.pieceNumber}</span>
                        <span>{c.location}</span>
                        <span className="tabular-nums">{c.tokens} tokens</span>
                        {isCited(c) && <Badge className="h-4 px-1 text-[10px]">{citedPiece ? 'Cited passage' : 'Cited page'}</Badge>}
                      </div>
                      <p className="text-xs leading-relaxed whitespace-pre-wrap">{c.text}</p>
                      <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
                        <span className="text-muted-foreground">Searched as</span>
                        <span>{unitsText(c.units ?? [])}</span>
                        {Object.entries(c.metadata ?? {})
                          .filter(([, v]) => v)
                          .map(([k, v]) => (
                          <Badge key={k} variant="outline" className="h-5 px-1.5 font-mono text-[10px] font-normal">
                            {k}: {String(v)}
                          </Badge>
                        ))}
                      </div>
                    </li>
                  ))}
                  {pieces.isPending && [0, 1, 2].map((i) => <Skeleton key={i} className="my-3 h-12 w-full" />)}
                  {!pieces.isPending && !pieces.isError && chunks.length === 0 && <li className="py-6 text-center text-sm text-muted-foreground">{chunkQuery ? 'No passage matches.' : 'No passages yet.'}</li>}
                </ol>
                {pieces.isError && <QueryError what="passages" error={pieces.error} onRetry={() => pieces.refetch()} retrying={pieces.isFetching} />}
                {pieces.hasNextPage && (
                  <div className="flex justify-center">
                    <LoadingButton variant="ghost" size="sm" isLoading={pieces.isFetchingNextPage} onClick={() => void pieces.fetchNextPage()} data-testid="item-pieces-more">
                      Show more
                    </LoadingButton>
                  </div>
                )}
              </TabsContent>

              <TabsContent value="questions" className="flex flex-col gap-2 pt-3">
                {questions.length ? (
                  <ol className="divide-y" data-testid="item-questions">
                    {questions.map((q, i) => (
                      <li key={i} className="flex flex-col gap-0.5 py-2.5">
                        <span className="text-sm">{q.text}</span>
                        <span className="text-xs text-muted-foreground">
                          Passage #{q.piece.pieceNumber} · {q.piece.location}
                        </span>
                      </li>
                    ))}
                  </ol>
                ) : (
                  <p className="py-6 text-center text-sm text-muted-foreground" data-testid="item-no-questions">
                    No questions. Likely questions are off for {item.sourceName}, or its passages are still waiting for them.
                  </p>
                )}
              </TabsContent>

              <TabsContent value="metadata" className="flex flex-col pt-1">
                <FieldSectionLabel>Governance</FieldSectionLabel>
                <FieldRow label="Owner" value={item.owner} />
                <FieldRow label="Version" value={item.version} mono />
                <FieldRow label="Effective" value={dateOnly(item.effectiveDate)} />
                <FieldRow label="Supersedes" value={item.supersedes} />
                <FieldRow label="Review by" value={dateOnly(item.reviewBy)} />
                <FieldRow label="Collection" value={item.collection} />
                <FieldSectionLabel>Mapped from the source</FieldSectionLabel>
                {Object.entries(item.metadata).map(([k, val]) => (
                  <FieldRow key={k} label={k} value={val} mono />
                ))}
                <FieldRow label="External id" value={item.externalId} mono />
                <FieldRow label="Content digest" value={item.digest} mono />
                {item.alsoIn?.length ? <FieldRow label="Also in" value={item.alsoIn.map((a) => `${a.title} (${a.sourceName})`).join(', ')} /> : null}
                <FieldSectionLabel>Tags</FieldSectionLabel>
                <div className="flex flex-col gap-1 px-1">
                  {item.tags.length > 0 ? (
                    <div className="flex flex-wrap gap-1">
                      {item.tags.map((t) => (
                        <Badge key={t} variant="secondary" className="font-normal">
                          {t}
                        </Badge>
                      ))}
                    </div>
                  ) : (
                    <p className="text-xs text-muted-foreground">No tags</p>
                  )}
                  {synced && <p className="text-xs text-muted-foreground">Mapped from the source; change them in the source’s settings.</p>}
                </div>
                <FieldSectionLabel>Who can see this document</FieldSectionLabel>
                <div className="flex flex-wrap gap-1 px-1">
                  {item.acl.map((p) => (
                    <Badge key={p} variant="outline" className="font-mono text-[11px] font-normal">
                      {p}
                    </Badge>
                  ))}
                </div>
              </TabsContent>

              <TabsContent value="history" className="flex flex-col gap-3 pt-3">
                <FieldSectionLabel>Versions</FieldSectionLabel>
                <div className="rounded-md border" data-testid="version-history">
                  <Table>
                    <TableHeader>
                      <TableRow>
                        <TableHead>Version</TableHead>
                        <TableHead>Effective</TableHead>
                        <TableHead>Status</TableHead>
                        <TableHead className="hidden sm:table-cell">Digest</TableHead>
                        <TableHead />
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {d.versions.map((ver) => (
                        <TableRow key={ver.itemId} className={cn(ver.itemId === item.id && 'bg-muted/40')}>
                          <TableCell className="font-mono text-xs">{ver.version}</TableCell>
                          <TableCell className="whitespace-nowrap">{dateOnly(ver.effectiveDate)}</TableCell>
                          <TableCell>
                            <Badge variant="outline" className={cn('font-normal', VERSION_TONE[ver.status])}>
                              {VERSION_LABEL[ver.status]}
                              {ver.supersededBy ? ` by ${ver.supersededBy}` : ''}
                            </Badge>
                          </TableCell>
                          <TableCell className="hidden font-mono text-xs text-muted-foreground sm:table-cell">{ver.digest}</TableCell>
                          <TableCell className="text-right">
                            {ver.itemId === item.id ? (
                              <span className="text-xs text-muted-foreground">Open</span>
                            ) : (
                              onOpenItem && (
                                <Button variant="ghost" size="sm" className="h-7" onClick={() => onOpenItem(ver.itemId)}>
                                  Open
                                </Button>
                              )
                            )}
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </div>
              </TabsContent>
            </Tabs>
          </div>
        )}
      </DetailSheet>
      <DeleteDialog
        open={deleteOpen}
        onOpenChange={setDeleteOpen}
        entityType="document"
        entityName={item?.title}
        isLoading={deleting}
        testIdPrefix="document"
        description={
          item?.sourceType === 'tool'
            ? 'It leaves search in every knowledge base its source feeds. The next sync skips it until you lift it under Removed addresses on the source’s Sync history tab.'
            : 'It leaves search in every knowledge base its source feeds, and the source no longer holds the file. Add the file again to bring it back.'
        }
        onConfirm={async () => {
          setDeleting(true);
          try {
            await onDelete();
            setDeleteOpen(false);
          } finally {
            setDeleting(false);
          }
        }}
      />

      <DialogShell
        open={ownerOpen}
        onOpenChange={setOwnerOpen}
        size="sm"
        title="Set owner"
        description="The owner is asked to review this document when it goes stale."
        footer={
          <div className="flex w-full justify-end gap-2">
            <Button variant="outline" onClick={() => setOwnerOpen(false)} disabled={busy}>
              Cancel
            </Button>
            <LoadingButton
              isLoading={busy}
              disabled={!owner || owner === item?.owner}
              onClick={async () => {
                await onSetOwner(owner);
                setOwnerOpen(false);
              }}
            >
              Save owner
            </LoadingButton>
          </div>
        }
      >
        <FormField id="doc-owner" label="Owner">
          <Select value={owner} onValueChange={setOwner}>
            <SelectTrigger id="doc-owner" className="w-full">
              <SelectValue placeholder="Choose an owner" />
            </SelectTrigger>
            <SelectContent>
              {Array.from(new Set([...owners, ...(item ? [item.owner] : [])])).map((o) => (
                <SelectItem key={o} value={o}>
                  {o}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </FormField>
      </DialogShell>
    </>
  );
}
