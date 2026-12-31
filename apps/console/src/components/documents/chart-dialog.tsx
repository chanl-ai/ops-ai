'use client';

import * as React from 'react';
import { Plus, X } from 'lucide-react';

import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField, FormFieldGroup } from '@/components/shared/form-field';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import type { ChartPiece, ChartType } from '@/lib/types/written';
import { readPaste } from '@/lib/written/chart-paste';
import { CHANGED_ELSEWHERE, onApply } from '@/lib/written/filled-box';

/** What the dialog sets: the numbers. The words and settings of a chart are changed on the chart itself. */
export type ChartNumbers = Pick<ChartPiece, 'type' | 'categories' | 'series'>;

/** The form's own copy: numbers stay as typed until they are saved. */
interface Draft {
  type: ChartType;
  names: string[];
  rows: { label: string; values: string[] }[];
}
const TYPES: { value: ChartType; label: string }[] = [
  { value: 'bar', label: 'Bar' },
  { value: 'line', label: 'Line' },
  { value: 'pie', label: 'Pie' },
];
/** As many as there are chart colours. */
const MOST_SERIES = 5;
const MOST_ROWS = 50;

/** A chart with no figures yet opens with rows to type in, as a new one does. */
function draftOf(c: ChartNumbers | null): Draft {
  const names = c?.series.length ? c.series.map((s) => s.name) : [''];
  const rows = c?.categories.length
    ? c.categories.map((label, i) => ({ label, values: c.series.map((s) => String(s.values[i])) }))
    : Array.from({ length: 3 }, () => ({ label: '', values: names.map(() => '') }));
  return { type: c?.type ?? 'bar', names, rows };
}

/** A row nobody typed in, which is left out of the chart. */
const isBlank = (row: Draft['rows'][number]) => !row.label.trim() && row.values.every((v) => !v.trim());

/** The numbers a filled box stands for; a pie keeps its first series. */
const numbersOf = ({ type, names, rows }: Draft): ChartNumbers => {
  const typed = rows.filter((r) => !isBlank(r));
  return {
    type,
    categories: typed.map((r) => r.label.trim()),
    series: (type === 'pie' ? names.slice(0, 1) : names).map((name, i) => ({ name: name.trim(), values: typed.map((r) => Number(r.values[i])) })),
  };
};

const isNumber = (text: string) => text.trim() !== '' && Number.isFinite(Number(text));

/** The first thing to put right, or null. A pie uses the first series only, and only its numbers are asked for. */
function problem({ type, names, rows: all }: Draft): string | null {
  const rows = all.filter((r) => !isBlank(r));
  if (!rows.length) return all.length ? 'Fill in a row.' : 'Add a row.';
  const used = type === 'pie' ? 1 : names.length;
  if (names.slice(0, used).some((n) => !n.trim())) return 'Name every column of numbers.';
  if (rows.some((r) => !r.label.trim())) return 'Give every row a label.';
  if (rows.some((r) => r.values.slice(0, used).some((v) => !isNumber(v)))) return 'Every value is a number, such as 12 or 3.5.';
  if (type === 'pie' && rows.some((r) => Number(r.values[0]) < 0)) return 'A pie has no values below zero.';
  return null;
}

