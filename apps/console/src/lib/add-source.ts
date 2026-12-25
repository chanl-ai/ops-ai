import { DEFAULT_SOURCE_STEPS, DEFAULT_SPLIT_SIZES } from './split-steps.ts';
import type { IngestStrategy } from './types/knowledge-ingest';
import type { BaseSourceDefaults, Schedule, SourceInput, SourceKindOption } from './types/knowledge';

/** The three steps that call a model at each sync: likely questions (`faq`), FAQ drafts (`faq_pairs`) and a card for
 *  each document (`card`). */
export interface AiSwitches {
  questions: boolean;
  drafts: boolean;
  cards: boolean;
}

/** The kind's default steps with the three AI steps set as switched; the rest of the kind's steps are kept as they are. */
export function strategiesWith(defaults: IngestStrategy[], ai: AiSwitches): IngestStrategy[] {
  const kept = defaults.filter((s) => s !== 'faq' && s !== 'faq_pairs' && s !== 'card');
  return [...kept, ...(ai.questions ? (['faq'] as const) : []), ...(ai.drafts ? (['faq_pairs'] as const) : []), ...(ai.cards ? (['card'] as const) : [])];
}

/** Whether the kind's defaults already turn an AI step on, so the switch starts on. */
export const aiDefaults = (kind: SourceKindOption): AiSwitches => ({
  questions: kind.defaults.ingest.strategies.includes('faq'),
  drafts: kind.defaults.ingest.strategies.includes('faq_pairs'),
  cards: kind.defaults.ingest.strategies.includes('card'),
});

/**
 * Pieces a page or file is split into before the source exists: one for a short page, five for a long one. kb-service
 * makes one model call per piece for each AI step, so the range of calls follows from these two bounds.
 */
export const PIECES_LOW = 1;
export const PIECES_HIGH = 5;

/**
 * The first sync's model calls for `units` pages or files: a low-to-high range for questions and drafts, which ask
 * once per passage, and `cards`, one call per page or file with no range. Null when no AI step is on.
 */
export function firstSyncCalls(units: number, ai: AiSwitches): { low: number; high: number; cards: number } | null {
  const steps = Number(ai.questions) + Number(ai.drafts);
  if ((!steps && !ai.cards) || units <= 0) return null;
  return { low: units * PIECES_LOW * steps, high: units * PIECES_HIGH * steps, cards: ai.cards ? units : 0 };
}

/**
 * How a new source of the base splits: what the base sets apart from the defaults, else the kind's own. It is
 * kb-service's rule for the sizes of a new source of a base; the steps are sent with the create, so they follow it here.
 */
export function splitFor(kind: SourceKindOption, base?: BaseSourceDefaults) {
  const own = kind.defaults.ingest;
  const chosen = !!base && base.strategies.join() !== DEFAULT_SOURCE_STEPS.join();
  const sized = (k: keyof typeof DEFAULT_SPLIT_SIZES) => (base && base[k] !== DEFAULT_SPLIT_SIZES[k] ? base[k] : own[k]);
  return { strategies: chosen ? (base.strategies as IngestStrategy[]) : own.strategies, size: sized('size'), overlap: sized('overlap') };
}

/** What Add source sends to `POST /v1/sources` (the caller adds `kbIds` and `sync`): the kind, its values, schedule and steps. */
export function createInput(p: { kind: SourceKindOption; name: string; values: Record<string, unknown>; schedule: Schedule; ai: AiSwitches; fileIds: string[]; names?: Record<string, string>; base?: BaseSourceDefaults }): SourceInput {
  const tool = p.kind.type === 'tool';
  // A name is sent only for a file that is added: a failed upload has a folder path too.
  const names = Object.fromEntries(Object.entries(p.names ?? {}).filter(([id]) => p.fileIds.includes(id)));
  return {
    type: p.kind.type,
    name: p.name.trim(),
    config: tool ? { plugin: p.kind.plugin, source: p.kind.source, values: p.values } : {},
    schedule: p.schedule,
    ingest: { strategies: strategiesWith(splitFor(p.kind, p.base).strategies, p.ai) },
    ...(tool ? {} : { fileIds: p.fileIds, ...(Object.keys(names).length ? { names } : {}) }),
  };
}

/** Whether Add source shows the kind greyed out: an app with no working connection, or one create would refuse. */
export const kindUnavailable = (k: Pick<SourceKindOption, 'needsConnection' | 'connected' | 'canCreate'>): boolean =>
  (!!k.needsConnection && !k.connected) || k.canCreate === false;

/** What keeps an app's kind from being added, said beside it; null for one that is ready. */
export function appNotReady(k: Pick<SourceKindOption, 'state' | 'needsConnection' | 'connected'>): string | null {
  if (k.state === 'off') return 'Off for this team';
  if (k.state === 'needs_sign_in_setup') return 'Needs a sign-in setup';
  return k.needsConnection && !k.connected ? 'Not connected' : null;
}

/** The kinds that get a link to their app's page: the app is off, needs setting up, or has no working connection. A kind
 *  refused because its connection signs in each person is not fixed there, so it gets no link. */
export function kindsToConnect<T extends Pick<SourceKindOption, 'state' | 'needsConnection' | 'connected' | 'cannotCreateCode' | 'plugin'>>(options: T[]): T[] {
  return options.filter((k) => !!appNotReady(k) && k.cannotCreateCode !== 'sign_in_not_team' && !!k.plugin);
}

const switchedOff = (k: SourceKindOption) => k.state === 'off' || k.state === 'needs_sign_in_setup';

/** Where "Website or sitemap" leads: the website's kind, or what to say when its app is off and what the caller can do. */
export function sitePreset(kinds: SourceKindOption[], who: { mayManageApps: boolean }): { kind?: SourceKindOption; off?: { message: string; action: 'turn_on' | 'ask_admin'; plugin?: string } } {
  const site = kinds.find((k) => k.type === 'tool' && !!k.site);
  if (site && !switchedOff(site)) return site.canCreate === false ? {} : { kind: site };
  const plugin = site?.plugin ?? undefined;
  return who.mayManageApps
    ? { off: { message: 'Website is off for this team. Turn it on to add the pages of a site.', action: 'turn_on', plugin } }
    : { off: { message: 'Website is off for this team. Ask a team admin to turn it on.', action: 'ask_admin', plugin } };
}

/** What "From your apps" lists: the apps' kinds, ready or not, or where to go when the team has none. */
export function appKinds(kinds: SourceKindOption[]): { kinds: SourceKindOption[]; empty?: { href: string } } {
  const apps = kinds.filter((k) => k.group === 'apps');
  return apps.length ? { kinds: apps } : { kinds: apps, empty: { href: '/data/connectors' } };
}
