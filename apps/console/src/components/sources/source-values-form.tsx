'use client';

import { Plus, Trash2 } from 'lucide-react';

import { FormField } from '@/components/shared/form-field';
import { ScopePicker } from '@/components/sources/scope-picker';
import { KNOWN, label, NOT_OFFERED, PATTERNS, unused } from '@/components/sources/source-values';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import type { SourceInputField } from '@/lib/types/knowledge';

/**
 * A website's or an app source's own settings, drawn from the inputs its plugin declares: text, numbers, switches,
 * choices and lists of patterns. `only` limits it to some inputs (a source's Settings shows its rules and pace).
 */
export function SourceValuesForm({
  idPrefix,
  inputs,
  values,
  onChange,
  errors = {},
  only,
  disabled,
  scopeSource,
  onNames,
}: {
  idPrefix: string;
  inputs: Record<string, SourceInputField>;
  values: Record<string, unknown>;
  onChange: (v: Record<string, unknown>) => void;
  errors?: Record<string, string>;
  only?: string[];
  disabled?: boolean;
  /** The plugin source whose scopes tool fills inputs that declare a `picker`; without it they are typed. */
  scopeSource?: { plugin: string; source: string };
  /** Told, per picker input, the name shown for each picked id (Files keeps them to list a watch's folders). */
  onNames?: (input: string, names: Record<string, string>) => void;
}) {
  const set = (name: string, v: unknown) => onChange({ ...values, [name]: v });
  const names = Object.keys(inputs).filter((n) => !NOT_OFFERED.has(n) && (!only || only.includes(n)) && !unused(n, inputs, values));
  return (
    <div className="flex flex-col gap-4">
      {names.map((name) => {
        const f = inputs[name];
        const id = `${idPrefix}-${name}`;
        const v = values[name];
        const meta = KNOWN[name];
        const hint = meta?.hint ?? f.description;
        const error = errors[name];
        if (f.type === 'boolean')
          return (
            <div key={name} className="flex items-start justify-between gap-4">
              <div className="min-w-0">
                <label htmlFor={id} className="text-sm font-medium">
                  {label(name)}
                </label>
                {hint && <p className="text-xs text-muted-foreground">{hint}</p>}
              </div>
              <Switch id={id} checked={!!v} disabled={disabled} onCheckedChange={(x) => set(name, x)} />
            </div>
          );
        if (f.type === 'array' && f.picker && scopeSource) {
          // What the other pickers hold so far are the parents this one lists the contents of (a site's libraries).
          const parents = names.filter((n) => n !== name && inputs[n].picker).flatMap((n) => (Array.isArray(values[n]) ? (values[n] as unknown[]).map(String) : []));
          return (
            <FormField key={name} id={id} label={label(name)} hint={hint} error={error} optional={f.required === false}>
              <ScopePicker id={id} plugin={scopeSource.plugin} source={scopeSource.source} kind={f.picker} parents={parents} value={Array.isArray(v) ? v.map(String) : []} onChange={(x) => set(name, x)} onNames={onNames && ((n) => onNames(name, n))} disabled={disabled} />
            </FormField>
          );
        }
        if (f.type === 'array') {
          const list = Array.isArray(v) ? v.map(String) : [];
          return (
            <FormField key={name} id={id} label={label(name)} hint={hint} error={error} optional={f.required === false}>
              <div className="flex flex-col gap-2">
                {list.map((x, i) => (
                  <div key={i} className="flex items-center gap-2">
                    <Input
                      id={i === 0 ? id : undefined}
                      className="bg-background font-mono text-xs"
                      value={x}
                      placeholder={meta?.placeholder ?? 'e.g. /help/**'}
                      aria-label={`${label(name)} ${i + 1}`}
                      aria-invalid={!!error}
                      disabled={disabled}
                      onChange={(e) => set(name, list.map((y, j) => (j === i ? e.target.value : y)))}
                    />
                    <Button type="button" variant="ghost" size="icon" className="size-8 shrink-0" aria-label={`Remove ${label(name).toLowerCase()} ${i + 1}`} disabled={disabled} onClick={() => set(name, list.filter((_, j) => j !== i))}>
                      <Trash2 className="size-3.5" />
                    </Button>
                  </div>
                ))}
                <Button type="button" variant="outline" size="sm" className="w-fit" disabled={disabled} onClick={() => set(name, [...list, PATTERNS.has(name) ? '/' : ''])}>
                  <Plus className="size-3.5" /> {PATTERNS.has(name) ? 'Add rule' : `Add ${label(name).toLowerCase()}`}
                </Button>
              </div>
            </FormField>
          );
        }
        if (f.enum?.length)
          return (
            <FormField key={name} id={id} label={label(name)} hint={hint} error={error} optional={f.required === false}>
              <Select value={v === undefined ? undefined : String(v)} onValueChange={(x) => set(name, f.type === 'integer' || f.type === 'number' ? Number(x) : x)} disabled={disabled}>
                <SelectTrigger id={id} className="w-full bg-background" aria-invalid={!!error}>
                  <SelectValue placeholder="Choose" />
                </SelectTrigger>
                <SelectContent>
                  {f.enum.map((o) => (
                    <SelectItem key={String(o)} value={String(o)}>
                      {String(o)}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </FormField>
          );
        const numeric = f.type === 'integer' || f.type === 'number';
        return (
          <FormField key={name} id={id} label={label(name)} hint={hint} error={error} optional={f.required === false}>
            <Input
              id={id}
              type={numeric ? 'number' : 'text'}
              step={f.type === 'number' ? 'any' : undefined}
              className={numeric ? 'w-32 bg-background tabular-nums' : 'bg-background'}
              value={v === undefined || v === null ? '' : String(v)}
              placeholder={meta?.placeholder}
              aria-invalid={!!error}
              disabled={disabled}
              onChange={(e) => set(name, numeric ? (e.target.value === '' ? undefined : Number(e.target.value)) : e.target.value)}
            />
          </FormField>
        );
      })}
    </div>
  );
}
