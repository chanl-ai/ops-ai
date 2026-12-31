'use client';

import * as React from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { Globe, Link2, PenLine, Plug, Upload } from 'lucide-react';
import { toast } from 'sonner';

import { appliesLine } from '@/components/knowledge/add-applies';
import { addChoices, CHOICE_LABEL, offers, type Choice } from '@/components/knowledge/add-choices';
import { AddPageDialog } from '@/components/knowledge/add-page-dialog';
import { lookUpTitle } from '@/components/knowledge/page-title';
import { AttachSourcesDialog } from '@/components/knowledge/attach-sources-dialog';
import { toastAdded } from '@/components/knowledge/sync-toast';
import { AddMenu } from '@/components/shared/add-menu';
import { AddDocumentsDialog } from '@/components/shared/add-documents-dialog';
import { AddSourceWizard } from '@/components/sources/add-source-wizard';
import { useAddDocuments, useAddPage, useFindDocumentsTitled } from '@/hooks/knowledge-queries';
import { addedSummary, copiesOf } from '@/lib/added-files';
import { heldByPage } from '@/lib/leave';
import type { DocumentRow, KnowledgeBaseDetail, Source } from '@/lib/types/knowledge';

const ICON: Record<Choice, React.ReactNode> = { files: <Upload />, text: <PenLine />, website: <Globe />, apps: <Plug />, attach: <Link2 /> };
const LABEL = CHOICE_LABEL;

/** What applies to data added here, and where to change it: an add dialog holds no reading, cleaning or split setting. */
function Applies({ kb, type }: { kb: KnowledgeBaseDetail; type: 'file' | 'text' }) {
  return (
    <p className="text-xs text-muted-foreground" data-testid="add-applies">
      {appliesLine(kb, type)}{' '}
      <Link href={`/data/knowledge/${kb.id}?tab=settings&section=settings-chunks`} className="underline underline-offset-2">
        Change in Settings
      </Link>
    </p>
  );
}

/**
 * The knowledge base's one "Add data source" menu and the dialog each of its items opens, titled like the item:
 * Upload files (files or a folder), Write a page, Website or sitemap, Connect an app (an app or a push source)
 * and Use an existing source; which are offered is `addChoices` (Connect an app follows its switch). The Documents and Sources tabs both render `menu` and `dialogs`; `addFiles` opens Upload files
 * with files dropped on the page.
 */
export function useAddDataSource(kb: KnowledgeBaseDetail, on?: { pageAdded?: (d: DocumentRow) => void; sourceCreated?: (s: Source) => void }) {
  const router = useRouter();
  const addDocuments = useAddDocuments(kb.id);
  const addPage = useAddPage(kb.id);
  const findTitle = useFindDocumentsTitled(kb.id);
  const [open, setOpen] = React.useState<Choice | null>(null);
  const [dropped, setDropped] = React.useState<File[] | undefined>();
  // A new Add files dialog per opening, so each drop or folder choice starts with its own list.
  const [opening, setOpening] = React.useState(0);
  const show = (c: Choice) => {
    if (!offers(c)) return;
    if (c === 'files') setOpening((n) => n + 1);
    setDropped(undefined);
    setOpen(c);
  };
  const close = (o: boolean) => !o && setOpen(null);

  const addFiles = React.useCallback((files: File[]) => {
    setOpening((n) => n + 1);
    setDropped(files);
    setOpen('files');
  }, []);

  const menu = <AddMenu label="Add data source" variant="primary" align="end" items={addChoices().map((i) => ({ ...i, icon: ICON[i.value], testId: `kb-add-${i.value}` }))} onSelect={(v) => show(v as Choice)} testId="kb-add-source" />;

  const dialogs = (
    <>
      <AddDocumentsDialog
        key={opening}
        open={open === 'files'}
        onOpenChange={close}
        title={LABEL.files}
        description={`Each file is stored in Files and indexed into ${kb.name}. A file that cannot be read is named; the rest still go in.`}
        note={<Applies kb={kb} type="file" />}
        askDiscard
        purpose="knowledge_source"
        noun="file"
        folder
        uploadTitle="Drop files or a folder here, or choose files"
        initialFiles={dropped}
        isPending={addDocuments.isPending}
        onSubmit={async (fileIds, names, folders, replace) => {
          const r = await addDocuments.mutateAsync({ fileIds, names: folders, replace });
          const taken = new Set(r.files.map((f) => f.fileId));
          const copies = copiesOf(r.files, names);
          toastAdded({ what: 'files', into: kb.name, added: r.files.length - copies.length, copies, notAdded: fileIds.filter((id) => !taken.has(id)).map((id) => names[id] ?? 'a file picked from Files'), run: r.run });
          // A file that took the place of one of its name, or went in beside an older copy added without its folder.
          const said = addedSummary(r.files, kb.name);
          const notes = [said.replaced, said.beside].filter(Boolean).join(' ');
          if (notes) toast.info(notes);
          setOpen(null);
        }}
      />
      <AddPageDialog
        open={open === 'text'}
        onOpenChange={close}
        title={LABEL.text}
        applies={<Applies kb={kb} type="text" />}
        saving={addPage.isPending}
        findTitle={(title) => lookUpTitle(findTitle.mutateAsync, title).then((found) => found.clash)}
        onSubmit={(input, replaces) =>
          addPage.mutateAsync(input).then((d) => {
            if ('outcome' in d) return toastAdded({ what: 'page', title: input.title, outcome: d.outcome });
            on?.pageAdded?.(d);
            toastAdded({ what: 'page', title: d.title, outcome: replaces ? 'updated' : 'created', status: d.status, error: d.error });
          })
        }
      />
      {/* A website through the same form, opened on the website itself: it reads no list of apps, so it follows no switch. */}
      <AddSourceWizard
        open={open === 'website'}
        website
        onOpenChange={close}
        kb={kb}
        onOpenSource={(s) => router.push(`/data/sources/${s.id}`)}
        onCreated={(s, approval, syncing) => {
          on?.sourceCreated?.(s);
          toastAdded({ what: 'source', name: s.name, pushed: false, syncing, waitingHosts: s.waitingHosts.map((w) => w.host), approval }, { label: 'View source', onClick: () => void (heldByPage(`/data/sources/${s.id}`) || router.push(`/data/sources/${s.id}`)) });
        }}
      />
      {offers('apps') && (
        <AddSourceWizard
          open={open === 'apps'}
          onOpenChange={close}
          kb={kb}
          onOpenSource={(s) => router.push(`/data/sources/${s.id}`)}
          onCreated={(s, approval, syncing) => {
            on?.sourceCreated?.(s);
            toastAdded({ what: 'source', name: s.name, pushed: s.kind === 'push', syncing, waitingHosts: s.waitingHosts.map((w) => w.host), approval }, { label: 'View source', onClick: () => router.push(`/data/sources/${s.id}`) });
          }}
        />
      )}
      <AttachSourcesDialog open={open === 'attach'} onOpenChange={close} kb={kb} title={LABEL.attach} />
    </>
  );

  return { menu, dialogs, addFiles, show };
}

