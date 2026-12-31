'use client';

import * as React from 'react';
import { ArrowLeft, ChevronDown, Plus } from 'lucide-react';

import { FieldsTable } from '@/components/document-types/fields-table';
import { fieldLabel } from '@/components/document-types/samples-panel';
import { confidenceOf, percentText } from '@/components/document-types/type-draft';
import { FIELD_TYPE_LABELS, nested, PLAIN_TYPES } from '@/components/document-types/version-fields-editor';
import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { TagInput } from '@/components/shared/tag-input';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import type { DocumentField, DocumentFieldType } from '@/lib/types/document-types';
import { slugify } from '@/lib/validation/names';

const KEY = /^[a-z0-9_]+$/;
const keyFrom = (label: string) => slugify(label, { sep: '_', width: 64 });

interface Form {
  label: string;
  /** Typed over the one made from the label; only a new field's key can be set. */
  key: string | null;
  description: string;
  type: DocumentFieldType;
  required: boolean;
  options: string[];
  reviewBelow: string;
  columns: DocumentField[];
}
/** One field on the way down: a list's column is opened over the list, and Done goes back to it. */
interface Level {
  form: Form;
  /** The field as it was opened; absent for a new one. */
  start?: DocumentField;
  /** Keys its neighbours use. */
  taken: string[];
  /** Its place among its parent's columns; null for a new one. */
  index: number | null;
}
type Errors = Partial<Record<'label' | 'key' | 'options' | 'reviewBelow', string>>;

const formOf = (f?: DocumentField): Form => ({
  label: f?.label ?? '',
  key: null,
  description: f?.description ?? '',
  type: f?.type ?? 'text',
  required: !!f?.required,
  options: f?.options ?? [],
  reviewBelow: percentText(f?.reviewBelow),
  columns: f?.fields ?? [],
});
const levelOf = (fields: DocumentField[], index: number | null): Level => ({
  form: formOf(index === null ? undefined : fields[index]),
  start: index === null ? undefined : fields[index],
  taken: fields.filter((_, i) => i !== index).map((f) => f.key),
  index,
});
/** `fields` with `field` in the place `index` names, or added at the end. */
export const placed = (fields: DocumentField[], index: number | null, field: DocumentField) => (index === null ? [...fields, field] : fields.map((f, i) => (i === index ? field : f)));

const keyOf = ({ form, start }: Level) => start?.key ?? form.key?.trim() ?? keyFrom(form.label);

function errorsOf(level: Level): Errors {
  const { form, start, taken } = level;
  const key = keyOf(level);
  const out: Errors = {};
  if (!start && !form.label.trim()) out.label = 'Name the field.';
  else if (!start && !KEY.test(key)) out.key = 'Use lowercase letters, digits and underscores.';
  else if (!start && taken.includes(key)) out.key = `Another field has the key ${key}.`;
  if (form.type === 'enum' && !form.options.length) out.options = 'Add at least one value.';
  if (confidenceOf(form.reviewBelow) === undefined) out.reviewBelow = 'Enter a percent from 0 to 100.';
  return out;
}

function fieldFrom(level: Level): DocumentField {
  const { form, start } = level;
  // A field's rules (its pattern and clean-up) are written for its type, so another type starts without them. A field
  // saved with no type is text.
  const kept: Partial<DocumentField> = start && (start.type ?? 'text') === form.type ? start : { alwaysReview: start?.alwaysReview, keyField: start?.keyField };
  return {
    ...kept,
    key: keyOf(level),
    type: form.type,
    label: form.label.trim() || undefined,
    description: form.description.trim() || undefined,
    required: form.required || undefined,
    options: form.type === 'enum' ? form.options : undefined,
    reviewBelow: confidenceOf(form.reviewBelow) ?? undefined,
    fields: nested(form.type) ? form.columns : undefined,
  };
}

