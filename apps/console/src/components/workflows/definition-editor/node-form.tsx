'use client';

import * as React from 'react';
import { ChevronDown, Plus, X } from 'lucide-react';

import { FormField } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { useEngineOptions } from '@/hooks/engine-queries';
import { AccountSelect } from '@/components/connections/account-select';
import { JsonInput } from '@/components/shared/json-input';
import { asList, asObject, NONE, schemaChoices, without, type Schema } from '@/components/shared/schema-form';

import { RichTextEditor } from '@/components/shared/rich-text-editor';

import { chipFor, FieldChip, FieldPicker, FieldSourceContext } from './field-picker';
import { promptEditorFor } from './prompt-field';

import { settingDefaultLabel } from '@/lib/setting-default-label';
import type { EngineOption, NodeForm, NodeFormField, OptionSource } from '@/lib/types/engine';

type Params = Record<string, unknown>;

export interface StepRef {
  id: string;
  label: string;
  type: string;
  /** The step type's name in words ("Human review"), shown beside the step's own name. */
  typeLabel: string;
}

/** The node's neighbours: `all` other steps (a review names the tool step it approves, which runs after it), and the
 * `earlier` steps a mapping can read, since only their output exists when this one runs. */
export interface StepRefs {
  all: StepRef[];
  earlier: StepRef[];
}

/** A saved name or id in words: `apply_tool_access` reads "Apply tool access". */
const spoken = (id: string) => {
  const words = id.replace(/[_-]+/g, ' ').replace(/([a-z])([A-Z])/g, '$1 $2').trim().toLowerCase();
  return words.charAt(0).toUpperCase() + words.slice(1);
};

export { schemaChoices };

/**
 * A node's settings as the form its type declares (`ui`): one control per parameter, in the type's order. The form
 * reads and writes the same parameter object a JSON edit would, and the server checks every save against the
 * type's schema whatever produced it.
 */
export function NodeSettingsForm({
  form,
  schema: raw,
  value,
  steps,
  idPrefix,
  onChange,
  errors,
  testIds,
  advanced,
  nodeType,
  renderField,
}: {
  form: NodeForm;
  schema: Record<string, unknown>;
  value: Params;
  steps: StepRefs;
  idPrefix: string;
  onChange: (next: Params) => void;
  /** The server's check messages by parameter name, each shown under its field. */
  errors?: Record<string, string>;
  /** A control's test id, by parameter name. */
  testIds?: Record<string, string>;
  /** Settings drawn inside a closed "Advanced" section, after the rest. */
  advanced?: string[];
  /** The step's type id; the agent step's prompt is written in the text editor. */
  nodeType?: string;
  /** Draws a setting itself, label and all; undefined leaves it to the form. */
  renderField?: (name: string, spec: NodeFormField) => React.ReactNode | undefined;
}) {
  const schema = raw as Schema;
  const required = new Set(schema.required ?? []);
  const field = (name: string) => {
    const spec = form.fields[name];
    const id = `${idPrefix}-${name}`;
    const own = renderField?.(name, spec);
    if (own !== undefined) return <React.Fragment key={name}>{own}</React.Fragment>;
    return (
      <FormField key={name} id={id} label={spec.label} optional={!required.has(name)} hint={spec.help} error={errors?.[name]}>
        <FieldControl id={id} spec={spec} schema={schema.properties?.[name] ?? {}} value={value[name]} steps={steps} promptEditor={nodeType ? promptEditorFor(nodeType, name, value) : null} onChange={(v) => onChange(without(value, name, v))} testId={testIds?.[name]} />
      </FormField>
    );
  };
  const [advancedOpen, setAdvancedOpen] = React.useState(false);
  const later = form.order.filter((n) => advanced?.includes(n));
  return (
    <div className="flex flex-col gap-4" data-testid="node-settings-form">
      {form.order.filter((n) => !later.includes(n)).map(field)}
      {later.length > 0 && (
        <Collapsible open={advancedOpen} onOpenChange={setAdvancedOpen} data-testid="node-settings-advanced">
          <CollapsibleTrigger asChild>
            <Button type="button" variant="ghost" size="sm" className="-ml-2 self-start" data-testid="node-settings-advanced-open">
              <ChevronDown className={advancedOpen ? '' : '-rotate-90'} /> Advanced
            </Button>
          </CollapsibleTrigger>
          <CollapsibleContent className="flex flex-col gap-4 pt-2">{later.map(field)}</CollapsibleContent>
        </Collapsible>
      )}
    </div>
  );
}

