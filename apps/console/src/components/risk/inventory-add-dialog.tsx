'use client';

import * as React from 'react';
import { zodResolver } from '@hookform/resolvers/zod';
import { CircleX } from 'lucide-react';
import { Controller, useForm } from 'react-hook-form';
import { toast } from 'sonner';
import { z } from 'zod';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { ChoiceCards } from '@/components/shared/setting/choice-cards';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog';
import { Button, buttonVariants } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { useCreateRiskProject } from '@/hooks/risk-queries';
import { type CreateRefusal, idSpent, placeRefusal } from '@/lib/risk-new-project';

const KINDS = ['outside_system', 'vendor_feature', 'model'] as const;
const KIND_CHOICES = [
  { value: 'outside_system', title: 'Outside system', description: 'A system your company runs outside Ops AI' },
  { value: 'vendor_feature', title: 'Vendor feature', description: 'An AI feature inside a vendor’s product' },
  { value: 'model', title: 'Model', description: 'A model your company trains or buys' },
];

// The limits platform-service holds for each field, so the dialog refuses what the server would.
const text = (max: number, label: string) => z.string().trim().max(max, `Keep the ${label} to ${max} characters or fewer.`);
const schema = z.object({
  name: z.string().trim().min(1, 'Name the system.').max(120, 'Keep the name to 120 characters or fewer.'),
  kind: z.enum(KINDS, { error: 'Choose what kind of system this is.' }),
  provider: text(80, 'provider'),
  model: text(120, 'model'),
  version: text(40, 'version'),
});
type Values = z.input<typeof schema>;
const EMPTY = { name: '', kind: '' as unknown as Values['kind'], provider: '', model: '', version: '' } satisfies Values;

const newProjectId = () => `rp_${Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => (b % 36).toString(36)).join('')}`;

/**
 * Adds an AI system built outside Ops AI to the inventory. It is saved as a risk project with its knowledge base, as New
 * project saves one, so it can be assessed later; the dialog asks only what the inventory lists. The id is made once per
 * opening, so pressing Add again after a failure returns or repairs what the first press made.
 */
export function InventoryAddDialog({ open, onOpenChange, onAdded }: { open: boolean; onOpenChange: (open: boolean) => void; onAdded?: (projectId: string) => void }) {
  const create = useCreateRiskProject();
  const projectId = React.useRef('');
  const [asking, setAsking] = React.useState(false);
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: EMPTY });
  const { register, control, handleSubmit, reset, watch, formState, setError } = form;
  const name = watch('name');
  const kind = watch('kind');
  React.useEffect(() => {
    if (!open) return;
    projectId.current = newProjectId();
    reset(EMPTY);
    create.reset();
    setAsking(false);
    // The form starts again only when the dialog opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const dirty = formState.isDirty;
  const close = () => {
    if (create.isPending) return;
    if (dirty) setAsking(true);
    else onOpenChange(false);
  };

  const submit = handleSubmit(async (v) => {
    try {
      const project = await create.mutateAsync({
        id: projectId.current,
        name: v.name.trim(),
        kind: v.kind,
        usesAi: true,
        provider: v.provider.trim() || null,
        model: v.model.trim() || null,
        version: v.version.trim() || null,
      });
      toast.success(`Added ${project.name} to the inventory`);
      onAdded?.(project.id);
      onOpenChange(false);
    } catch (err) {
      if (idSpent(err)) projectId.current = newProjectId();
      const shown = placeRefusal(err as CreateRefusal);
      setError(shown.field === 'name' ? 'name' : 'root', { message: shown.message });
    }
  });

  const rootError = formState.errors.root?.message;
  return (
    <>
      <DialogShell
        open={open}
        onOpenChange={(o) => (o ? onOpenChange(true) : close())}
        size="md"
        title="Add an AI system"
        description="A system built outside Ops AI. It is saved as a risk project, so it can be assessed later."
        onSubmit={() => void submit()}
        data-testid="inventory-add-dialog"
        footer={
          <div className="flex w-full items-center justify-end gap-2">
            <Button type="button" variant="outline" onClick={close} disabled={create.isPending}>
              Cancel
            </Button>
            <LoadingButton type="submit" isLoading={create.isPending} disabled={!name.trim() || !kind} data-testid="inventory-add-submit">
              Add system
            </LoadingButton>
          </div>
        }
      >
        <div className="flex flex-col gap-4">
          {rootError && (
            <Alert variant="destructive" data-testid="inventory-add-error">
              <CircleX className="size-4" aria-hidden />
              <AlertDescription>{rootError}</AlertDescription>
            </Alert>
          )}
          <FormField id="inventory-name" label="Name" error={formState.errors.name?.message}>
            <Input id="inventory-name" {...register('name')} placeholder="e.g. Telematics pricing model" autoFocus aria-invalid={!!formState.errors.name} />
          </FormField>
          <FormField id="inventory-kind" label="Kind" error={formState.errors.kind?.message}>
            <Controller control={control} name="kind" render={({ field }) => <ChoiceCards name="inventory-kind" label="Kind" value={field.value ?? ''} onChange={field.onChange} choices={KIND_CHOICES} />} />
          </FormField>
          <FormField id="inventory-provider" label="Provider" optional hint="The company that makes or runs it." error={formState.errors.provider?.message}>
            <Input id="inventory-provider" {...register('provider')} placeholder="e.g. Orbit Telematics" aria-invalid={!!formState.errors.provider} />
          </FormField>
          <FormField id="inventory-model" label="Model" optional error={formState.errors.model?.message}>
            <Input id="inventory-model" {...register('model')} placeholder="e.g. scoring-api" aria-invalid={!!formState.errors.model} />
          </FormField>
          <FormField id="inventory-version" label="Version" optional error={formState.errors.version?.message}>
            <Input id="inventory-version" {...register('version')} placeholder="e.g. v5" aria-invalid={!!formState.errors.version} />
          </FormField>
        </div>
      </DialogShell>

      <AlertDialog open={asking} onOpenChange={setAsking}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Discard this system?</AlertDialogTitle>
            <AlertDialogDescription>{name.trim() ? `${name.trim()} has not been added. What you typed is not saved.` : 'The system has not been added. What you typed is not saved.'}</AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Keep editing</AlertDialogCancel>
            <AlertDialogAction
              className={buttonVariants({ variant: 'destructive' })}
              onClick={() => {
                setAsking(false);
                onOpenChange(false);
              }}
            >
              Discard
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  );
}
