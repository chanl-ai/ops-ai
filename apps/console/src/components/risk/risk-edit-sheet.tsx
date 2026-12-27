'use client';

import * as React from 'react';
import { zodResolver } from '@hookform/resolvers/zod';
import { RefreshCw } from 'lucide-react';
import { Controller, useForm } from 'react-hook-form';
import { toast } from 'sonner';
import { z } from 'zod';

import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Sheet, SheetContent, SheetDescription, SheetFooter, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Textarea } from '@/components/ui/textarea';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { SaveProblem } from '@/components/shared/save-problem';
import { ChoiceCards } from '@/components/shared/setting/choice-cards';
import { SearchSelect } from '@/components/shared/search-select';
import { RiskBadge } from '@/components/status-badges';
import { riskOwnerOptions } from '@/hooks/options-queries';
import { type RiskEntry, type RiskEntryChange, useAddRisk, useEditRisk, useRiskAssessmentForm } from '@/hooks/risk-queries';
import { ApiError } from '@/lib/api/contract';

const RATINGS = ['1', '2', '3', '4', '5'] as const;
const RATING_WORDS: Record<(typeof RATINGS)[number], string> = { '1': '1 · Rare', '2': '2 · Unlikely', '3': '3 · Possible', '4': '4 · Likely', '5': '5 · Almost certain' };
const IMPACT_WORDS: Record<(typeof RATINGS)[number], string> = { '1': '1 · Minor', '2': '2 · Moderate', '3': '3 · Serious', '4': '4 · Major', '5': '5 · Severe' };
const ORIGIN_CHOICES = [
  { value: 'internal', title: 'Internal', description: 'Comes from how your company builds or runs it' },
  { value: 'third_party', title: 'Third party', description: 'Comes from a vendor, model provider or partner' },
];

/** The lowest score of each band on the 5 by 5 grid, as platform-service bands it: the preview reads what the save will. */
export const bandOf = (score: number) => (score >= 15 ? 'high' : score >= 5 ? 'medium' : 'low');
export const BAND_SCALE = 'Likelihood × impact: 1 to 4 is low, 5 to 14 medium, 15 to 25 high.';

// The limits platform-service holds for each field, so the sheet refuses what the server would.
const long = z.string().trim().max(2000, 'Keep this to 2,000 characters or fewer.');
const rating = z.enum(RATINGS).or(z.literal(''));
const schema = z
  .object({
    title: z.string().trim().min(1, 'Name the risk.').max(200, 'Keep the title to 200 characters or fewer.'),
    category: z.string().trim().min(1, 'Give the risk a category.').max(80, 'Keep the category to 80 characters or fewer.'),
    origin: z.enum(['internal', 'third_party'], { error: 'Say where the risk comes from.' }),
    likelihood: z.enum(RATINGS, { error: 'Rate the likelihood.' }),
    impact: z.enum(RATINGS, { error: 'Rate the impact.' }),
    residualLikelihood: rating,
    residualImpact: rating,
    cause: long,
    consequence: long,
    mitigation: long,
    dueOn: z.string(),
    owner: z.object({ id: z.string(), label: z.string() }).nullable(),
  })
  .refine((v) => (v.residualLikelihood === '') === (v.residualImpact === ''), {
    path: ['residualImpact'],
    message: 'Rate both after controls, or leave both empty.',
  });
type Values = z.input<typeof schema>;

const EMPTY: Values = {
  title: '',
  category: '',
  origin: '' as unknown as Values['origin'],
  likelihood: '' as unknown as Values['likelihood'],
  impact: '' as unknown as Values['impact'],
  residualLikelihood: '',
  residualImpact: '',
  cause: '',
  consequence: '',
  mitigation: '',
  dueOn: '',
  owner: null,
};