function FieldControl({ id, spec, schema, value, steps, onChange, testId, promptEditor }: { id: string; spec: NodeFormField; schema: Schema; value: unknown; steps: StepRefs; onChange: (v: unknown) => void; testId?: string; promptEditor?: ReturnType<typeof promptEditorFor> }) {
  // The step sheet's disabled fieldset locks inputs and textareas but not a contenteditable, so the text editor is told.
  const { readOnly } = React.useContext(FieldSourceContext);
  switch (spec.widget) {
    case 'text':
      return <Input id={id} value={typeof value === 'string' ? value : ''} placeholder={spec.placeholder ?? (typeof schema.default === 'string' ? `e.g. ${schema.default}` : undefined)} onChange={(e) => onChange(e.target.value || undefined)} data-field={id} />;
    case 'textarea':
      if (promptEditor) return <div className="overflow-hidden rounded-md border bg-card" data-field={id}><RichTextEditor value={typeof value === 'string' ? value : ''} onChange={(t) => onChange(t || undefined)} readOnly={readOnly} context={promptEditor.context} mentions={promptEditor.mentions} ariaLabel={spec.label} placeholder="What the agent is asked to do. Type / for headings and lists." testId={`${id}-text`} id={id} /></div>;
      return <Textarea id={id} value={typeof value === 'string' ? value : ''} rows={4} onChange={(e) => onChange(e.target.value || undefined)} data-field={id} />;
    case 'number':
      return <Input id={id} type="number" inputMode="decimal" max={spec.max} value={typeof value === 'number' ? String(Math.min(value, spec.max ?? value)) : ''} onChange={(e) => onChange(e.target.value === '' ? undefined : Math.min(Number(e.target.value), spec.max ?? Infinity))} data-field={id} />;
    case 'date':
      return <Input id={id} type="date" value={typeof value === 'string' ? value : ''} onChange={(e) => onChange(e.target.value || undefined)} data-field={id} />;
    case 'switch':
      return <Switch id={id} checked={value === true} onCheckedChange={(c) => onChange(c)} />;
    case 'select':
      return <EnumSelect id={id} schema={schema} value={value} onChange={onChange} testId={testId} />;
    case 'source':
      return <SourceSelect id={id} source={spec.source} stepType={spec.stepType} value={value} steps={steps} onChange={onChange} />;
    case 'mapping':
      return <MappingInput id={id} value={value} onChange={onChange} placeholder={spec.placeholder} {...spec.mapping} />;
    case 'mappings':
      return <MappingsInput id={id} value={asObject(value)} onChange={(v) => onChange(Object.keys(v).length ? v : undefined)} />;
    case 'list':
      return spec.item ? <ListInput id={id} item={spec.item} schema={schema.items ?? {}} value={asList(value)} steps={steps} onChange={(v) => onChange(v.length ? v : undefined)} /> : null;
    case 'options':
      return <OptionsInput id={id} value={asList(value)} steps={steps} onChange={(v) => onChange(v.length ? v : undefined)} />;
    case 'categories':
      return <CategoriesInput id={id} value={asList(value)} onChange={(v) => onChange(v.length ? v : undefined)} />;
    case 'json':
      return <JsonInput id={id} value={value} onChange={onChange} />;
    case 'account':
      return <AccountSelect id={id} value={asObject(value)} onChange={(v) => onChange(Object.keys(v).length ? v : undefined)} />;
  }
}

