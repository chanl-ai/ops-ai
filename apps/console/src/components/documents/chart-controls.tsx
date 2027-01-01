'use client';

/** What is changed on a chart where it stands: its value labels and height in a menu, and its target line. */
import * as React from 'react';
import { SlidersHorizontal } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuLabel, DropdownMenuRadioGroup, DropdownMenuRadioItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import type { ChartPiece } from '@/lib/types/written';
import { TARGET_LABEL_LIMIT, type ChartData } from '@/lib/written/chart-data';

const LABELS = [
  { value: 'none', label: 'None' },
  { value: 'all', label: 'All' },
  { value: 'ends', label: 'First and last' },
];
/** Percent of the chart's width. */
const HEIGHTS = [30, 45, 60, 80, 100];

export function ChartMenu({ attrs, onChange }: { attrs: ChartData['attrs']; onChange: (attrs: NonNullable<ChartPiece['attrs']>) => void }) {
  const labels = attrs?.labels ?? null;
  const height = attrs?.height ?? null;
  // A height set elsewhere, by a chat, is listed too, so the menu shows what the chart has.
  const heights = height && !HEIGHTS.includes(height) ? [...HEIGHTS, height].sort((a, b) => a - b) : HEIGHTS;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button type="button" variant="outline" size="sm" aria-label="Chart options" data-testid="chart-options">
          <SlidersHorizontal aria-hidden /> Options
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel>Values on the chart</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={labels === true ? 'all' : labels === 'ends' ? 'ends' : 'none'} onValueChange={(v) => onChange({ height, labels: v === 'all' ? true : v === 'ends' ? 'ends' : null })}>
          {LABELS.map((l) => (
            <DropdownMenuRadioItem key={l.value} value={l.value} data-testid={`chart-labels-${l.value}`}>
              {l.label}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
        <DropdownMenuSeparator />
        <DropdownMenuLabel>Height</DropdownMenuLabel>
        <DropdownMenuRadioGroup value={String(height ?? 'standard')} onValueChange={(v) => onChange({ labels, height: v === 'standard' ? null : Number(v) })}>
          <DropdownMenuRadioItem value="standard" data-testid="chart-height-standard">
            Standard
          </DropdownMenuRadioItem>
          {heights.map((h) => (
            <DropdownMenuRadioItem key={h} value={String(h)} data-testid={`chart-height-${h}`}>
              {h}% of width
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}

/** The target's value and name, shown in the chosen chart. The line goes when the value is cleared. */
export function TargetFields({ target, onChange }: { target: ChartData['target']; onChange: (target: ChartData['target']) => void }) {
  const [value, setValue] = React.useState(target ? String(target.value) : '');
  const [name, setName] = React.useState(target?.label ?? '');
  // An undo or another person's change replaces what is typed; "1." stays while it still means the stored number.
  React.useEffect(() => {
    setValue((typed) => (target && typed.trim() !== '' && Number(typed) === target.value ? typed : target ? String(target.value) : ''));
    if (target) setName(target.label);
  }, [target?.value, target?.label]); // eslint-disable-line react-hooks/exhaustive-deps

  const store = (nextValue: string, nextName: string) => {
    if (nextValue.trim() === '') return onChange(null);
    const n = Number(nextValue);
    if (Number.isFinite(n)) onChange({ value: n, label: nextName });
  };

  return (
    <div className="mt-2 hidden flex-wrap gap-2 focus-within:flex [[data-chosen]_&]:flex" data-chart-target="" data-testid="chart-target">
      <Input
        value={value}
        inputMode="decimal"
        className="w-32"
        placeholder="Target"
        aria-label="Target value"
        onChange={(e) => {
          setValue(e.target.value);
          store(e.target.value, name);
        }}
        onBlur={() => setValue(target ? String(target.value) : '')}
        data-testid="chart-target-value"
      />
      <Input
        value={name}
        maxLength={TARGET_LABEL_LIMIT}
        className="w-48"
        placeholder="Target name"
        aria-label="Target name"
        onChange={(e) => {
          setName(e.target.value);
          store(value, e.target.value);
        }}
        data-testid="chart-target-name"
      />
    </div>
  );
}
