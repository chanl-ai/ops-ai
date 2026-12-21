'use client';

import * as React from 'react';
import { zodResolver } from '@hookform/resolvers/zod';
import { CircleX } from 'lucide-react';
import { Controller, useForm } from 'react-hook-form';
import { toast } from 'sonner';
import { z } from 'zod';

import { Alert, AlertDescription } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Switch } from '@/components/ui/switch';
import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { SearchSelect } from '@/components/shared/search-select';
import { ChoiceCards } from '@/components/shared/setting/choice-cards';
import { useCan } from '@/hooks/me-queries';
import { fixedOptions, riskOwnerOptions, riskSubjectOptions } from '@/hooks/options-queries';
import { type RiskProject, type RiskProjectEdit, useEditRiskProject, useRiskBusinessLines, useRiskProject } from '@/hooks/risk-queries';
import { type CreateRefusal, newProjectBody, placeRefusal } from '@/lib/risk-new-project';

const KINDS = ['outside_system', 'vendor_feature', 'model', 'built_here', 'other'] as const;
const KIND_CHOICES = [
  { value: 'outside_system', title: 'Outside system', description: 'A system your company runs outside Ops AI' },
  { value: 'vendor_feature', title: 'Vendor feature', description: 'An AI feature inside a vendor’s product' },
  { value: 'model', title: 'Model', description: 'A model your company trains or buys' },
  { value: 'built_here', title: 'Agent or workflow built here', description: 'Pick it below; the project follows its changes' },
  { value: 'other', title: 'Something else', description: 'Any other change the second line reviews' },
];

const schema = z
  .object({
    name: z.string().trim().min(1, 'Name the project.').max(120, 'Keep the name to 120 characters or fewer.'),
    kind: z.enum(KINDS),
    subject: z.object({ id: z.string(), label: z.string() }).nullable(),
    businessLine: z.string(),
    usesAi: z.boolean(),
    owner: z.object({ id: z.string(), label: z.string() }).nullable(),
  })
  .superRefine((v, ctx) => {
    if (v.kind === 'built_here' && !v.subject) ctx.addIssue({ code: 'custom', path: ['subject'], message: 'Pick the agent or workflow this project stands for.' });
  });
type Values = z.input<typeof schema>;

/** The form's values for a saved project; the owner and subject carry the names the hub already shows. */
function valuesOf(p: RiskProject, names: { owner?: string | null; subject?: string | null }): Values {
  const builtHere = p.kind === 'agent' || p.kind === 'workflow';
  return {
    name: p.name,
    kind: builtHere ? 'built_here' : ((p.kind ?? 'other') as Values['kind']),
    subject: p.subject ? { id: `${p.subject.kind}:${p.subject.id}`, label: names.subject ?? p.subject.id } : null,
    businessLine: p.businessLine ?? '',
    usesAi: p.usesAi,
    owner: { id: p.ownerUserId, label: names.owner ?? 'The current owner' },
  };
}

/** The edit request: the form's fields as the create would send them, with the revision the form was filled from. */
function editBody(revision: number, v: Values): RiskProjectEdit {
  // newProjectBody needs an id and a rating; an edit sends neither.
  const { id: _id, residual: _residual, ...fields } = newProjectBody('', { ...v, residual: 'unrated' });
  return { revision, ...fields };
}

/**
 * Edit project: the name, kind, agent or workflow, business line, owner and whether it uses AI, filled from the saved
 * project. Save sends the revision it was filled from; when someone saved the project since, the dialog says so and
 * reloads it instead of overwriting their change. The project's documents keep the knowledge base they have.
 */