function EnumSelect({ id, schema, value, onChange, testId }: { id: string; schema: Schema; value: unknown; onChange: (v: unknown) => void; testId?: string }) {
  // A saved value the choices do not list (a path) stays shown as itself.
  const listed = schemaChoices(schema);
  const source = React.useContext(FieldSourceContext);
  // A saved value the choices do not list is a field an earlier step gives (shown as "Step → Field") or a name in words.
  const options = typeof value === 'string' && value && !listed.some((o) => o.value === value) ? [...listed, { value, label: value.startsWith('$.') ? chipFor(value, source).label : spoken(value) }] : listed;
  const fallback = schema.default !== undefined ? `Default (${settingDefaultLabel(schema.default, listed.map((o) => ({ value: o.value, title: o.label })))})` : 'Not set';
  return (
    <Select value={typeof value === 'string' ? value : NONE} onValueChange={(v) => onChange(v === NONE ? undefined : v)}>
      <SelectTrigger id={id} className="w-full" data-field={id} data-testid={testId}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE}>{fallback}</SelectItem>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** A choice from a platform list (agents, tools, workflows) or from this workflow's own steps. */
function SourceSelect({ id, source, stepType, value, steps, onChange }: { id: string; source?: OptionSource; stepType?: string; value: unknown; steps: StepRefs; onChange: (v: unknown) => void }) {
  const remote = useEngineOptions(source);
  // A step list offers the steps that fit the setting, each by its own name with its kind beside it.
  const fitting = steps.all.filter((s) => !stepType || s.type === stepType);
  const options: EngineOption[] = source === 'steps' ? fitting.map((s) => ({ value: s.id, label: s.label, description: s.typeLabel })) : (remote.data ?? []);
  const current = typeof value === 'string' ? value : '';
  // A saved value the list no longer offers stays visible, so opening the form never changes a setting.
  const shown = current && !options.some((o) => o.value === current) ? [...options, { value: current, label: spoken(current), description: 'Not offered here' }] : options;
  return (
    <Select value={current || NONE} onValueChange={(v) => onChange(v === NONE ? undefined : v)}>
      <SelectTrigger id={id} className="w-full" data-field={id} aria-busy={remote.isFetching || undefined}>
        <SelectValue placeholder={remote.isLoading ? 'Loading…' : 'Choose'} />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE}>Not set</SelectItem>
        {shown.map((o) => (
          <SelectItem key={o.value} value={o.value}>
            <span className="truncate">{o.label}</span>
            {o.description && <span className="ml-2 truncate text-xs text-muted-foreground">{o.description}</span>}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

type Kind = 'text' | 'number' | 'boolean';
const KIND_LABEL: Record<Kind, string> = { text: 'Text', number: 'Number', boolean: 'Yes or no' };
const isPath = (v: unknown): v is string => typeof v === 'string' && v.startsWith('$.');
const kindOf = (v: unknown): Kind => (typeof v === 'number' ? 'number' : typeof v === 'boolean' ? 'boolean' : 'text');

/** A saved list or object to read: `name: Harbor, tags: vip, new`. A field of an earlier step reads by its names. */
const inWords = (v: unknown, source: React.ContextType<typeof FieldSourceContext>): string => {
  const read = (x: unknown): string =>
    isPath(x) ? chipFor(x, source).label : Array.isArray(x) ? x.map(read).join(', ') : x && typeof x === 'object' ? Object.entries(x).map(([k, y]) => `${k}: ${read(y)}`).join(', ') : String(x);
  return read(v);
};

/**
 * One mapped value: a field of an earlier step, picked by name and stored as the path the runner resolves
 * (`$.input…` or `$.nodes.<step>.out…`), or a value typed here: text, a number or yes/no. The kind is stored in the
 * value's own type; no field evaluates code. A path typed under All settings shows as its chip.
 */
export function MappingInput({ id, value, onChange, kind: fixed, choices, structured, placeholder }: { id: string; value: unknown; onChange: (v: unknown) => void; placeholder?: string } & NonNullable<NodeFormField['mapping']>) {
  const source = React.useContext(FieldSourceContext);
  const [chosen, setKind] = React.useState<Kind>(() => kindOf(value));
  const kind = fixed ?? chosen;
  // A number is typed a character at a time: `1.` stays as typed while it still reads as the saved 1.
  const [draft, setDraft] = React.useState('');
  React.useEffect(() => {
    if (value !== undefined && value !== '' && !isPath(value)) setKind(kindOf(value));
  }, [value]);
  if (isPath(value)) return <div data-mapping={id}><FieldChip path={value} fieldId={id} readOnly={source.readOnly} onClear={() => onChange(undefined)} /></div>;
  const empty = value === undefined || value === null || value === '';
  const picker = !source.readOnly && (
    <div>
      <FieldPicker onPick={onChange} />
    </div>
  );
  // A list or an object has no box to type in: it comes from an earlier step, or is written under All settings.
  if (structured || (typeof value === 'object' && value !== null))
    return (
      <div className="flex min-w-0 flex-col gap-1.5" data-mapping={id}>
        {!empty && <p className="text-sm break-words">{inWords(value, source)}</p>}
        {(empty || !source.readOnly) && <p className="text-sm text-muted-foreground">{!empty ? 'A fixed value. Edit it under All settings.' : source.readOnly ? 'Not set' : 'Pick it from an earlier step. You can also write it under All settings.'}</p>}
        {picker}
      </div>
    );
  const text = empty ? '' : typeof value === 'number' && draft !== '' && Number(draft) === value ? draft : String(value);
  const switchKind = (k: Kind) => {
    setKind(k);
    if (k === 'boolean') onChange(true);
    else if (k === 'number') onChange(Number.isFinite(Number(text)) && text.trim() !== '' ? Number(text) : undefined);
    else onChange(text || undefined);
  };
  return (
    <div className="flex min-w-0 flex-col gap-1.5" data-mapping={id}>
      <div className="flex min-w-0 gap-1.5">
        {!fixed && !choices && (
          <Select value={kind} onValueChange={(k) => switchKind(k as Kind)}>
            <SelectTrigger className="w-32 shrink-0" aria-label="Value kind">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {(Object.keys(KIND_LABEL) as Kind[]).map((k) => (
                <SelectItem key={k} value={k}>
                  {KIND_LABEL[k]}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        )}
        {choices ? (
          <ChoiceSelect id={id} choices={choices} value={value} onChange={onChange} />
        ) : kind === 'boolean' ? (
          <div className="flex items-center gap-2 px-1">
            <Switch id={id} checked={value === true} onCheckedChange={(c) => onChange(c)} />
            <span className="text-sm text-muted-foreground">{value === true ? 'Yes' : 'No'}</span>
          </div>
        ) : (
          <Input
            id={id}
            className="min-w-0 flex-1"
            inputMode={kind === 'number' ? 'decimal' : undefined}
            value={text}
            placeholder={fixed ? placeholder : kind === 'number' ? 'e.g. 100' : 'e.g. Refund over limit'}
            onChange={(e) => {
              const v = e.target.value;
              setDraft(v);
              // `Number` reads a space as 0.
              if (kind === 'number') onChange(v.trim() === '' ? undefined : Number.isFinite(Number(v)) ? Number(v) : v);
              else onChange(v === '' ? undefined : v);
            }}
            data-field={id}
          />
        )}
      </div>
      {picker}
    </div>
  );
}

/** One of the values an input takes, kept in its own type; a saved value outside them stays listed as itself. */
function ChoiceSelect({ id, choices, value, onChange }: { id: string; choices: { value: unknown; label: string }[]; value: unknown; onChange: (v: unknown) => void }) {
  const at = choices.findIndex((c) => c.value === value);
  const other = at < 0 && value !== undefined && value !== '';
  return (
    <Select value={other ? 'saved' : at < 0 ? NONE : String(at)} onValueChange={(v) => v !== 'saved' && onChange(v === NONE ? undefined : choices[Number(v)].value)}>
      <SelectTrigger id={id} className="min-w-0 flex-1" data-field={id}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={NONE}>Not set</SelectItem>
        {choices.map((c, i) => (
          <SelectItem key={i} value={String(i)}>
            {c.label}
          </SelectItem>
        ))}
        {other && <SelectItem value="saved">{String(value)}</SelectItem>}
      </SelectContent>
    </Select>
  );
}

/** Named values, each a mapping; the names keep the order they were added in. */
export function MappingsInput({ id, value, onChange, canAdd = true }: { id: string; value: Params; onChange: (v: Params) => void; canAdd?: boolean }) {
  const entries = Object.entries(value);
  const rename = (from: string, to: string) => onChange(Object.fromEntries(entries.map(([k, v]) => [k === from ? to : k, v])));
  const add = () => {
    let n = entries.length + 1;
    while (`field${n}` in value) n += 1;
    onChange({ ...value, [`field${n}`]: '' });
  };
  return (
    <div className="flex flex-col gap-2" data-testid={`${id}-rows`}>
      {entries.map(([key, v], i) => (
        <div key={i} className="flex min-w-0 flex-col gap-1.5 rounded-md border p-2">
          <div className="flex items-center gap-1.5">
            <Input aria-label="Name" className="min-w-0 flex-1 font-mono" value={key} onChange={(e) => e.target.value && !(e.target.value in value) && rename(key, e.target.value)} />
            <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${key}`} onClick={() => onChange(Object.fromEntries(entries.filter(([k]) => k !== key)))}>
              <X />
            </Button>
          </div>
          <MappingInput id={`${id}-${i}`} value={v} onChange={(nv) => onChange({ ...value, [key]: nv ?? '' })} />
        </div>
      ))}
      {canAdd && (
        <Button type="button" variant="outline" size="sm" className="self-start" onClick={add}>
          <Plus /> Add field
        </Button>
      )}
    </div>
  );
}

/** A list of objects, each edited with the item form its type declares. */
function ListInput({ id, item, schema, value, steps, onChange }: { id: string; item: NodeForm; schema: Schema; value: unknown[]; steps: StepRefs; onChange: (v: unknown[]) => void }) {
  return (
    <div className="flex flex-col gap-2" data-testid={`${id}-rows`}>
      {value.map((entry, i) => (
        <div key={i} className="flex flex-col gap-2 rounded-md border p-2">
          <div className="flex items-center justify-between">
            <span className="text-xs font-medium text-muted-foreground">{i + 1}</span>
            <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${i + 1}`} onClick={() => onChange(value.filter((_, j) => j !== i))}>
              <X />
            </Button>
          </div>
          <NodeSettingsForm form={item} schema={schema as Record<string, unknown>} value={asObject(entry)} steps={steps} idPrefix={`${id}-${i}`} onChange={(next) => onChange(value.map((e, j) => (j === i ? next : e)))} />
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => onChange([...value, {}])}>
        <Plus /> Add
      </Button>
    </div>
  );
}

type ReviewOption = { name: string; label?: string; call?: { node: string }; inputs?: unknown[] };
const toOption = (o: unknown): ReviewOption => (typeof o === 'string' ? { name: o } : { ...(asObject(o) as ReviewOption) });
/** An option with nothing but a name is stored as the name, as the type's schema allows. */
const fromOption = (o: ReviewOption): unknown => (o.label || o.call || o.inputs ? Object.fromEntries(Object.entries(o).filter(([, v]) => v !== undefined && v !== '')) : o.name);

/** A review's options: each is an out port, may carry a label, and may authorise one tool step's write. */
function OptionsInput({ id, value, steps, onChange }: { id: string; value: unknown[]; steps: StepRefs; onChange: (v: unknown[]) => void }) {
  const options = value.map(toOption);
  const tools = steps.all.filter((s) => s.type === 'ops.action.tool');
  const set = (i: number, patch: Partial<ReviewOption>) => onChange(options.map((o, j) => fromOption(j === i ? { ...o, ...patch } : o)));
  return (
    <div className="flex flex-col gap-2" data-testid={`${id}-rows`}>
      {options.map((o, i) => (
        <div key={i} className="grid min-w-0 grid-cols-[minmax(0,1fr)_minmax(0,1fr)_auto] gap-1.5 rounded-md border p-2">
          <Input aria-label="Name" className="font-mono" value={o.name} placeholder="e.g. approve" onChange={(e) => set(i, { name: e.target.value })} />
          <Input aria-label="Label" value={o.label ?? ''} placeholder="e.g. Approve" onChange={(e) => set(i, { label: e.target.value || undefined })} />
          <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${o.name || i + 1}`} onClick={() => onChange(options.filter((_, j) => j !== i).map(fromOption))}>
            <X />
          </Button>
          <div className="col-span-3">
            <Select value={o.call?.node ?? NONE} onValueChange={(v) => set(i, { call: v === NONE ? undefined : { node: v } })}>
              <SelectTrigger className="w-full" aria-label="Authorises the write of">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                <SelectItem value={NONE}>Authorises no write</SelectItem>
                {tools.map((t) => (
                  <SelectItem key={t.id} value={t.id}>
                    Authorises {t.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            {!!o.inputs?.length && <p className="mt-1 text-xs text-muted-foreground">{o.inputs.length} reviewer inputs, edited in All settings</p>}
          </div>
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => onChange([...options.map(fromOption), `option${options.length + 1}`])}>
        <Plus /> Add option
      </Button>
    </div>
  );
}

type Category = { name: string; description?: string };
const toCategory = (o: unknown): Category => (typeof o === 'string' ? { name: o } : { ...(asObject(o) as Category) });

/** A classifier's categories: each is a way out with a name and a line saying what belongs in it. */
function CategoriesInput({ id, value, onChange }: { id: string; value: unknown[]; onChange: (v: unknown[]) => void }) {
  const rows = value.map(toCategory);
  const set = (i: number, patch: Partial<Category>) => onChange(rows.map((c, j) => (j === i ? Object.fromEntries(Object.entries({ ...c, ...patch }).filter(([, v]) => v !== undefined && v !== '')) : c)));
  return (
    <div className="flex flex-col gap-2" data-testid={`${id}-rows`}>
      {rows.map((c, i) => (
        <div key={i} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] gap-1.5 rounded-md border p-2">
          <Input aria-label="Category name" value={c.name ?? ''} placeholder="e.g. Billing" onChange={(e) => set(i, { name: e.target.value })} />
          <Button type="button" variant="ghost" size="icon" aria-label={`Remove ${c.name || i + 1}`} onClick={() => onChange(rows.filter((_, j) => j !== i))}>
            <X />
          </Button>
          <Input aria-label="What belongs in it" className="col-span-2" value={c.description ?? ''} placeholder="e.g. Invoices, charges and refunds" onChange={(e) => set(i, { description: e.target.value || undefined })} />
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" className="self-start" onClick={() => onChange([...rows, { name: `category${rows.length + 1}` }])}>
        <Plus /> Add category
      </Button>
    </div>
  );
}

/** A JSON value the type keeps as a schema of its own (an input or answer schema); a parse error stays in the field. */
