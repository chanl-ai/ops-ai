'use client';

import { Plus, Trash2 } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { FilterCondition, FilterGroup, FilterOp } from '@/lib/types/knowledge-retrieval';

import { FILTER_OPS } from './retrieval-meta';

/** kb-service keeps at most this many (schemas.py `FilterGroup`). */
const MAX_CONDITIONS = 20;
const PLACEHOLDER: Record<FilterOp, string> = { is: 'e.g. credit_card', is_not: 'e.g. draft', one_of: 'e.g. ON, QC', before: 'e.g. 2026-01-01', after: 'e.g. 2026-01-01', exists: '' };

/** Every condition needs a value except "is set", which only asks that the document has the field. */
export const conditionsComplete = (conditions: { op: string; value: string }[]) => conditions.every((c) => c.op === 'exists' || c.value.trim().length > 0);

/** The metadata conditions a search applies, one row each: the field, how it compares and the value, with how the rows combine. */
export function ConditionEditor({ value, onChange, keys, error }: { value: FilterGroup; onChange: (v: FilterGroup) => void; keys: string[]; error?: string }) {
  const { conditions } = value;
  const set = (next: FilterCondition[]) => onChange({ ...value, conditions: next });
  const patch = (i: number, p: Partial<FilterCondition>) => set(conditions.map((c, j) => (j === i ? { ...c, ...p } : c)));
  return (
    <div className="flex flex-col gap-2" data-testid="kb-settings-conditions">
      {conditions.length > 1 && (
        <Select value={value.match} onValueChange={(m) => onChange({ ...value, match: m as FilterGroup['match'] })}>
          <SelectTrigger className="w-60 bg-background" aria-label="How the conditions combine" data-testid="kb-conditions-match"><SelectValue /></SelectTrigger>
          <SelectContent>
            <SelectItem value="all">All conditions must hold</SelectItem>
            <SelectItem value="any">Any condition may hold</SelectItem>
          </SelectContent>
        </Select>
      )}
      {conditions.map((c, i) => (
        <div key={i} className="flex flex-wrap items-center gap-2">
          <Select value={c.key} onValueChange={(key) => patch(i, { key })}>
            <SelectTrigger className="w-40 bg-background" aria-label="Metadata field" data-testid={`kb-condition-${i}-key`}><SelectValue /></SelectTrigger>
            <SelectContent>{Array.from(new Set([...keys, c.key])).map((k) => <SelectItem key={k} value={k}>{k}</SelectItem>)}</SelectContent>
          </Select>
          <Select value={c.op} onValueChange={(op) => patch(i, { op: op as FilterOp })}>
            <SelectTrigger className="w-32 bg-background" aria-label={`How ${c.key} compares`} data-testid={`kb-condition-${i}-op`}><SelectValue /></SelectTrigger>
            <SelectContent>{FILTER_OPS.map((o) => <SelectItem key={o.value} value={o.value}>{o.label}</SelectItem>)}</SelectContent>
          </Select>
          {c.op !== 'exists' && (
            <Input className="min-w-32 flex-1 bg-background" value={c.value} maxLength={500} placeholder={PLACEHOLDER[c.op]} aria-label={`Value for ${c.key}`} data-testid={`kb-condition-${i}-value`} aria-invalid={!!error && !c.value.trim()} onChange={(e) => patch(i, { value: e.target.value })} />
          )}
          <Button type="button" variant="ghost" size="icon" onClick={() => set(conditions.filter((_, j) => j !== i))} aria-label={`Remove the condition on ${c.key}`}>
            <Trash2 className="size-3.5" />
          </Button>
        </div>
      ))}
      <Button type="button" variant="outline" size="sm" className="w-fit" disabled={!keys.length || conditions.length >= MAX_CONDITIONS} onClick={() => set([...conditions, { id: '', key: keys[0], op: 'is', value: '' }])}>
        <Plus className="size-3.5" /> Add condition
      </Button>
    </div>
  );
}
