'use client';

import * as React from 'react';
import { zodResolver } from '@hookform/resolvers/zod';
import { Check } from 'lucide-react';
import { Controller, useForm } from 'react-hook-form';
import { z } from 'zod';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FileUpload } from '@/components/shared/file-upload';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { ChoiceCards } from '@/components/shared/setting/choice-cards';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import type { UploadItem } from '@/hooks/file-queries';
import { folderNames } from '@/lib/added-files';
import { KB_PRESETS, TRACE_WORDS } from '@/lib/knowledge-words';
import type { KnowledgeBaseInput, RetrievalPreset } from '@/lib/types/knowledge';

const schemaFor = (ownerShown: boolean) =>
  z.object({
    name: z
      .string()
      .trim()
      .min(2, 'Name it in 2 to 80 characters, e.g. Card disputes.')
      .max(80, 'Name it in 2 to 80 characters, e.g. Card disputes.'),
    owner: ownerShown ? z.string().trim().email('Enter the owner’s email, e.g. j.richardson@example.com.') : z.string(),
    description: z.string().max(500, 'Keep the description under 500 characters.'),
    preset: z.enum(['balanced', 'precise', 'raw']),
  });
type Values = { name: string; owner: string; description: string; preset: RetrievalPreset };

/**
 * New knowledge base in one screen: its name, an optional description, files to index straight away, and the preset
 * that fills its settings as a starting point. Every value stays editable on the Settings tab. Uploaded files go to
 * Files first; the caller adds them to the base once it exists, through the same file control as Upload files.
 */
export function CreateKbDialog({
  open,
  onOpenChange,
  isPending,
  defaultOwner,
  onSubmit,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  isPending: boolean;
  /** The signed-in person's email. */
  defaultOwner: string;
  onSubmit: (input: KnowledgeBaseInput, fileIds: string[], names: Record<string, string>) => Promise<unknown>;
}) {
  const schema = React.useMemo(() => schemaFor(!defaultOwner), [defaultOwner]);
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: { name: '', owner: defaultOwner, description: '', preset: 'balanced' } });
  const { register, control, handleSubmit, reset, watch, formState, setError } = form;
  const [uploads, setUploads] = React.useState<UploadItem[]>([]);
  const [uploadKey, setUploadKey] = React.useState(0);
  React.useEffect(() => {
    if (open) {
      reset({ name: '', owner: defaultOwner, description: '', preset: 'balanced' });
      setUploads([]);
      setUploadKey((k) => k + 1);
    }
  }, [open, defaultOwner, reset]);
  const fileIds = uploads.flatMap((u) => (u.phase === 'ready' && u.fileId ? [u.fileId] : []));
  const uploading = uploads.some((u) => u.phase === 'hashing' || u.phase === 'uploading' || u.phase === 'scanning');
  const description = watch('description');
  const preset = watch('preset');

  const submit = handleSubmit(async (v) => {
    try {
      await onSubmit({ name: v.name.trim(), owner: v.owner.trim(), description: v.description.trim(), color: 'teal', sourceIds: [], preset: v.preset, collections: [] }, fileIds, folderNames(uploads));
    } catch (err) {
      // The service refuses a name the team already uses (409); it is shown under the name, not in the footer.
      if ((err as { status?: number }).status === 409) setError('name', { message: 'A knowledge base with this name already exists.' });
      else setError('root', { message: (err as Error).message });
    }
  });

  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      size="lg"
      title="New knowledge base"
      description="A preset fills the settings below as a starting point. Every value stays editable on the Settings tab."
      footer={
        <div className="flex w-full items-center justify-end gap-2">
          {formState.errors.root && <p className="mr-auto text-xs text-destructive-text">{formState.errors.root.message}</p>}
          <Button variant="outline" onClick={() => onOpenChange(false)} disabled={isPending}>
            Cancel
          </Button>
          <LoadingButton isLoading={isPending} disabled={uploading} onClick={() => void submit()} data-testid="kb-create">
            Create knowledge base
          </LoadingButton>
        </div>
      }
    >
      <form className="flex flex-col gap-4" onSubmit={(e) => void submit(e)}>
        <FormField id="kb-name" label="Name" error={formState.errors.name?.message}>
          <Input id="kb-name" {...register('name')} placeholder="e.g. Card disputes" autoFocus aria-invalid={!!formState.errors.name} />
        </FormField>
        {/* The person creating it owns it; the field shows only when the session has no email to default to. */}
        {!defaultOwner && (
          <FormField id="kb-owner" label="Owner" hint="The person who answers for what it serves. They or a team admin can change it." error={formState.errors.owner?.message}>
            <Input id="kb-owner" type="email" {...register('owner')} placeholder="e.g. j.richardson@example.com" aria-invalid={!!formState.errors.owner} />
          </FormField>
        )}
        <FormField id="kb-desc" label="Description" optional hint={`${description.length} / 500 · agents see this when choosing what to search.`} error={formState.errors.description?.message}>
          <Textarea id="kb-desc" rows={2} {...register('description')} placeholder="e.g. Dispute reason codes, chargeback timelines and provisional credit rules" aria-invalid={!!formState.errors.description} />
        </FormField>
        <FormField id="kb-files" label="Files" optional hint="Indexed as soon as the base exists. Add websites and apps from its Sources tab.">
          <FileUpload key={uploadKey} id="kb-files" purpose="knowledge_source" multiple onChange={setUploads} title="Drop files or a folder here, or choose files" testId="kb-create-files" folder />
        </FormField>
        <FormField id="kb-preset" label="Start from" hint="The preset only fills values. Change any of them later on the Settings tab; the base does not remember which preset it started from.">
          <Controller
            control={control}
            name="preset"
            render={({ field }) => (
              <ChoiceCards
                name="kb-preset"
                label="Start from"
                columns={3}
                value={field.value}
                onChange={field.onChange}
                choices={KB_PRESETS.map((p) => ({
                  value: p.value,
                  title: p.label,
                  description: (
                    <>
                      <span className="block">{p.use}</span>
                      <span className="mt-2 flex flex-col gap-1 border-t pt-2">
                        {p.gets.map((f) => (
                          <span key={f} className="flex items-start gap-1.5">
                            <Check className="mt-0.5 size-3 shrink-0" aria-hidden />
                            {f}
                          </span>
                        ))}
                      </span>
                    </>
                  ),
                }))}
              />
            )}
          />
          <Collapsible className="mt-2">
            <CollapsibleTrigger className="text-xs text-muted-foreground underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" data-testid="kb-preset-details">
              {TRACE_WORDS.detailsLabel}
            </CollapsibleTrigger>
            <CollapsibleContent>
              <ul className="mt-1 list-disc pl-4 text-xs text-muted-foreground" data-testid="kb-preset-numbers">
                {(KB_PRESETS.find((p) => p.value === preset) ?? KB_PRESETS[0]).numbers.map((n) => (
                  <li key={n}>{n}</li>
                ))}
              </ul>
            </CollapsibleContent>
          </Collapsible>
        </FormField>
      </form>
    </DialogShell>
  );
}
