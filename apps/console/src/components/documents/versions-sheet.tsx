'use client';

import * as React from 'react';
import { EditorContent } from '@tiptap/react';
import { ArrowLeft } from 'lucide-react';
import { toast } from 'sonner';

import { DetailSheet } from '@/components/shared/detail-sheet';
import type { MenuBridge } from '@/components/shared/rich-text-editor/extensions';
import { QueryError } from '@/components/shared/query-states';
import { RestoreVersionDialog, VersionTimeline, VersionTimelineItem } from '@/components/shared/version-history';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { useLayouts } from '@/hooks/deck-queries';
import { isMocked, isOffered, useRestore, useVersion, useVersions, useWrittenItem } from '@/hooks/written-queries';
import { relativeTime } from '@/lib/format';
import type { VersionRow, WrittenItem } from '@/lib/types/written';
import { slidesOf } from '@/lib/written/deck';
import { factsOf } from '@/lib/written/facts';
import { goBack } from '@/lib/written/restore';

import { SlideDrawing } from './slide-drawing';
import { useDocumentEditor } from './use-document-editor';

const PAGE_SIZE = 20;
const who = (v: Pick<VersionRow, 'by' | 'alsoByYou'>) => (v.by === 'you' ? 'You' : v.alsoByYou ? 'Assistant and you' : 'Assistant');
const nothing = () => {};
const unsaved = () => toast.error('Your last change is not saved yet', { description: 'Save it or settle it first, then restore.' });

/** An earlier version of a deck, slide after slide. */
function OldSlides({ item }: { item: WrittenItem }) {
  const layouts = useLayouts();
  if (!layouts.data) return layouts.isError ? <QueryError what="this version" onRetry={() => void layouts.refetch()} retrying={layouts.isFetching} error={layouts.error} /> : <Skeleton className="h-64 w-full" />;
  return (
    <ol className="flex flex-col gap-3" data-testid="version-slides">
      {slidesOf(item, layouts.data).map((slide, i) => (
        <li key={slide.key} className="overflow-hidden rounded-lg border">
          <SlideDrawing slide={slide} layouts={layouts.data} title={item.title} number={i + 1} theme={item.theme} facts={factsOf(item)} />
        </li>
      ))}
    </ol>
  );
}

/** An earlier version as it read then; nothing in it can be changed. */
function OldText({ item }: { item: WrittenItem }) {
  const slash = React.useRef<MenuBridge | null>(null);
  const editor = useDocumentEditor({ ...item, mayEdit: false }, { mayEdit: false, slash, onLink: nothing, onToolbar: nothing, onPictures: nothing });
  return (
    <div className="rounded-lg border bg-card" data-word-letters="" data-testid="version-text">
      <EditorContent editor={editor} />
    </div>
  );
}

/**
 * The versions of a document, newest first: who made each and when, one to read, and restoring it, which adds a new
 * version. `save` stores what is still typed, so a restore never goes over text the person has not seen listed.
 */
