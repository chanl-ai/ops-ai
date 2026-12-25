import { STRATEGY_LABEL } from '../sources/ingest-meta.ts';

type Steps = { strategies: readonly string[] };
type Attached = { source: { type: string; collection?: string | null; ingest?: Steps | null } };

const SPLITS = ['structure', 'fixed'] as const;

/**
 * The one line an add dialog says about how its data is split and filed: the settings of the base's source of that
 * kind when it has exactly one, else the split a new source of the base gets. The settings themselves are changed on
 * the Settings tab, never in an add dialog.
 */
export function appliesLine(kb: { sourceDefaults: Steps; attached?: readonly Attached[] | null }, type: 'file' | 'text'): string {
  const own = (kb.attached ?? []).filter((a) => a.source.type === type);
  const one = own.length === 1 ? own[0].source : undefined;
  const steps = one?.ingest?.strategies ?? kb.sourceDefaults.strategies;
  const split = SPLITS.find((s) => steps.includes(s));
  if (!split) return 'Split as the knowledge base’s settings say.';
  return `${STRATEGY_LABEL[split]}${one?.collection ? `, in collection ${one.collection}` : ''}.`;
}