const str = (n: number | null | undefined) => (n == null ? '' : String(n)) as Values['residualLikelihood'];
const valuesOf = (e: RiskEntry, ownerLabel?: string): Values => ({
  title: e.title,
  category: e.category,
  origin: e.origin,
  likelihood: String(e.likelihood) as Values['likelihood'],
  impact: String(e.impact) as Values['impact'],
  residualLikelihood: str(e.residualLikelihood),
  residualImpact: str(e.residualImpact),
  cause: e.cause ?? '',
  consequence: e.consequence ?? '',
  mitigation: e.mitigation ?? '',
  dueOn: e.dueOn ?? '',
  owner: e.owner ? { id: e.owner, label: ownerLabel ?? 'Owner' } : null,
});

const num = (s: string) => (s === '' ? null : Number(s));
const text = (s: string) => s.trim() || null;
/** The body a save sends: every field for a new risk; for a change, only what differs from the saved risk. */
function bodyOf(v: Values) {
  return {
    title: v.title.trim(),
    category: v.category.trim(),
    origin: v.origin,
    likelihood: Number(v.likelihood),
    impact: Number(v.impact),
    residualLikelihood: num(v.residualLikelihood),
    residualImpact: num(v.residualImpact),
    cause: text(v.cause),
    consequence: text(v.consequence),
    mitigation: text(v.mitigation),
    dueOn: v.dueOn || null,
    owner: v.owner?.id ?? null,
  };
}

const newRiskId = () => `re_${Array.from(crypto.getRandomValues(new Uint8Array(12)), (b) => (b % 36).toString(36)).join('')}`;

/**
 * Adds a risk to a project's register, or changes one. A new risk's id is made once per opening and kept until a save
 * lands, so pressing Save again after a lost reply returns the saved risk. A change sends only the fields that differ,
 * from the revision the sheet opened on; when someone changed the risk since, the sheet says so and reloads it.
 */