export function VersionsSheet({ item, open, onOpenChange, save }: { item: WrittenItem; open: boolean; onOpenChange: (open: boolean) => void; save: () => Promise<boolean> }) {
  const [page, setPage] = React.useState(1);
  const [reading, setReading] = React.useState<VersionRow | null>(null);
  const [target, setTarget] = React.useState<{ version: number; note: string; newest: number; baseRevision: number } | null>(null);
  const list = useVersions(item.id, { page, pageSize: PAGE_SIZE }, open);
  const old = useVersion(item.id, open ? (reading?.version ?? null) : null);
  const current = useWrittenItem(item.id, 0, open);
  const restore = useRestore(item.id);
  const rows = list.data?.data;
  const newest = current.data?.version ?? item.version;
  const behind = page === 1 && !!rows?.[0] && !!newest && rows[0].version < newest;
  const mayRestore = isOffered('restore') && item.can?.restore.ok !== false;

  const ask = async (v: VersionRow) => {
    if (!(await save())) return void unsaved();
    const { data } = await current.refetch();
    if (!data?.version) return void toast.error('Couldn’t check the newest version', { description: 'Try again.' });
    setTarget({ version: v.version, note: v.line, newest: data.version, baseRevision: data.revision });
  };
  // Also what the notice's Undo does, pressed after more may have been typed.
  const run = async (version: number, baseRevision: number) => {
    try {
      const done = await goBack(save, () => restore.mutateAsync({ version, baseRevision }));
      if (!done) return void unsaved();
      setReading(null);
      setPage(1);
      if (done.version === done.previousVersion) return void toast(`Version ${version} reads the same as now`);
      toast.success(`Restored as v${done.version}`, { action: { label: 'Undo', onClick: () => void run(done.previousVersion, done.revision) } });
    } catch (e) {
      toast.error('Couldn’t restore', { description: (e as Error).message });
    }
  };
  const restoreButton = (v: VersionRow) =>
    mayRestore &&
    !v.current && (
      <Button variant="outline" size="sm" onClick={() => void ask(v)} data-testid={`version-restore-${v.version}`}>
        Restore
      </Button>
    );

  return (
    <>
      <DetailSheet
        open={open}
        onOpenChange={(o) => {
          if (!o) setReading(null);
          onOpenChange(o);
        }}
        title={reading ? `Version ${reading.version}` : 'Versions'}
        description={reading ? `${who(reading)} · ${relativeTime(reading.at)}` : item.title}
        tags={isMocked('versions') ? <Badge variant="outline">Mocked</Badge> : undefined}
        footerActions={reading ? restoreButton(reading) : undefined}
        scrollKey={reading?.version ?? 'list'}
        testId="versions-sheet"
      >
        {reading ? (
          <div className="flex flex-col gap-3">
            <Button variant="ghost" size="sm" className="self-start" onClick={() => setReading(null)} data-testid="versions-back">
              <ArrowLeft className="size-4" aria-hidden /> All versions
            </Button>
            {old.data ? item.kind === 'deck' ? <OldSlides key={old.data.version} item={old.data} /> : <OldText key={old.data.version} item={old.data} /> : old.isError ? <QueryError what="this version" onRetry={() => void old.refetch()} retrying={old.isFetching} error={old.error} /> : <Skeleton className="h-64 w-full" />}
          </div>
        ) : list.isPending ? (
          <div className="flex flex-col gap-3" role="status" aria-label="Loading versions">
            <Skeleton className="h-16 w-full" />
            <Skeleton className="h-16 w-full" />
            <Skeleton className="h-16 w-full" />
          </div>
        ) : !rows ? (
          <QueryError what="versions" onRetry={() => void list.refetch()} retrying={list.isFetching} error={list.error} />
        ) : (
          <div className="flex flex-col gap-3">
            {behind && (
              <Alert>
                <AlertDescription className="flex items-center justify-between gap-2">
                  A newer version exists
                  <Button variant="outline" size="sm" onClick={() => void list.refetch()}>
                    Reload
                  </Button>
                </AlertDescription>
              </Alert>
            )}
            <VersionTimeline testId="versions-list">
              {rows.map((v) => (
                <VersionTimelineItem
                  key={v.version}
                  dot={v.current ? 'current' : 'muted'}
                  testId={`version-${v.version}`}
                  actions={
                    v.current ? (
                      <Badge variant="secondary">Current</Badge>
                    ) : (
                      <>
                        <Button variant="ghost" size="sm" onClick={() => setReading(v)} data-testid={`version-open-${v.version}`}>
                          Open
                        </Button>
                        {restoreButton(v)}
                      </>
                    )
                  }
                >
                  <p className="text-sm font-medium tabular-nums">
                    v{v.version} · {who(v)} · {relativeTime(v.at)}
                  </p>
                  <p className="text-sm text-muted-foreground">{v.line}</p>
                </VersionTimelineItem>
              ))}
            </VersionTimeline>
            {list.data && list.data.pagination.total === 1 && <p className="text-sm text-muted-foreground">No earlier versions</p>}
            {list.data && list.data.pagination.totalPages > 1 && (
              <div className="flex justify-between">
                <Button variant="outline" size="sm" disabled={!list.data.pagination.hasPrev} onClick={() => setPage(page - 1)}>
                  Newer
                </Button>
                <Button variant="outline" size="sm" disabled={!list.data.pagination.hasNext} onClick={() => setPage(page + 1)}>
                  Older
                </Button>
              </div>
            )}
          </div>
        )}
      </DetailSheet>
      <RestoreVersionDialog
        target={target}
        newest={target?.newest ?? 0}
        noun={item.kind === 'deck' ? 'deck' : 'document'}
        restoreConsequence="Nothing is deleted."
        restoring={restore.isPending}
        onClose={() => setTarget(null)}
        onRestore={(version) => run(version, target!.baseRevision)}
      />
    </>
  );
}
