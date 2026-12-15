'use client';

import * as React from 'react';
import Link from 'next/link';
import { useRouter } from 'next/navigation';
import { zodResolver } from '@hookform/resolvers/zod';
import { CircleX } from 'lucide-react';
import { Controller, useForm } from 'react-hook-form';
import { toast } from 'sonner';
import { z } from 'zod';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { SearchSelect } from '@/components/shared/search-select';
import { ChoiceCards } from '@/components/shared/setting/choice-cards';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { AlertDialog, AlertDialogAction, AlertDialogCancel, AlertDialogContent, AlertDialogDescription, AlertDialogFooter, AlertDialogHeader, AlertDialogTitle } from '@/components/ui/alert-dialog';
import { Button, buttonVariants } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { useCan, useHolders, useWorkspaceIdentity } from '@/hooks/me-queries';
import { fixedOptions, riskOwnerOptions, riskSubjectOptions } from '@/hooks/options-queries';
import { useCreateRiskProject, useRiskBusinessLines } from '@/hooks/risk-queries';
import { type CreateRefusal, idSpent, newProjectBody, placeRefusal } from '@/lib/risk-new-project';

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
    kind: z.enum(KINDS, { error: 'Choose what kind of project this is.' }),
    subject: z.object({ id: z.string(), label: z.string() }).nullable(),
    businessLine: z.string(),
    residual: z.enum(['unrated', 'high', 'medium', 'low']),
    usesAi: z.boolean(),
    owner: z.object({ id: z.string(), label: z.string() }).nullable(),
  })
  .superRefine((v, ctx) => {
    if (v.kind === 'built_here' && !v.subject) ctx.addIssue({ code: 'custom', path: ['subject'], message: 'Pick the agent or workflow this project stands for.' });
  });
type Values = z.input<typeof schema>;
const EMPTY = { name: '', kind: '' as unknown as Values['kind'], subject: null, businessLine: '', residual: 'unrated', usesAi: true, owner: null } satisfies Values;

/** Lower case, because the knowledge base id is made from it; kept for the open dialog so a retry repairs the first try. */
const newProjectId = () => `rp_${Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => (b % 36).toString(36)).join('')}`;

/**
 * New project: its name and kind, the agent or workflow it stands for, business line, rating and whether it uses AI.
 * Create makes the project's knowledge base as the person, then saves the project, and opens it on Documents. The
 * project id is made once per opening, so a create that failed after the base was made is repaired by pressing it again.
 */
