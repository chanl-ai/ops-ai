import type { BaseSourceDefaults } from './types/knowledge';

type BaseSteps = BaseSourceDefaults['strategies'];

/** The steps a base starts a new source with when it holds none of its own: kb-service's default for a file source. */
export const DEFAULT_SOURCE_STEPS: BaseSteps = ['structure', 'context_headers', 'table_rows'];

/** The passage sizes a base holds until someone changes them (kb-service's `sourceDefaults`). */
export const DEFAULT_SPLIT_SIZES = { size: 400, overlap: 40, childSize: 120 };

/** The step controls of a base's Passages settings: the Split select and the switches under it. */
export interface SplitFields {
  split: 'structure' | 'fixed';
  contextHeaders: boolean;
  tableRows: boolean;
  parentChild: boolean;
  clean: boolean;
}

/** The controls a base's source steps set. Table rows is a switch beside the Split choice, never one of its values. */
export function splitFieldsOf(steps: readonly string[]): SplitFields {
  return {
    split: steps.includes('fixed') ? 'fixed' : 'structure',
    contextHeaders: steps.includes('context_headers'),
    tableRows: steps.includes('table_rows'),
    parentChild: steps.includes('parent_child'),
    clean: steps.includes('clean'),
  };
}

/**
 * The steps the controls save, in the order of kb-service's default list. A base whose list differs from the default
 * is read as having chosen its steps, and a new source of it is then not offered the document card, so a save that
 * changes nothing here must give the default back as it is. Parent and child needs sections, so fixed-size splitting
 * leaves it out.
 */
export function stepsOfSplitFields(f: SplitFields): BaseSteps {
  const steps: BaseSteps = [f.split];
  if (f.contextHeaders) steps.push('context_headers');
  if (f.tableRows) steps.push('table_rows');
  if (f.parentChild && f.split !== 'fixed') steps.push('parent_child');
  if (f.clean) steps.push('clean');
  return steps;
}
