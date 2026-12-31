'use client';

/** What may be done to a template of the team from the list in New: rename it and delete it. */
import * as React from 'react';
import { CircleAlert, MoreVertical } from 'lucide-react';
import { toast } from 'sonner';

import { DeleteDialog } from '@/components/shared/delete-dialog';
import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { SaveProblem } from '@/components/shared/save-problem';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import { isOffered, useChangeTemplate, useDeleteTemplate } from '@/hooks/written-queries';
import type { SavedTemplate, TemplateNow, TemplateRow } from '@/lib/types/written';
import { nameError } from '@/lib/validation/names';

export const NO_NAME = 'Give the template a name.';
export const TAKEN = 'A template with this name already exists. Choose another name.';

export type TemplateAction = 'rename' | 'delete';

type Refusal = { status?: number; code?: string; details?: TemplateNow } | null;

/** Nothing is drawn for a person who may do neither. */
export function TemplateMenu({ row, onAction, disabled }: { row: TemplateRow; onAction: (action: TemplateAction, row: TemplateRow) => void; disabled: boolean }) {
  const canRename = isOffered('changeTemplate') && row.can.edit.ok;
  const canDelete = isOffered('deleteTemplate') && row.can.delete.ok;
  if (!canRename && !canDelete) return null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="ghost" size="icon" className="m-1 shrink-0" disabled={disabled} aria-label={`Actions for ${row.name}`} data-testid={`template-menu-${row.id}`}>
          <MoreVertical className="size-4" aria-hidden />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        {canRename && (
          <DropdownMenuItem onSelect={() => onAction('rename', row)} data-testid="template-rename">
            Rename
          </DropdownMenuItem>
        )}
        {canDelete && (
          <DropdownMenuItem className="text-destructive-text" onSelect={() => onAction('delete', row)} data-testid="template-delete">
            Delete
          </DropdownMenuItem>
        )}
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

export function RenameTemplate({ row, open, onOpenChange, onRenamed }: { row: TemplateRow; open: boolean; onOpenChange: (open: boolean) => void; onRenamed: (saved: SavedTemplate) => void }) {
  const change = useChangeTemplate();
  const { reset } = change;
  const [name, setName] = React.useState(row.name);
  const [purpose, setPurpose] = React.useState(row.description);
  const [wrong, setWrong] = React.useState<string>();
  // The template as someone else left it, once a save was refused for that.
  const [now, setNow] = React.useState<TemplateNow | null>(null);

  // Filled as it opens only: the list may be read again under an open dialog.
  React.useEffect(() => {
    if (!open) return;
    setName(row.name);
    setPurpose(row.description);
    setWrong(undefined);
    setNow(null);
    reset();
  }, [open, row.id]); // eslint-disable-line react-hooks/exhaustive-deps

  const submit = async () => {
    const no = nameError(name, NO_NAME);
    setWrong(no);
    if (no || change.isPending) return;
    // Only what was changed here, so the other keeps what someone else gave it.
    const said = { ...(name.trim() !== row.name && { name: name.trim() }), ...(purpose.trim() !== row.description && { description: purpose.trim() }) };
    if (!Object.keys(said).length) return onOpenChange(false);
    try {
      const saved = await change.mutateAsync({ id: row.id, ...said, baseVersion: now?.version ?? row.version });
      onOpenChange(false);
      onRenamed(saved);
    } catch (e) {
      const { code, details } = e as NonNullable<Refusal>;
      if (code === 'name_taken') setWrong(TAKEN);
      if (code === 'template_changed' && details) setNow(details);
    }
  };

  const refused = change.error as Refusal;
  return (
    <DialogShell
      open={open}
      onOpenChange={(to) => !change.isPending && onOpenChange(to)}
      size="md"
      bodyClassName="flex flex-col gap-4"
      title="Rename template"
      description="Your whole team sees the new name. Documents made from it stay as they are."
      onSubmit={() => void submit()}
      footer={
        <>
          <Button type="button" variant="outline" disabled={change.isPending} onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
          <LoadingButton type="submit" isLoading={change.isPending} loadingText="Saving…" data-testid="rename-save">
            Save
          </LoadingButton>
        </>
      }
    >
      {refused?.code === 'template_changed' && now ? (
        <Alert data-testid="rename-changed">
          <CircleAlert className="size-4" aria-hidden />
          <AlertTitle>This template changed</AlertTitle>
          <AlertDescription className="min-w-0 justify-items-stretch wrap-anywhere">Someone else saved it a moment ago as {now.name}. What you typed is kept. Save again to use yours.</AlertDescription>
        </Alert>
      ) : refused?.status === 403 ? (
        <SaveProblem error={change.error} />
      ) : refused?.status === 404 ? (
        <Alert variant="destructive" data-testid="rename-gone">
          <CircleAlert className="size-4" aria-hidden />
          <AlertDescription>Someone deleted this template. There is nothing left to rename.</AlertDescription>
        </Alert>
      ) : refused && refused.code !== 'name_taken' ? (
        <Alert variant="destructive" data-testid="rename-failed">
          <CircleAlert className="size-4" aria-hidden />
          <AlertDescription>The template could not be renamed. Nothing has changed, and what you typed is kept.</AlertDescription>
        </Alert>
      ) : null}
      <FormField id="rename-name" label="Name" error={wrong}>
        <Input
          id="rename-name"
          value={name}
          autoFocus
          disabled={change.isPending}
          aria-invalid={!!wrong}
          placeholder="e.g. Equipment loan proposal"
          onChange={(e) => {
            setName(e.target.value);
            setWrong(undefined);
          }}
          data-testid="rename-name"
        />
      </FormField>
      <FormField id="rename-purpose" label="What it is for" optional>
        <Input id="rename-purpose" value={purpose} disabled={change.isPending} maxLength={1000} placeholder="e.g. An offer to a small business: terms, costs and signatures" onChange={(e) => setPurpose(e.target.value)} data-testid="rename-purpose" />
      </FormField>
    </DialogShell>
  );
}

export function DeleteTemplate({ row, open, onOpenChange, onDeleted }: { row: TemplateRow; open: boolean; onOpenChange: (open: boolean) => void; onDeleted: (id: string) => void }) {
  const remove = useDeleteTemplate();
  const { reset } = remove;
  const [now, setNow] = React.useState<TemplateNow | null>(null);
  React.useEffect(() => {
    if (!open) return;
    setNow(null);
    reset();
  }, [open, row.id, reset]);

  const confirm = async () => {
    try {
      await remove.mutateAsync({ id: row.id, version: now?.version ?? row.version });
    } catch (e) {
      const { status, code, details } = e as NonNullable<Refusal>;
      if (code === 'template_changed' && details) setNow(details);
      // Someone else deleted it first, which is what was asked for.
      if (status !== 404) return;
    }
    onOpenChange(false);
    toast.success(`Deleted the template “${now?.name ?? row.name}”`);
    onDeleted(row.id);
  };

  const refused = remove.error as Refusal;
  return (
    <DeleteDialog
      open={open}
      onOpenChange={(to) => !remove.isPending && onOpenChange(to)}
      entityType="template"
      entityName={row.name}
      description="Your team can no longer start documents from it. Documents already made from it stay as they are."
      wayBack="You can’t bring it back."
      isLoading={remove.isPending}
      onConfirm={confirm}
      testIdPrefix="template"
    >
      {refused?.code === 'template_changed' && now ? (
        <Alert data-testid="delete-template-changed">
          <CircleAlert className="size-4" aria-hidden />
          <AlertTitle>This template changed</AlertTitle>
          <AlertDescription className="min-w-0 justify-items-stretch wrap-anywhere">Someone else saved it a moment ago as {now.name}. Press Delete again to delete it all the same.</AlertDescription>
        </Alert>
      ) : refused?.status === 403 ? (
        <SaveProblem error={remove.error} />
      ) : refused && refused.status !== 404 ? (
        <Alert variant="destructive" data-testid="delete-template-failed">
          <CircleAlert className="size-4" aria-hidden />
          <AlertDescription>The template could not be deleted. Nothing has changed.</AlertDescription>
        </Alert>
      ) : null}
    </DeleteDialog>
  );
}