export function NewProjectDialog({ open, onOpenChange }: { open: boolean; onOpenChange: (open: boolean) => void }) {
  const router = useRouter();
  const create = useCreateRiskProject();
  const { lines, known } = useRiskBusinessLines();
  const canSettings = useCan('team', 'manage') === true;
  const lineHolders = useHolders('team', 'manage', known && lines.length === 0 && !canSettings);
  const owner = useWorkspaceIdentity()?.user.name;
  const projectId = React.useRef('');
  // A refusal for a project that already exists links to it.
  const [saved, setSaved] = React.useState<string | undefined>();
  const rootRef = React.useRef<HTMLDivElement>(null);
  const [asking, setAsking] = React.useState(false);

  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: EMPTY });
  const { register, control, handleSubmit, reset, watch, formState, setError, setValue } = form;
  const kind = watch('kind');
  const name = watch('name');
  React.useEffect(() => {
    if (!open) return;
    projectId.current = newProjectId();
    reset(EMPTY);
    create.reset();
    setAsking(false);
    // `create` and `reset` are stable for an open dialog; the form starts again only when it opens.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  React.useEffect(() => {
    if (formState.errors.root) rootRef.current?.scrollIntoView({ block: 'nearest' });
  }, [formState.errors.root]);

  // Read while rendering: react-hook-form only tracks the parts of formState a render touches.
  const dirty = formState.isDirty;
  const close = () => {
    if (create.isPending) return;
    if (dirty) setAsking(true);
    else onOpenChange(false);
  };

  const submit = handleSubmit(async (v) => {
    const body = newProjectBody(projectId.current, v);
    try {
      const project = await create.mutateAsync(body);
      toast.success(`Created ${project.name}`);
      onOpenChange(false);
      router.push(`/risk/hub/${project.id}`);
    } catch (err) {
      if (idSpent(err)) projectId.current = newProjectId();
      const shown = placeRefusal(err as CreateRefusal);
      setSaved(shown.projectId);
      setError(shown.field, { message: shown.message });
    }
  });

  const rootError = formState.errors.root?.message;
  const line = watch('businessLine');
  const noLines = known && lines.length === 0;
  const isNewLine = !!line && !lines.some((l) => l.toLowerCase() === line.toLowerCase());
  const lineAdmins = (lineHolders.data?.holders ?? []).map((h) => h.name);
  const lineHint = isNewLine
    ? 'Added to this team’s business lines when you create the project. Cancel leaves nothing behind.'
    : noLines && !canSettings
      ? `Only a team admin adds business lines. ${lineAdmins.length ? `Ask ${lineAdmins.join(' or ')}.` : 'Ask a team admin.'}`
      : canSettings
        ? 'Optional. Type a name that is not listed to add it.'
        : undefined;
  return (
    <>
      <DialogShell
        open={open}
        onOpenChange={(o) => (o ? onOpenChange(true) : close())}
        size="md"
        title="New project"
        description={name.trim() ? `The project’s documents are kept in Knowledge as “Risk: ${name.trim()}”, in this team.` : 'The project’s documents are kept in Knowledge, in this team.'}
        onSubmit={() => void submit()}
        footer={
          <div className="flex w-full items-center justify-end gap-2">
            <Button type="button" variant="outline" onClick={close} disabled={create.isPending}>
              Cancel
            </Button>
            <LoadingButton type="submit" isLoading={create.isPending} disabled={!name.trim() || !kind} data-testid="risk-project-create">
              Create project
            </LoadingButton>
          </div>
        }
      >
        <div className="flex flex-col gap-4" data-testid="risk-new-project">
          {rootError && (
            <div ref={rootRef}>
              <Alert variant="destructive" data-testid="risk-new-project-error">
                <CircleX className="size-4" aria-hidden />
                <AlertDescription className="flex flex-col items-start gap-2">
                  {rootError}
                  {saved && !formState.errors.subject && (
                    <Link href={`/risk/hub/${saved}`} className="underline underline-offset-4" data-testid="risk-new-project-open-saved">
                      Open the project
                    </Link>
                  )}
                </AlertDescription>
              </Alert>
            </div>
          )}
          <FormField id="risk-project-name" label="Name" error={formState.errors.name?.message}>
            <Input id="risk-project-name" {...register('name')} placeholder="e.g. Vendor credit model review" autoFocus aria-invalid={!!formState.errors.name} />
          </FormField>
          <FormField id="risk-project-kind" label="Kind" error={formState.errors.kind?.message}>
            <Controller control={control} name="kind" render={({ field }) => <ChoiceCards name="risk-kind" label="Kind" value={field.value ?? ''} onChange={field.onChange} choices={KIND_CHOICES} />} />
          </FormField>
          {kind === 'built_here' && (
            <FormField id="risk-project-subject" label="Agent or workflow" hint="The project keeps a link, not a copy. If it is deleted, the project says so." error={formState.errors.subject?.message}>
              <Controller
                control={control}
                name="subject"
                render={({ field }) => (
                  <SearchSelect
                    id="risk-project-subject"
                    source={riskSubjectOptions}
                    value={field.value}
                    onChange={(id, o) => field.onChange(o ? { id, label: o.label } : null)}
                    placeholder="Search agents and workflows"
                    searchPlaceholder="Search agents and workflows"
                    emptyText="No agents or workflows match. Only this team’s are listed."
                    renderOption={(o) => (
                      <span className="flex min-w-0 flex-col">
                        <span className="flex min-w-0 items-center gap-2">
                          <span className="truncate">{o.label}</span>
                          {o.hint && <span className="shrink-0 text-xs text-muted-foreground">{o.hint}</span>}
                        </span>
                        {o.disabled && <span className="truncate text-xs text-muted-foreground">{o.disabled}</span>}
                      </span>
                    )}
                    testId="risk-project-subject"
                    error={formState.errors.subject?.message}
                  />
                )}
              />
              {formState.errors.subject && saved && (
                <Link href={`/risk/hub/${saved}`} className="text-sm underline underline-offset-4" data-testid="risk-new-project-open-subject-project">
                  Open that project
                </Link>
              )}
            </FormField>
          )}
          <FormField id="risk-project-line" label="Business line" optional error={formState.errors.businessLine?.message} hint={lineHint}>
            <Controller
              control={control}
              name="businessLine"
              render={({ field }) => (
                <SearchSelect
                  id="risk-project-line"
                  source={fixedOptions(`risk-business-lines:${lines.join('|')}`, lines.map((l) => ({ id: l, label: l })))}
                  value={field.value ? { id: field.value, label: field.value } : null}
                  onChange={(id) => field.onChange(id)}
                  placeholder={noLines && !canSettings ? 'No business lines yet' : 'Choose a business line'}
                  searchPlaceholder={canSettings ? 'Search or type a new business line' : 'Search business lines'}
                  emptyText="No business line matches."
                  noneLabel="No business line"
                  disabled={noLines && !canSettings}
                  testId="risk-project-line"
                  // A team admin adds a line here; it is sent with the project and kept once the project is saved.
                  add={
                    canSettings
                      ? {
                          label: (n) => `Add “${n}” as a business line`,
                          noMatch: (n) => `No business line matches “${n}”.`,
                          note: 'It is added when you create the project. Cancel leaves nothing behind.',
                          onAdd: (n) => field.onChange(n),
                        }
                      : undefined
                  }
                />
              )}
            />
          </FormField>
          <FormField id="risk-project-owner" label="Owner" hint="Who answers for this project. You, unless you pick someone in this team.">
            <Controller
              control={control}
              name="owner"
              render={({ field }) => (
                <SearchSelect
                  id="risk-project-owner"
                  source={riskOwnerOptions}
                  value={field.value ?? null}
                  onChange={(id, o) => field.onChange(o ? { id, label: o.label } : null)}
                  placeholder={owner ? `${owner} (you)` : 'You'}
                  searchPlaceholder="Search people in this team"
                  emptyText="No one in this team matches."
                  noneLabel={owner ? `${owner} (you)` : 'You'}
                  renderOption={(o) => (
                    <span className="flex min-w-0 flex-col">
                      <span className="truncate">{o.label}</span>
                      {o.hint && <span className="truncate text-xs text-muted-foreground">{o.hint}</span>}
                    </span>
                  )}
                  testId="risk-project-owner"
                />
              )}
            />
          </FormField>
            <FormField id="risk-project-residual" label="Risk level" optional hint="Leave it until the first assessment if you are not sure.">
              <Controller
                control={control}
                name="residual"
                render={({ field }) => (
                  <Select value={field.value} onValueChange={field.onChange}>
                    <SelectTrigger id="risk-project-residual" className="w-full">
                      <SelectValue />
                    </SelectTrigger>
                    <SelectContent>
                      <SelectItem value="unrated">Not rated</SelectItem>
                      <SelectItem value="high">High</SelectItem>
                      <SelectItem value="medium">Medium</SelectItem>
                      <SelectItem value="low">Low</SelectItem>
                    </SelectContent>
                  </Select>
                )}
              />
            </FormField>
          <div className="flex items-center gap-2">
            <Switch id="risk-project-uses-ai" checked={watch('usesAi')} onCheckedChange={(on) => setValue('usesAi', on, { shouldDirty: true })} />
            <label htmlFor="risk-project-uses-ai" className="text-sm font-medium">
              Uses AI
            </label>
          </div>
        </div>
      </DialogShell>

      <AlertDialog open={asking} onOpenChange={setAsking}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Discard new project?</AlertDialogTitle>
            <AlertDialogDescription>{name.trim() ? `${name.trim()} has not been created. What you typed is not saved.` : 'The project has not been created. What you chose is not saved.'}</AlertDialogDescription>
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
