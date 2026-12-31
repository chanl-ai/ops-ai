'use client';

import { Plus, Trash2 } from 'lucide-react';

import { RULE_PLACEHOLDER } from '@/components/knowledge/knowledge-meta';
import { FormField } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { SourceTrust, TrustLevel, TrustRule } from '@/lib/types/knowledge';

const LEVELS: { value: TrustLevel; label: string }[] = [
  { value: 'high', label: 'High' },
  { value: 'normal', label: 'Normal' },
  { value: 'low', label: 'Low' },
];
const FIELDS: { value: TrustRule['field']; label: string }[] = [
  { value: 'path', label: 'Path or address' },
  { value: 'title', label: 'Title contains' },
];

function LevelSelect({ id, value, onChange, label, testId, className }: { id?: string; value: TrustLevel; onChange: (v: TrustLevel) => void; label?: string; testId: string; className: string }) {
  return (
    <Select value={value} onValueChange={(v) => onChange(v as TrustLevel)}>
      <SelectTrigger id={id} className={className} aria-label={label} data-testid={testId}>
        <SelectValue />
      </SelectTrigger>
      <SelectContent>
        {LEVELS.map((l) => (
          <SelectItem key={l.value} value={l.value}>
            {l.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  );
}

/** How far a source's documents are trusted, and the ones trusted more or less than the rest. The first matching row decides. */
export function TrustSettings({ value, error, onChange }: { value: SourceTrust; error?: string; onChange: (v: SourceTrust) => void }) {
  const { level, rules } = value;
  const setRule = (i: number, p: Partial<TrustRule>) => onChange({ level, rules: rules.map((r, j) => (j === i ? { ...r, ...p } : r)) });
  return (
    <div className="flex flex-col gap-4">
      <FormField id="set-trust" label="This source" hint="When documents disagree, the answer follows the most trusted.">
        <LevelSelect id="set-trust" value={level} onChange={(v) => onChange({ level: v, rules })} testId="trust-level" className="w-40 bg-background" />
      </FormField>
      <div className="flex flex-col gap-2">
        <span className="text-sm font-medium">Exceptions</span>
        <p className="text-xs text-muted-foreground">The first row that matches a document decides.</p>
        {rules.map((r, i) => (
          <div key={i} className="flex flex-wrap items-center gap-2" data-testid="trust-rule">
            <Select value={r.field} onValueChange={(v) => setRule(i, { field: v as TrustRule['field'] })}>
              <SelectTrigger className="w-40 bg-background" aria-label="Match by" data-testid="trust-rule-field">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {FIELDS.map((f) => (
                  <SelectItem key={f.value} value={f.value}>
                    {f.label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
            <Input className="min-w-36 flex-1 bg-background font-mono" value={r.value} aria-label="Value" aria-invalid={!r.value.trim()} placeholder={r.field === 'path' ? 'e.g. /blog/**' : RULE_PLACEHOLDER.title} onChange={(e) => setRule(i, { value: e.target.value })} data-testid="trust-rule-value" />
            <LevelSelect value={r.level} onChange={(v) => setRule(i, { level: v })} label="Trust" testId="trust-rule-level" className="w-28 bg-background" />
            <Button type="button" variant="ghost" size="icon" onClick={() => onChange({ level, rules: rules.filter((_, j) => j !== i) })} aria-label="Remove exception" data-testid="trust-rule-remove">
              <Trash2 className="size-3.5" />
            </Button>
          </div>
        ))}
        {error && <p className="text-xs text-destructive-text">{error}</p>}
        <Button type="button" variant="outline" size="sm" className="w-fit" onClick={() => onChange({ level, rules: [...rules, { field: 'path', value: '', level: 'low' }] })} data-testid="trust-rule-add">
          <Plus className="size-3.5" /> Add exception
        </Button>
      </div>
    </div>
  );
}