export function RiskEditSheet({
  open,
  onOpenChange,
  projectId,
  entry,
  ownerLabel,
  onReload,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  projectId: string;
  /** The risk to change; absent to add one. */
  entry?: RiskEntry;
  ownerLabel?: string;
  /** Reads the register again after a stale save, so `entry` carries the other person's change. */
  onReload: () => Promise<unknown>;
}) {
  const add = useAddRisk(projectId);
  const edit = useEditRisk(projectId);
  const save = entry ? edit : add;
  const riskId = React.useRef('');
  const reloading = React.useRef(false);
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: EMPTY });
  const { register, control, handleSubmit, reset, watch, formState } = form;
  React.useEffect(() => {
    if (!open) return;
    riskId.current = newRiskId();
    reset(entry ? valuesOf(entry, ownerLabel) : EMPTY);
    add.reset();
    edit.reset();
    // The form starts again only when the sheet opens, or after a reload brings the other person's change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  React.useEffect(() => {
    if (!reloading.current || !entry) return;
    reloading.current = false;
    reset(valuesOf(entry, ownerLabel));
    edit.reset();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [entry?.revision]);

  const [l, i, rl, ri] = watch(['likelihood', 'impact', 'residualLikelihood', 'residualImpact']);
  const inherent = l && i ? Number(l) * Number(i) : null;
  const residual = rl && ri ? Number(rl) * Number(ri) : null;
  const stale = save.error instanceof ApiError && save.error.code === 'stale_revision';

  const submit = handleSubmit(async (v) => {
    const body = bodyOf(v);
    try {
      if (!entry) {
        const made = await add.mutateAsync({ id: riskId.current, ...body });
        toast.success(`Added ${made.title} to the register`);
      } else {
        const was = bodyOf(valuesOf(entry));
        // Where a risk comes from is set when it is added; a change cannot move it.
        const { origin: _origin, ...editable } = body;
        const changed = Object.fromEntries(Object.entries(editable).filter(([k, x]) => was[k as keyof typeof was] !== x)) as Partial<RiskEntryChange>;
        // The two ratings after controls are checked together on the server, so a change to one sends both.
        if ('residualLikelihood' in changed || 'residualImpact' in changed) Object.assign(changed, { residualLikelihood: body.residualLikelihood, residualImpact: body.residualImpact });
        if (Object.keys(changed).length === 0) return onOpenChange(false);
        const saved = await edit.mutateAsync({ riskId: entry.id, body: { ...changed, revision: entry.revision } });
        toast.success(`Saved ${saved.title}`);
      }
      onOpenChange(false);
    } catch (err) {
      // A different risk already holds this id: a new id lets the next press add this one.
      if (err instanceof ApiError && err.code === 'already_created') riskId.current = newRiskId();
    }
  });

  const reload = async () => {
    reloading.current = true;
    await onReload();
  };

  return (
    <Sheet open={open} onOpenChange={(o) => (save.isPending ? undefined : onOpenChange(o))}>
      <SheetContent className="w-full gap-0 sm:max-w-xl" data-testid="risk-edit-sheet">
        <SheetHeader className="border-b">
          <SheetTitle>{entry ? 'Change risk' : 'Add a risk'}</SheetTitle>
          <SheetDescription>
            {entry ? 'Changes are saved to the register with your name. A change to an approved project sends it back for changes.' : 'The risk is saved to this project’s register. Adding one to an approved project sends it back for changes.'}
          </SheetDescription>
        </SheetHeader>
        <form id="risk-edit-form" onSubmit={(e) => void submit(e)} className="min-h-0 flex-1 space-y-4 overflow-y-auto p-4" noValidate>
          {stale ? (
            <Alert variant="destructive" data-testid="risk-edit-stale">
              <RefreshCw className="size-4" aria-hidden />
              <AlertTitle>Someone changed this risk since you opened it</AlertTitle>
              <AlertDescription className="flex flex-col items-start gap-2">
                Reload to see their change, then make yours again.
                <Button type="button" size="sm" variant="outline" onClick={() => void reload()} data-testid="risk-edit-reload">
                  Reload
                </Button>
              </AlertDescription>
            </Alert>
          ) : (
            <SaveProblem error={save.error} />
          )}
          <FormField id="risk-title" label="Title" error={formState.errors.title?.message}>
            <Input id="risk-title" {...register('title')} placeholder="e.g. Model gives outdated rates to customers" autoFocus aria-invalid={!!formState.errors.title} data-testid="risk-title" />
          </FormField>
          <FormField id="risk-category" label="Category" hint="Your team’s own words, such as Privacy, Fairness or Vendor." error={formState.errors.category?.message}>
            <Input id="risk-category" {...register('category')} placeholder="e.g. Privacy" aria-invalid={!!formState.errors.category} data-testid="risk-category" />
          </FormField>
          {entry ? (
            <FormField id="risk-origin" label="Comes from" hint="Set when the risk was added.">
              <p id="risk-origin" className="text-sm" data-testid="risk-origin-fixed">
                {ORIGIN_CHOICES.find((c) => c.value === entry.origin)?.title}
              </p>
            </FormField>
          ) : (
            <FormField id="risk-origin" label="Comes from" error={formState.errors.origin?.message}>
              <Controller control={control} name="origin" render={({ field }) => <ChoiceCards name="risk-origin" label="Comes from" value={field.value ?? ''} onChange={field.onChange} choices={ORIGIN_CHOICES} />} />
            </FormField>
          )}

          <fieldset className="space-y-3 rounded-lg border p-4" data-testid="risk-rating">
            <legend className="px-1 text-sm font-semibold">Rating before controls</legend>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <RatingField name="likelihood" label="Likelihood" words={RATING_WORDS} control={control} error={formState.errors.likelihood?.message} />
              <RatingField name="impact" label="Impact" words={IMPACT_WORDS} control={control} error={formState.errors.impact?.message} />
            </div>
            <Score score={inherent} testId="risk-inherent" />
          </fieldset>

          <fieldset className="space-y-3 rounded-lg border p-4" data-testid="risk-residual">
            <legend className="px-1 text-sm font-semibold">Rating after controls (optional)</legend>
            <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
              <RatingField name="residualLikelihood" label="Likelihood" words={RATING_WORDS} control={control} clearable />
              <RatingField name="residualImpact" label="Impact" words={IMPACT_WORDS} control={control} clearable error={formState.errors.residualImpact?.message} />
            </div>
            <Score score={residual} testId="risk-residual-score" />
          </fieldset>
          <p className="text-xs text-muted-foreground">{BAND_SCALE}</p>

          <FormField id="risk-cause" label="Cause" optional error={formState.errors.cause?.message}>
            <Textarea id="risk-cause" rows={2} {...register('cause')} data-testid="risk-cause" />
          </FormField>
          <FormField id="risk-consequence" label="Consequence" optional error={formState.errors.consequence?.message}>
            <Textarea id="risk-consequence" rows={2} {...register('consequence')} data-testid="risk-consequence" />
          </FormField>
          <FormField id="risk-mitigation" label="Mitigation" optional error={formState.errors.mitigation?.message}>
            <Textarea id="risk-mitigation" rows={2} {...register('mitigation')} data-testid="risk-mitigation" />
          </FormField>
          <FormField id="risk-owner" label="Owner" optional>
            <Controller
              control={control}
              name="owner"
              render={({ field }) => (
                <SearchSelect
                  id="risk-owner"
                  source={riskOwnerOptions}
                  value={field.value}
                  onChange={(id, o) => field.onChange(o ? { id, label: o.label } : null)}
                  placeholder="No owner"
                  searchPlaceholder="Search people by name or email"
                  emptyText="No one in this team matches."
                  noneLabel="No owner"
                  testId="risk-owner"
                />
              )}
            />
          </FormField>
          <FormField id="risk-due" label="Due" optional>
            <Input id="risk-due" type="date" {...register('dueOn')} className="w-full sm:w-48" data-testid="risk-due" />
          </FormField>
        </form>
        <SheetFooter className="flex-row justify-end gap-2 border-t">
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)} disabled={save.isPending}>
            Cancel
          </Button>
          <LoadingButton type="submit" form="risk-edit-form" isLoading={save.isPending} loadingText="Saving" disabled={stale} data-testid="risk-edit-save">
            {entry ? 'Save changes' : 'Add risk'}
          </LoadingButton>
        </SheetFooter>
      </SheetContent>
    </Sheet>
  );
}

