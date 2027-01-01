'use client';

import * as React from 'react';
import { Eye, MessageSquareText } from 'lucide-react';

import { DATE_ORDER_LABEL, percentText, TIER_LABEL, TIER_NAME } from '@/components/document-types/type-draft';
import { CopyButton } from '@/components/shared/copy-button';
import { EmptyState } from '@/components/shared/empty-state';
import { QueryError } from '@/components/shared/query-states';
import { KeyValues } from '@/components/shared/surface';
import { Button } from '@/components/ui/button';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Skeleton } from '@/components/ui/skeleton';
import { useDocumentTypePrompt, useReadingCost } from '@/hooks/document-type-queries';
import { count, plural, relativeTime } from '@/lib/format';
import { shownMasked } from '@/lib/masked-values';
import type { DocumentType, DocumentTypePrompt, DocumentTypeVersion } from '@/lib/types/document-types';

/** What the shown version tells the model that reads a document, how it reads, and the whole prompt behind a button. */
export function InstructionsPanel({ type, version }: { type: DocumentType; version: DocumentTypeVersion }) {
  const [open, setOpen] = React.useState(false);
  const prompt = useDocumentTypePrompt(type.id, version.version);
  const cost = useReadingCost();
  const standard = cost.data?.teamDefault;
  const given = prompt.data && prompt.data.examples + prompt.data.hiddenExamples;

  return (
    <div className="flex max-w-3xl flex-col gap-6" data-testid="instructions-panel">
      <section className="flex flex-col gap-2">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h2 className="text-base font-medium">What every read is told</h2>
          <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)} data-testid="view-prompt">
            <Eye className="size-4" /> View prompt
          </Button>
        </div>
        {version.instructions ? (
          <p className="text-sm leading-relaxed wrap-break-word whitespace-pre-wrap" data-testid="type-instructions">
            {version.instructions}
          </p>
        ) : (
          <div className="rounded-md border">
            <EmptyState icon={MessageSquareText} title="No instructions yet" description="Say what a new colleague would need to know: where a value is printed, or which of two names to take." testId="no-instructions" />
          </div>
        )}
      </section>
      <section className="flex flex-col gap-2 border-t pt-4">
        <h2 className="text-base font-medium">How it reads</h2>
        <KeyValues
          rows={[
            ['Dates', DATE_ORDER_LABEL[version.dateOrder]],
            ['Reading', version.readingTier ? TIER_LABEL[version.readingTier] : standard ? `Team default, which is ${TIER_NAME[standard]} now` : 'Team default'],
            ['Records', version.many ? 'Several in one document' : 'One in each document'],
            ['Review', version.reviewBelow == null ? 'No limit for the whole type' : `Values read below ${percentText(version.reviewBelow)}% go to a person`],
            ['Corrections', prompt.isError ? 'Couldn’t be counted' : given === undefined ? <Skeleton key="s" className="h-4 w-40" /> : given ? `${count(given)} made by people, given to later reads` : 'None yet'],
            ['Saved', `${relativeTime(version.createdAt)} by ${version.createdBy}${version.note ? `: ${version.note}` : ''}`],
          ]}
        />
      </section>
      <Sheet open={open} onOpenChange={setOpen}>
        <SheetContent className="w-full gap-0 sm:max-w-3xl" data-testid="prompt-sheet">
          <SheetHeader className="border-b">
            <SheetTitle className="flex items-center gap-2">
              <Eye className="size-4 shrink-0" /> The prompt of v{version.version}
            </SheetTitle>
            <SheetDescription>What the model gets for each document of this type.</SheetDescription>
          </SheetHeader>
          <div className="min-h-0 flex-1 overflow-y-auto p-4">
            {prompt.isError ? (
              <QueryError what="the prompt" onRetry={() => prompt.refetch()} retrying={prompt.isFetching} error={prompt.error} />
            ) : !prompt.data ? (
              <div className="flex flex-col gap-4">
                <Skeleton className="h-28 w-full" />
                <Skeleton className="h-56 w-full" />
              </div>
            ) : (
              <Prompt prompt={prompt.data} />
            )}
          </div>
        </SheetContent>
      </Sheet>
    </div>
  );
}

/** Which corrections the prompt holds, and how many a read gets that this person may not see. */
function corrections({ examples, hiddenExamples }: DocumentTypePrompt): string {
  const held = examples ? `${plural(examples, 'correction')} made by people ${examples === 1 ? 'is' : 'are'} in it.` : 'No correction made by people is in it.';
  if (!hiddenExamples) return held;
  return `${held} ${count(hiddenExamples)} more ${hiddenExamples === 1 ? 'is' : 'are'} used in reads and not shown, because you may not open ${hiddenExamples === 1 ? 'its file' : 'their files'}.`;
}

function Prompt({ prompt }: { prompt: DocumentTypePrompt }) {
  const parts: [string, string][] = [
    ['Instructions to the model', shownMasked(prompt.system)],
    ['Question', shownMasked(prompt.user)],
    ['Shape of the answer', JSON.stringify(prompt.answerSchema, null, 2)],
  ];
  return (
    <div className="flex flex-col gap-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="min-w-0 flex-1 basis-64 text-sm text-muted-foreground" data-testid="prompt-corrections">
          {corrections(prompt)}
        </p>
        <CopyButton variant="outline" text={parts.map(([title, text]) => `${title}\n\n${text}`).join('\n\n')} />
      </div>
      {parts.map(([title, text]) => (
        <section key={title} className="flex flex-col gap-2">
          <h3 className="text-sm font-semibold">{title}</h3>
          <pre className="rounded-md border bg-muted p-3 font-mono text-xs leading-relaxed wrap-break-word whitespace-pre-wrap">{text}</pre>
        </section>
      ))}
    </div>
  );
}
