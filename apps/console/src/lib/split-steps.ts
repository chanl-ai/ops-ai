import type { BaseSourceDefaults } from './types/knowledge';

type BaseSteps = BaseSourceDefaults['strategies'];

/** The steps a base starts a new source with when it holds none of its own: kb-service's default for a file source. */
export const DEFAULT_SOURCE_STEPS: BaseSteps = ['structure', 'context_headers'];

/** The step controls of a base's Passages settings: the Split select and the switches under it. */
export interface SplitFields {
  split: 'structure' | 'fixed' | 'table_rows';
  contextHeaders: boolean;
  tableRows: boolean;
  parentChild: boolean;
  clean: boolean;
}

/** The controls a base's source steps set. */
export function splitFieldsOf(steps: readonly string[]): SplitFields {
  return {
    split: steps.includes('table_rows') ? 'table_rows' : steps.includes('fixed') ? 'fixed' : 'structure',
    contextHeaders: steps.includes('context_headers'),
    tableRows: steps.includes('table_rows'),
    parentChild: steps.includes('parent_child'),
    clean: steps.includes('clean'),
  };
}

/** The steps the controls save. Parent and child needs sections, so fixed-size splitting leaves it out. */
export function stepsOfSplitFields(f: SplitFields): BaseSteps {
  const steps: BaseSteps = [f.split];
  if (f.contextHeaders) steps.push('context_headers');
  if (f.parentChild && f.split !== 'fixed') steps.push('parent_child');
  if (f.clean) steps.push('clean');
  return steps;
}