/** The numbers of a chart, as labelled rows with a column for each series. */
export function ChartDialog({ open, onOpenChange, onCloseAutoFocus, chart, onSave }: { open: boolean; onOpenChange: (open: boolean) => void; onCloseAutoFocus?: (event: Event) => void;/** Null to add one. */ chart: ChartNumbers | null; onSave: (chart: ChartNumbers) => void }) {
  const [draft, setDraft] = React.useState<Draft>(() => draftOf(chart));
  const [error, setError] = React.useState<string | null>(null);
  const start = React.useRef(chart);
  start.current = chart;
  // What the box showed, which the chart itself may have left since.
  const shown = React.useRef(chart);
  React.useEffect(() => {
    if (!open) return;
    shown.current = start.current;
    setDraft(draftOf(start.current));
    setError(null);
  }, [open]);

  const change = (next: Partial<Draft>) => {
    setDraft((d) => ({ ...d, ...next }));
    setError(null);
  };
  const setRow = (at: number, row: Partial<Draft['rows'][number]>) => change({ rows: draft.rows.map((r, i) => (i === at ? { ...r, ...row } : r)) });
  const pie = draft.type === 'pie';
  const names = pie ? draft.names.slice(0, 1) : draft.names;

  /** Cells pasted into row `at` fill the rows from there down. */
  const paste = (at: number, e: React.ClipboardEvent) => {
    const read = readPaste(e.clipboardData.getData('text/plain'));
    if (!read) return;
    e.preventDefault();
    const columns = Math.min(MOST_SERIES, Math.max(draft.names.length, ...read.rows.map((r) => r.values.length)));
    const rows = [...draft.rows];
    read.rows.forEach((row, i) => {
      rows[at + i] = { label: row.label, values: Array.from({ length: columns }, (_, c) => row.values[c] ?? rows[at + i]?.values[c] ?? '') };
    });
    change({
      names: Array.from({ length: columns }, (_, c) => read.names?.[c] || draft.names[c] || ''),
      rows: rows.slice(0, MOST_ROWS).map((r) => ({ ...r, values: Array.from({ length: columns }, (_, c) => r.values[c] ?? '') })),
    });
    // What has no room is said, never dropped in silence.
    if (rows.length > MOST_ROWS || read.rows.some((r) => r.values.length > MOST_SERIES)) setError(`A chart holds ${MOST_ROWS} rows and ${MOST_SERIES} columns. The rest was not pasted.`);
  };

  const submit = () => {
    const wrong = problem(draft);
    setError(wrong);
    if (wrong) return;
    const does = chart ? onApply(numbersOf(draftOf(shown.current)), numbersOf(draft), numbersOf(draftOf(chart))) : 'write';
    if (does === 'changedElsewhere') {
      shown.current = chart;
      return setError(CHANGED_ELSEWHERE);
    }
    if (does === 'write') onSave(numbersOf(draft));
    onOpenChange(false);
  };

  return (
    <DialogShell
      open={open}
      onOpenChange={onOpenChange}
      onCloseAutoFocus={onCloseAutoFocus}
      size="lg"
      title={chart ? 'Edit chart' : 'Add chart'}
      description="Each row is a label with its numbers. Cells copied from a spreadsheet can be pasted in."
      onSubmit={submit}
      footer={
        <div className="flex w-full flex-wrap items-center justify-between gap-2">
          <p className="text-xs text-destructive-text" role="alert" data-testid="chart-error">
            {error}
          </p>
          <div className="flex gap-2">
            <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
              Cancel
            </Button>
            <Button type="submit" data-testid="chart-save">
              {chart ? 'Apply' : 'Add chart'}
            </Button>
          </div>
        </div>
      }
    >
      <div className="flex flex-col gap-4" data-testid="chart-form">
        <FormField id="chart-type" label="Type" hint={pie && draft.names.length > 1 ? 'A pie shows the first column only. The others are dropped when you apply.' : undefined}>
          <Select value={draft.type} onValueChange={(v) => change({ type: v as ChartType })}>
            <SelectTrigger id="chart-type" data-testid="chart-type" className="w-full sm:w-48">
              <SelectValue />
            </SelectTrigger>
            <SelectContent>
              {TYPES.map((t) => (
                <SelectItem key={t.value} value={t.value}>
                  {t.label}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
        </FormField>
        <FormFieldGroup label="Data">
          {/* Many columns scroll inside the form, so the dialog keeps its width on a phone. */}
          <div className="overflow-x-auto p-1">
            <div className="flex w-max min-w-full flex-col gap-2">
              <div className="flex items-center gap-2">
                <span className="w-32 shrink-0 text-xs text-muted-foreground">Label</span>
                {names.map((name, i) => (
                  <div key={i} className="flex w-36 shrink-0 items-center gap-1">
                    <Input value={name} aria-label={`Name of column ${i + 1}`} placeholder="e.g. Units" onChange={(e) => change({ names: draft.names.map((n, j) => (j === i ? e.target.value : n)) })} data-testid={`chart-series-${i}`} />
                    {names.length > 1 && (
                      <Button type="button" variant="ghost" size="icon" aria-label={`Remove column ${i + 1}`} onClick={() => change({ names: draft.names.filter((_, j) => j !== i), rows: draft.rows.map((r) => ({ ...r, values: r.values.filter((_, j) => j !== i) })) })}>
                        <X aria-hidden />
                      </Button>
                    )}
                  </div>
                ))}
              </div>
              {draft.rows.map((row, r) => (
                <div key={r} className="flex items-center gap-2" onPaste={(e) => paste(r, e)}>
                  <div className="w-32 shrink-0">
                    <Input value={row.label} aria-label={`Label of row ${r + 1}`} placeholder="e.g. March" onChange={(e) => setRow(r, { label: e.target.value })} data-testid={`chart-label-${r}`} />
                  </div>
                  {names.map((name, i) => (
                    <div key={i} className="w-36 shrink-0">
                      <Input
                        value={row.values[i]}
                        inputMode="decimal"
                        placeholder="e.g. 1,200"
                        aria-label={`${name.trim() || `Column ${i + 1}`}, row ${r + 1}`}
                        aria-invalid={!!error && !isBlank(row) && !isNumber(row.values[i])}
                        onChange={(e) => setRow(r, { values: row.values.map((v, j) => (j === i ? e.target.value : v)) })}
                        data-testid={`chart-value-${r}-${i}`}
                      />
                    </div>
                  ))}
                  {draft.rows.length > 1 && (
                    <Button type="button" variant="ghost" size="icon" aria-label={`Remove row ${r + 1}`} onClick={() => change({ rows: draft.rows.filter((_, j) => j !== r) })}>
                      <X aria-hidden />
                    </Button>
                  )}
                </div>
              ))}
            </div>
          </div>
          <div className="flex flex-wrap gap-2">
            <Button type="button" variant="outline" size="sm" disabled={draft.rows.length >= MOST_ROWS} onClick={() => change({ rows: [...draft.rows, { label: '', values: draft.names.map(() => '') }] })} data-testid="chart-add-row">
              <Plus aria-hidden /> Add row
            </Button>
            {!pie && (
              <Button type="button" variant="outline" size="sm" disabled={draft.names.length >= MOST_SERIES} onClick={() => change({ names: [...draft.names, ''], rows: draft.rows.map((r) => ({ ...r, values: [...r.values, ''] })) })} data-testid="chart-add-column">
                <Plus aria-hidden /> Add column
              </Button>
            )}
          </div>
        </FormFieldGroup>
      </div>
    </DialogShell>
  );
}
