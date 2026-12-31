'use client';

import * as React from 'react';
import { useParams, useRouter, useSearchParams } from 'next/navigation';
import { FileText, FlaskConical, Plus } from 'lucide-react';
import { toast } from 'sonner';

import { FieldDialog, placed } from '@/components/document-types/field-dialog';
import { FieldsTable } from '@/components/document-types/fields-table';
import { fieldLabel } from '@/components/document-types/samples-panel';
import { changesOf, DATE_ORDER_LABEL, type DateOrder, draftError, draftOf, INSTRUCTIONS_MAX, inputOf, TIER_LABEL, TIER_NAME, type TypeDraft } from '@/components/document-types/type-draft';
import { TrySheet } from '@/components/document-types/try-sheet';
import { TypeNotShown } from '@/components/document-types/type-not-shown';
import { PageLayout } from '@/components/page-layout';
import { FormField } from '@/components/shared/form-field';
import { LeaveGuard } from '@/components/shared/leave-guard';
import { LockNote } from '@/components/shared/locked-reason';
import { PageSaveActions } from '@/components/shared/page-save-actions';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { useAddDocumentTypeVersion, useDocumentType, useForgetTry, useReadingCost } from '@/hooks/document-type-queries';
import { count, plural } from '@/lib/format';
import type { DocumentType, DocumentTypeVersion, ReadingTier } from '@/lib/types/document-types';

/** Changing a document type: a page that starts from one saved version and saves the next. */
export default function EditDocumentTypePage() {
  const { id } = useParams<{ id: string }>();
  const asked = Number(useSearchParams().get('version'));
  const query = useDocumentType(id);
  const back = `/data/document-types/${id}`;
  if (query.isPending)
    return (
      <PageLayout icon={FileText} title="Edit document type" backHref={back}>
        <PageSkeleton statCards={0} showToolbar={false} tableRows={6} />
      </PageLayout>
    );
  // A background read that fails leaves the form up: only a type that never loaded has nothing to edit.
  if (query.isLoadingError) return <TypeNotShown query={query} />;
  const type = query.data;
  const from = type.versions.find((v) => v.version === asked) ?? type.versions[0];
  if (!type.canEdit)
    return (
      <PageLayout icon={FileText} title={type.name} description={type.description ?? undefined} backHref={back}>
        <LockNote area="documents" action="edit" />
      </PageLayout>
    );
  return <EditForm key={asked || 'newest'} type={type} start={from} back={back} />;
}

const Changed = ({ on }: { on: boolean }) => (on ? <Badge variant="secondary">Changed</Badge> : null);

