'use client';

import { Combobox } from '@/components/shared/setting/pickers';
import type { ModelAlias } from '@/lib/types/domain';

/**
 * models-service charges by its price table and logs an alias priced at zero as costing nothing, so an agent on one
 * shows no spend however much it runs. Prices absent (no models-service behind the agents service) are unknown, not zero.
 */
export const isUnpriced = (a: ModelAlias | undefined) => !!a && a.inputPerMillion !== undefined && a.outputPerMillion !== undefined && Number(a.inputPerMillion) === 0 && Number(a.outputPerMillion) === 0;

/** The FormField hint for the chosen alias: the no-price warning when it applies, else `fallback`. */
export function modelHint(aliases: ModelAlias[], value: string, fallback?: React.ReactNode): React.ReactNode {
  return isUnpriced(aliases.find((a) => a.name === value)) ? (
    <span className="text-warning-text" data-testid="model-no-price">
      No price is set for {value}, so its spend reports as zero. An admin can price it in Models.
    </span>
  ) : (
    fallback
  );
}

/**
 * The models publish accepts. An agent saved on a model no longer offered still shows it, marked, so it can be changed;
 * with no list (it did not load) nothing is claimed about it. An unpriced model is marked in the list.
 */
export function ModelSelect({ id, value, onValueChange, aliases, className, invalid }: { id: string; value: string; onValueChange: (v: string) => void; aliases: ModelAlias[]; className?: string; invalid?: boolean }) {
  const offered = aliases.some((a) => a.name === value);
  const options = [
    ...(value && !offered ? [{ value, label: value, hint: aliases.length > 0 ? 'no longer offered, choose another to publish' : undefined }] : []),
    ...aliases.map((a) => ({ value: a.name, label: a.name, hint: isUnpriced(a) ? 'no price' : undefined })),
  ];
  return <Combobox id={id} options={options} value={value} onChange={onValueChange} noun="models" className={className} invalid={invalid} />;
}
