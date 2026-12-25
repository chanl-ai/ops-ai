'use client';

import * as React from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { Link2, PenLine, Plug, Upload } from 'lucide-react';

import { appliesLine } from '@/components/knowledge/add-applies';
import { AddPageDialog } from '@/components/knowledge/add-page-dialog';
import { pageName, titleClash } from '@/components/knowledge/page-title';
import { AttachSourcesDialog } from '@/components/knowledge/attach-sources-dialog';
import { toastAdded } from '@/components/knowledge/sync-toast';
import { AddMenu } from '@/components/shared/add-menu';
import { AddDocumentsDialog } from '@/components/shared/add-documents-dialog';
import { AddSourceWizard } from '@/components/sources/add-source-wizard';
import { useAddDocuments, useAddPage, useFindDocumentsTitled } from '@/hooks/knowledge-queries';
import type { DocumentRow, KnowledgeBaseDetail, Source } from '@/lib/types/knowledge';

type Choice = 'files' | 'text' | 'apps' | 'attach';

const ITEMS: { value: Choice; label: string; description: string; icon: React.ReactNode }[] = [
  { value: 'files', label: 'Upload files', description: 'PDF, Word, Excel, PowerPoint, CSV, text; a folder too', icon: <Upload /> },
  { value: 'text', label: 'Write a page', description: 'Type or paste its text', icon: <PenLine /> },
  { value: 'apps', label: 'Connect an app', description: 'A website, one of your apps, or items your systems push', icon: <Plug /> },
  { value: 'attach', label: 'Use an existing source', description: 'One the team already has', icon: <Link2 /> },
];
const LABEL = Object.fromEntries(ITEMS.map((i) => [i.value, i.label])) as Record<Choice, string>;

/** What applies to data added here, and where to change it: an add dialog holds no reading, cleaning or split setting. */
function Applies({ kb, type }: { kb: KnowledgeBaseDetail; type: 'file' | 'text' }) {
  return (
    <p className="text-xs text-muted-foreground" data-testid="add-applies">
      {appliesLine(kb, type)}{' '}
      <Link href={`/data/knowledge/${kb.id}?tab=settings`} className="underline underline-offset-2">
        Change in Settings
      </Link>
    </p>
  );
}

/**
 * The knowledge base's one "Add data source" menu and the dialog each of its four items opens, titled like the item:
 * Upload files (files or a folder), Write a page, Connect an app (a website, an app or a push source) and Use an
 * existing source. The Documents and Sources tabs both render `menu` and `dialogs`; `addFiles` opens Upload files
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

  const menu = <AddMenu label="Add data source" variant="primary" align="end" items={ITEMS.map((i) => ({ ...i, testId: `kb-add-${i.value}` }))} onSelect={(v) => show(v as Choice)} testId="kb-add-source" />;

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
        onSubmit={async (fileIds, names) => {
          const r = await addDocuments.mutateAsync(fileIds);
          const taken = new Set(r.files.map((f) => f.fileId));
          toastAdded({ what: 'files', into: kb.name, added: r.files.length, notAdded: fileIds.filter((id) => !taken.has(id)).map((id) => names[id] ?? 'a file picked from Files'), run: r.run });
          setOpen(null);
        }}
      />
      <AddPageDialog
        open={open === 'text'}
        onOpenChange={close}
        title={LABEL.text}
        applies={<Applies kb={kb} type="text" />}
        saving={addPage.isPending}
        // Asked twice: by the title, and by the name a page of that title is stored under, which is what a save replaces.
        findTitle={(title) => Promise.all([findTitle.mutateAsync(title), findTitle.mutateAsync(pageName(title))]).then((found) => titleClash(found.flatMap((f) => f.data), title))}
        onSubmit={(input, replaces) =>
          addPage.mutateAsync(input).then((d) => {
            if ('outcome' in d) return toastAdded({ what: 'page', title: input.title, outcome: d.outcome });
            on?.pageAdded?.(d);
            toastAdded({ what: 'page', title: d.title, outcome: replaces ? 'updated' : 'created', status: d.status, error: d.error });
          })
        }
      />
      <AddSourceWizard
        open={open === 'apps'}
        onOpenChange={close}
        kb={kb}
        onOpenSource={(s) => router.push(`/data/sources/${s.id}`)}
        onCreated={(s, approval, syncing) => {
          on?.sourceCreated?.(s);
          toastAdded({ what: 'source', name: s.name, pushed: s.kind === 'push', syncing, approval }, { label: 'View source', onClick: () => router.push(`/data/sources/${s.id}`) });
        }}
      />
      <AttachSourcesDialog open={open === 'attach'} onOpenChange={close} kb={kb} title={LABEL.attach} />
    </>
  );

  return { menu, dialogs, addFiles, show };
}