export function EditProjectDialog({
  projectId,
  open,
  onOpenChange,
  ownerName,
  subjectName,
}: {
  projectId: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  ownerName?: string | null;
  subjectName?: string | null;
}) {
  const saved = useRiskProject(projectId, open);
  const edit = useEditRiskProject(projectId);
  const { lines } = useRiskBusinessLines();
  const canSettings = useCan('team', 'manage') === true;
  const [stale, setStale] = React.useState(false);
  const rootRef = React.useRef<HTMLDivElement>(null);

  const form = useForm<Values>({ resolver: zodResolver(schema) });
  const { register, control, handleSubmit, reset, watch, formState, setError, setValue } = form;
  const project = saved.data;
  // Filled when the dialog opens and again after a stale save reloads the project; a refetch never discards typing.
  const filled = React.useRef<number | null>(null);
  React.useEffect(() => {
    if (!open) {
      filled.current = null;
      return;
    }
    if (!project || filled.current === project.revision) return;
    if (filled.current !== null && !stale) return;
    filled.current = project.revision;
    // A reload after a stale save keeps the message that says why the form changed.
    reset(valuesOf(project, { owner: ownerName, subject: subjectName }), { keepErrors: stale });
    setStale(false);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open, project?.revision]);
  React.useEffect(() => {
    if (open) edit.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  React.useEffect(() => {
    if (formState.errors.root) rootRef.current?.scrollIntoView({ block: 'nearest' });
  }, [formState.errors.root]);

  const submit = handleSubmit(async (v) => {
    if (!project || filled.current === null) return;
    try {
      const done = await edit.mutateAsync(editBody(filled.current, v));
      toast.success(done.revision === filled.current ? 'Nothing changed' : `Saved ${done.name}`);
      onOpenChange(false);
    } catch (err) {
      const e = err as CreateRefusal;
      if (e.code === 'stale_revision') {
        setStale(true);
        setError('root', { message: 'Someone saved this project since you opened it. It has been reloaded with their changes; make your edit again.' });
        return;
      }
      const shown = placeRefusal(e);
      setError(shown.field, { message: shown.message });
    }
  });

  const kind = watch('kind');
  const name = watch('name') ?? '';
  const line = watch('businessLine') ?? '';
  const rootError = formState.errors.root?.message;
  const isNewLine = !!line && !lines.some((l) => l.toLowerCase() === line.toLowerCase());
  return (
    <DialogShell
      open={open}
      onOpenChange={(o) => !edit.isPending && onOpenChange(o)}
      size="md"
      title="Edit project"
      description="The project’s documents stay in the knowledge base it was made with."
      onSubmit={() => void submit()}
      footer={
        <div className="flex w-full items-center justify-end gap-2">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={edit.isPending}>
            Cancel
          </Button>
          <LoadingButton type="submit" isLoading={edit.isPending} disabled={!project || !name.trim()} data-testid="risk-project-save">
            Save changes
          </LoadingButton>
        </div>
      }
    >
      <div className="flex flex-col gap-4" data-testid="risk-edit-project">
        {saved.isError && (
          <Alert variant="destructive" data-testid="risk-edit-project-load-error">
            <CircleX className="size-4" aria-hidden />
            <AlertDescription>The project could not be loaded. Close this and try again.</AlertDescription>
          </Alert>
        )}
        {rootError && (
          <div ref={rootRef}>
            <Alert variant="destructive" data-testid="risk-edit-project-error">
              <CircleX className="size-4" aria-hidden />
              <AlertDescription>{rootError}</AlertDescription>
            </Alert>
          </div>
        )}
        <FormField id="risk-edit-name" label="Name" error={formState.errors.name?.message}>
          <Input id="risk-edit-name" {...register('name')} disabled={!project} aria-invalid={!!formState.errors.name} />
        </FormField>
        <FormField id="risk-edit-kind" label="Kind" error={formState.errors.kind?.message}>
          <Controller control={control} name="kind" render={({ field }) => <ChoiceCards name="risk-edit-kind" label="Kind" value={field.value ?? ''} onChange={field.onChange} choices={KIND_CHOICES} />} />
        </FormField>
        {kind === 'built_here' && (
          <FormField id="risk-edit-subject" label="Agent or workflow" hint="The project keeps a link, not a copy." error={formState.errors.subject?.message}>
            <Controller
              control={control}
              name="subject"
              render={({ field }) => (
                <SearchSelect
                  id="risk-edit-subject"
                  source={riskSubjectOptions}
                  value={field.value ?? null}
                  onChange={(id, o) => field.onChange(o ? { id, label: o.label } : null)}
                  placeholder="Search agents and workflows"
                  searchPlaceholder="Search agents and workflows"
                  emptyText="No agents or workflows match. Only this team’s are listed."
                  testId="risk-edit-subject"
                  error={formState.errors.subject?.message}
                />
              )}
            />
          </FormField>
        )}
        <FormField
          id="risk-edit-line"
          label="Business line"
          optional
          error={formState.errors.businessLine?.message}
          hint={isNewLine ? 'Added to this team’s business lines when you save.' : canSettings ? 'Type a name that is not listed to add it.' : undefined}
        >
          <Controller
            control={control}
            name="businessLine"
            render={({ field }) => (
              <SearchSelect
                id="risk-edit-line"
                source={fixedOptions(`risk-business-lines:${lines.join('|')}`, lines.map((l) => ({ id: l, label: l })))}
                value={field.value ? { id: field.value, label: field.value } : null}
                onChange={(id) => field.onChange(id)}
                placeholder="Choose a business line"
                searchPlaceholder={canSettings ? 'Search or type a new business line' : 'Search business lines'}
                emptyText="No business line matches."
                noneLabel="No business line"
                testId="risk-edit-line"
                add={canSettings ? { label: (n) => `Add “${n}” as a business line`, noMatch: (n) => `No business line matches “${n}”.`, note: 'It is added when you save.', onAdd: (n) => field.onChange(n) } : undefined}
              />
            )}
          />
        </FormField>
        <FormField id="risk-edit-owner" label="Owner" hint="The person answerable for this project. Naming them gives them no access to it." error={formState.errors.owner?.message}>
          <Controller
            control={control}
            name="owner"
            render={({ field }) => (
              <SearchSelect
                id="risk-edit-owner"
                source={riskOwnerOptions}
                value={field.value ?? null}
                // An owner cannot be cleared; choosing none keeps the one saved.
                onChange={(id, o) => o && field.onChange({ id, label: o.label })}
                placeholder="Search people by name or email"
                searchPlaceholder="Search people by name or email"
                emptyText="No one in this team matches."
                testId="risk-edit-owner"
                error={formState.errors.owner?.message}
              />
            )}
          />
        </FormField>
        <div className="flex items-center gap-2">
          <Switch id="risk-edit-uses-ai" checked={watch('usesAi') ?? true} onCheckedChange={(on) => setValue('usesAi', on, { shouldDirty: true })} disabled={!project} />
          <label htmlFor="risk-edit-uses-ai" className="text-sm font-medium">
            Uses AI
          </label>
        </div>
      </div>
    </DialogShell>
  );
}