function EditForm({ type, start, back }: { type: DocumentType; start: DocumentTypeVersion; back: string }) {
  const router = useRouter();
  const save = useAddDocumentTypeVersion();
  const cost = useReadingCost();
  const forgetTry = useForgetTry();
  const [trying, setTrying] = React.useState(false);
  // Held from when the page opened: a version saved by someone else meanwhile must not replace the draft.
  const [{ from, newest }] = React.useState({ from: start, newest: type.latestVersion });
  // Not the mutation's own state, which `set` clears: typing after a save would offer the save again.
  const [stage, setStage] = React.useState<'open' | 'saving' | 'saved'>('open');
  const [draft, setDraft] = React.useState<TypeDraft>(() => draftOf(from));
  // The field open in the dialog: its place, null for a new one.
  const [field, setField] = React.useState<{ index: number | null } | null>(null);
  const changes = changesOf(draft, from);
  const errors = draftError(draft);
  const dirty = changes.size > 0;
  const invalid = !!errors.reviewBelow || !!errors.instructions;
  const next = type.latestVersion + 1;
  // Checks and layouts are not on this page, and carry over from the newest version, whichever one is shown.
  const latest = type.versions[0];
  const carries = latest.checks.length + latest.templates.length > 0;
  const gone = latest.fields.filter((f) => !draft.fields.some((d) => d.key === f.key)).map(fieldLabel);
  const set = (p: Partial<TypeDraft>) => {
    setDraft((d) => ({ ...d, ...p }));
    save.reset();
  };
  const standard = cost.data?.teamDefault;
  const prices = cost.data?.tiers.map((t) => `about $${t.perPage} a page with ${TIER_NAME[t.tier]}`).join(', ');

  const submit = async () => {
    if (stage !== 'open' || !dirty || invalid) return;
    setStage('saving');
    try {
      const saved = await save.mutateAsync({ id: type.id, input: inputOf(draft) });
      setStage('saved');
      forgetTry(type.id);
      toast.success(`Saved ${type.name} v${saved.version}`, { description: 'Reads that name no version use it now.' });
      router.push(back);
    } catch {
      // Shown above the form from the mutation's own error; the draft stays.
      setStage('open');
    }
  };

  return (
    <PageLayout icon={FileText} title={`Edit ${type.name}`} description={`Starts from v${from.version}. Saving makes v${next}; earlier versions stay as they are.`} backHref={back}>
      <LeaveGuard unsaved={dirty && stage !== 'saved'} />
      <PageSaveActions
        dirty={dirty}
        saving={stage !== 'open'}
        invalid={invalid}
        form="type-form"
        onDiscard={() => {
          setDraft(draftOf(from));
          save.reset();
        }}
        label={`Save v${next}`}
        testId="save-version"
        extra={
          <>
            <span className="text-sm text-muted-foreground tabular-nums max-sm:hidden" role="status" data-testid="unsaved-changes">
              {dirty ? `${plural(changes.size, 'change')} not saved` : 'No changes yet'}
            </span>
            <Button type="button" variant="outline" size="sm" disabled={!dirty || invalid} onClick={() => setTrying(true)} data-testid="try-type">
              <FlaskConical className="size-4" /> Try
            </Button>
          </>
        }
      />
      <div className="flex flex-col gap-6 pb-4" data-testid="type-editor">
        {save.isError && (
          <Alert variant="destructive" data-testid="save-refused">
            <AlertTitle>v{next} was not saved</AlertTitle>
            <AlertDescription>
              <p>{save.error.message}</p>
              {carries && <p>If it names a check or a layout, put back the field it reads: those are changed through the API.</p>}
            </AlertDescription>
          </Alert>
        )}
        {type.latestVersion > newest && stage === 'open' && (
          <Alert data-testid="newer-version">
            <AlertTitle>v{type.latestVersion} was saved while you were editing</AlertTitle>
            <AlertDescription>Saving makes v{next} from what is on this page, without the changes in v{type.latestVersion}.</AlertDescription>
          </Alert>
        )}
        {carries && gone.length > 0 && stage === 'open' && (
          <Alert data-testid="removed-fields">
            <AlertTitle>v{next} is without {gone.join(', ')}</AlertTitle>
            <AlertDescription>Checks that use a removed field are dropped when you save, and layouts that read one stop being used.</AlertDescription>
          </Alert>
        )}
        <section className="flex max-w-3xl flex-col gap-4">
          <h2 className="text-base font-medium">Instructions</h2>
          <FormField id="type-instructions" label="What every read is told" optional action={<Changed on={changes.has('instructions')} />} error={errors.instructions} hint={`Up to ${count(INSTRUCTIONS_MAX)} characters. They go into every read of this type.`}>
            <Textarea id="type-instructions" data-testid="type-instructions" rows={5} value={draft.instructions} aria-invalid={!!errors.instructions} onChange={(e) => set({ instructions: e.target.value })} placeholder="e.g. The insurer is the name in the letterhead." />
          </FormField>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField id="type-dates" label="Dates" action={<Changed on={changes.has('dateOrder')} />} hint="Used when a date can be read both ways.">
              <Select value={draft.dateOrder} onValueChange={(v) => set({ dateOrder: v as DateOrder })}>
                <SelectTrigger id="type-dates" data-testid="type-dates" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(Object.keys(DATE_ORDER_LABEL) as DateOrder[]).map((o) => (
                    <SelectItem key={o} value={o}>
                      {DATE_ORDER_LABEL[o]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </FormField>
            <FormField id="type-reading" label="Reading" action={<Changed on={changes.has('readingTier')} />} hint={prices && `${prices.charAt(0).toUpperCase()}${prices.slice(1)}.`}>
              <Select value={draft.readingTier} onValueChange={(v) => set({ readingTier: v as TypeDraft['readingTier'] })}>
                <SelectTrigger id="type-reading" data-testid="type-reading" className="w-full">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value="team">Team default{standard ? ` (${TIER_NAME[standard]})` : ''}</SelectItem>
                  {(Object.keys(TIER_LABEL) as ReadingTier[]).map((t) => (
                    <SelectItem key={t} value={t}>
                      {TIER_LABEL[t]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </FormField>
          </div>
        </section>
        <section className="flex flex-col gap-3 border-t pt-4">
          <div className="flex items-center justify-between gap-2">
            <h2 className="text-base font-medium">Fields</h2>
            <Button type="button" variant="outline" size="sm" onClick={() => setField({ index: null })} data-testid="add-field">
              <Plus className="size-4" /> Add field
            </Button>
          </div>
          <FieldsTable
            fields={draft.fields}
            changed={(key) => changes.has(`field:${key}`)}
            onOpen={(index) => setField({ index })}
            onRemove={(index) => set({ fields: draft.fields.filter((_, i) => i !== index) })}
          />
        </section>
        {/* The page's one-line fields: Enter in one presses the header's Save. */}
        <form
          id="type-form"
          className="flex max-w-3xl flex-col gap-4 border-t pt-4"
          onSubmit={(e) => {
            e.preventDefault();
            void submit();
          }}
        >
          <h2 className="text-base font-medium">Whole document</h2>
          <div className="flex items-start justify-between gap-3">
            <div className="flex flex-col gap-0.5">
              <Label htmlFor="type-many">
                Several records <Changed on={changes.has('many')} />
              </Label>
              <p className="text-xs text-muted-foreground">One document can name several people or accounts, each read as its own record.</p>
            </div>
            <Switch id="type-many" checked={draft.many} onCheckedChange={(many) => set({ many })} />
          </div>
          <div className="grid gap-4 sm:grid-cols-2">
            <FormField id="type-review" label="Review below" optional action={<Changed on={changes.has('reviewBelow')} />} error={errors.reviewBelow} hint="Percent, for every field without its own limit.">
              <Input id="type-review" data-testid="type-review" value={draft.reviewBelow} aria-invalid={!!errors.reviewBelow} onChange={(e) => set({ reviewBelow: e.target.value })} inputMode="decimal" placeholder="e.g. 80" />
            </FormField>
            <FormField id="type-note" label="What changed" optional hint="Shown beside the version in the picker.">
              <Input id="type-note" data-testid="type-note" value={draft.note} maxLength={500} onChange={(e) => set({ note: e.target.value })} placeholder="e.g. Added the currency" />
            </FormField>
          </div>
        </form>
      </div>
      <TrySheet typeId={type.id} input={inputOf(draft)} open={trying} onOpenChange={setTrying} />
      {field && (
        <FieldDialog
          fields={draft.fields}
          index={field.index}
          onClose={() => setField(null)}
          onDone={(f) => {
            set({ fields: placed(draft.fields, field.index, f) });
            setField(null);
          }}
        />
      )}
    </PageLayout>
  );
}