type RatingName = 'likelihood' | 'impact' | 'residualLikelihood' | 'residualImpact';

function RatingField({
  name,
  label,
  words,
  control,
  error,
  clearable,
}: {
  name: RatingName;
  label: string;
  words: Record<string, string>;
  control: ReturnType<typeof useForm<Values>>['control'];
  error?: string;
  clearable?: boolean;
}) {
  const id = `risk-${name}`;
  const form = useRiskAssessmentForm();
  return (
    <FormField id={id} label={label} error={error}>
      <Controller
        control={control}
        name={name}
        render={({ field }) => (
          <Select value={field.value || (clearable ? 'none' : undefined)} onValueChange={(v) => field.onChange(v === 'none' ? '' : v)}>
            <SelectTrigger id={id} className="w-full" aria-invalid={!!error} data-testid={id}>
              <SelectValue placeholder="Choose 1 to 5" />
            </SelectTrigger>
            <SelectContent>
              {clearable && <SelectItem value="none">{form.data?.unrated.label ?? '—'}</SelectItem>}
              {RATINGS.map((r) => (
                <SelectItem key={r} value={r}>
                  {words[r]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
      />
    </FormField>
  );
}

function Score({ score, testId }: { score: number | null; testId: string }) {
  return (
    <p className="flex items-center gap-2 text-sm" data-testid={testId}>
      <span className="text-muted-foreground">Score</span>
      {score === null ? (
        <span className="text-muted-foreground">No score</span>
      ) : (
        <>
          <span className="font-medium tabular-nums">{score}</span>
          <RiskBadge risk={bandOf(score)} />
        </>
      )}
    </p>
  );
}