/** One field of a version, with a list's or a group's own fields opened inside it. Nothing is saved until the page is. */
export function FieldDialog({ fields, index, onClose, onDone }: { fields: DocumentField[]; /** Null adds one. */ index: number | null; onClose: () => void; onDone: (field: DocumentField) => void }) {
  const [levels, setLevels] = React.useState<Level[]>(() => [levelOf(fields, index)]);
  const [errors, setErrors] = React.useState<Errors>({});
  const [details, setDetails] = React.useState(false);
  const level = levels[levels.length - 1];
  const parent = levels.length > 1 ? levels[levels.length - 2] : undefined;
  const { form, start } = level;

  const show = (next: Level[]) => {
    setLevels(next);
    setErrors({});
    setDetails(false);
  };
  const set = (p: Partial<Form>) => {
    setLevels([...levels.slice(0, -1), { ...level, form: { ...form, ...p } }]);
    setErrors({});
  };
  const done = () => {
    const found = errorsOf(level);
    setErrors(found);
    if (found.key) setDetails(true);
    if (Object.values(found).some(Boolean)) return;
    const field = fieldFrom(level);
    if (!parent) return onDone(field);
    show([...levels.slice(0, -2), { ...parent, form: { ...parent.form, columns: placed(parent.form.columns, level.index, field) } }]);
  };
  const parentName = parent && (parent.form.label || parent.start?.key || 'the list');

  return (
    <DialogShell
      open
      onOpenChange={(o) => !o && onClose()}
      size="lg"
      title={start ? 'Edit field' : 'Add field'}
      description={parentName ? `A field inside ${parentName}.` : undefined}
      onSubmit={done}
      data-testid="field-dialog"
      footer={
        <>
          {parent ? (
            <Button type="button" variant="outline" onClick={() => show(levels.slice(0, -1))}>
              <ArrowLeft className="size-4" /> Back
            </Button>
          ) : (
            <Button type="button" variant="outline" onClick={onClose}>
              Cancel
            </Button>
          )}
          <Button type="submit" data-testid="field-done">
            Done
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4">
        <FormField id="field-label" label="Label" error={errors.label}>
          <Input id="field-label" data-testid="field-label" value={form.label} aria-invalid={!!errors.label} onChange={(e) => set({ label: e.target.value })} placeholder={start?.key ?? 'e.g. Policy number'} />
        </FormField>
        <FormField id="field-note" label="Note for the reader" optional hint="Where it is printed, or which of two values to take.">
          <Textarea id="field-note" data-testid="field-note" rows={3} value={form.description} onChange={(e) => set({ description: e.target.value })} placeholder="e.g. Printed at the top right" />
        </FormField>
        <FormField id="field-type" label="Type">
          <Select value={form.type} disabled={nested(form.type)} onValueChange={(v) => set({ type: v as DocumentFieldType })}>
            <SelectTrigger id="field-type" data-testid="field-type" className="w-full">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(nested(form.type) ? [form.type] : PLAIN_TYPES).map((t) => (
                <SelectItem key={t} value={t}>
                  {FIELD_TYPE_LABELS[t]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </FormField>
        <FormField id="field-review" label="Review below" error={errors.reviewBelow} hint={start?.alwaysReview ? 'This field always goes to a person.' : 'Percent. Empty uses the type’s limit.'}>
          <Input id="field-review" data-testid="field-review" value={form.reviewBelow} disabled={!!start?.alwaysReview} aria-invalid={!!errors.reviewBelow} onChange={(e) => set({ reviewBelow: e.target.value })} inputMode="decimal" placeholder="e.g. 90" />
        </FormField>
        {form.type === 'enum' && (
          <FormField id="field-options" label="Allowed values" error={errors.options} hint="Press Enter after each one.">
            <TagInput id="field-options" value={form.options} onChange={(options) => set({ options })} placeholder="e.g. Urgent" invalid={!!errors.options} />
          </FormField>
        )}
        {nested(form.type) && (
          <section className="flex flex-col gap-2" aria-label="Fields inside">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-sm font-medium">{form.type === 'list' ? 'Read for each row' : 'Fields inside'}</h3>
              <Button type="button" variant="outline" size="sm" onClick={() => show([...levels, levelOf(form.columns, null)])}>
                <Plus className="size-4" /> Add field
              </Button>
            </div>
            <FieldsTable fields={form.columns} testId="columns-table" onOpen={(i) => show([...levels, levelOf(form.columns, i)])} onRemove={(i) => set({ columns: form.columns.filter((_, n) => n !== i) })} />
          </section>
        )}
        <div className="flex items-start justify-between gap-3">
          <div className="flex flex-col gap-0.5">
            <Label htmlFor="field-required">Required</Label>
            <p className="text-xs text-muted-foreground">A document without it goes to a person.</p>
          </div>
          <Switch id="field-required" checked={form.required} onCheckedChange={(required) => set({ required })} />
        </div>
        <Collapsible open={details} onOpenChange={setDetails}>
          <CollapsibleTrigger asChild>
            <Button type="button" variant="ghost" size="sm" className="-ml-2 text-muted-foreground">
              <ChevronDown className={details ? 'size-4 rotate-180' : 'size-4'} /> Details
            </Button>
          </CollapsibleTrigger>
          <CollapsibleContent className="pt-2">
            {start ? (
              <p className="text-xs text-muted-foreground">
                Key: <code className="font-mono">{start.key}</code>. Set when {fieldLabel(start)} was made; workflows use it.
              </p>
            ) : (
              <FormField id="field-key" label="Key" error={errors.key} hint="Workflows use it. It cannot change once saved.">
                <Input id="field-key" data-testid="field-key" className="font-mono" value={form.key ?? keyFrom(form.label)} aria-invalid={!!errors.key} onChange={(e) => set({ key: e.target.value })} placeholder="e.g. policy_no" />
              </FormField>
            )}
          </CollapsibleContent>
        </Collapsible>
      </div>
    </DialogShell>
  );
}
