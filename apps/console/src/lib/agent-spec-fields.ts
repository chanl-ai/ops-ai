/**
 * The agent page's draft fields written at their homes in the agent spec, which is the one way an agent's behaviour
 * is saved (PUT /v1/agents/{id}/spec). Each field changed in `fields` replaces its part of the spec as read; every
 * other part goes back as it came. The homes follow the field table of the agents SDK and CLI design.
 *
 * Kept free of runtime imports: the ui use-case scripts load this file directly to save an agent the way the page does.
 */
import type { AgentSpec } from '@chanl-ai/ops-ai';
import type { AgentPatch } from '@/lib/types/domain';

type Spec = Record<string, unknown>;
type Obj = Record<string, unknown>;

const obj = (v: unknown): Obj => (v && typeof v === 'object' && !Array.isArray(v) ? (v as Obj) : {});
/** `value` without its undefined and null keys, so an unset cap leaves the spec's default in place. */
const defined = (value: Obj): Obj => Object.fromEntries(Object.entries(value).filter(([, v]) => v !== undefined && v !== null));
const orNull = (v: Obj): Obj | undefined => (Object.keys(v).length ? v : undefined);

// The brief's fixed headings, in the order the prompt reads them; a list heading holds one item a line.
const FIXED: [keyof AgentPatchBrief, string, string][] = [
  ['purpose', 'purpose', 'Purpose'],
  ['goal', 'goal', 'Goal'],
  ['howToAnswer', 'how_to_answer', 'How to answer'],
  ['handOff', 'hand_off', 'Hand off'],
  ['examples', 'examples', 'Examples'],
  ['never', 'never', 'Never'],
  ['success', 'success', 'Success checks'],
];
type AgentPatchBrief = NonNullable<AgentPatch['brief']>;

/** The brief editor's brief as the spec's sections: each fixed heading that holds text, then the added sections. */
export function briefSections(brief: AgentPatchBrief): { sections: { kind: string; heading: string; text: string }[] } {
  const sections: { kind: string; heading: string; text: string }[] = [];
  for (const [field, kind, heading] of FIXED) {
    const value = brief[field];
    const text = Array.isArray(value) ? value.join('\n') : String(value ?? '');
    if (text.trim()) sections.push({ kind, heading, text });
  }
  for (const s of brief.sections ?? []) sections.push({ kind: s.kind || 'custom', heading: s.name || s.kind || 'Section', text: s.text });
  return { sections };
}

// Every part of a spec draft but the prompt (POST /v1/agents/spec/draft), so drafting the brief keeps the rest as is.
export const DRAFT_PARTS_BUT_PROMPT = ['basics', 'tools', 'knowledge', 'skills', 'helpers', 'guardrails', 'output', 'limits', 'tests', 'loop', 'sandbox', 'hooks'] as const;

/** A drafted spec's prompt as the brief card's headings: its brief sections by kind, else its plain instructions. */
export function briefDraftOf(spec: Spec): { job: string; howToAnswer: string; handOff: string[]; examples: string; never: string[] } {
  const sections = (obj(spec.brief).sections as { kind?: string; text?: string }[] | undefined) ?? [];
  const text = (kind: string) => sections.filter((s) => s.kind === kind).map((s) => s.text ?? '').join('\n');
  const lines = (kind: string) => text(kind).split('\n').map((l) => l.trim()).filter(Boolean);
  return {
    job: text('purpose') || String(spec.role ?? ''),
    howToAnswer: text('how_to_answer') || (sections.length ? '' : String(spec.instructions ?? '')),
    handOff: lines('hand_off'),
    examples: text('examples'),
    never: lines('never'),
  };
}

/** The guardrail switches the spec keeps as a list of rules, beside the topics the agent refuses. */
function guardrailSet(spec: Spec): { rules: unknown[]; blockedTopics: string[] } {
  const g = spec.guardrails;
  if (Array.isArray(g)) return { rules: g, blockedTopics: [] };
  const set = obj(g);
  return { rules: (set.rules as unknown[]) ?? [], blockedTopics: (set.blockedTopics as string[]) ?? [] };
}
const guardrailsOf = (rules: unknown[], blockedTopics: string[]) => (blockedTopics.length ? { rules, blockedTopics } : rules);

type Range = { min: number; max: number; default?: number };
type RangedLimits = { temperature?: Range; budget?: { ceilingUsd: number; defaultUsd: number } };

/**
 * An agent's limits as its draft holds them. The service answers every saved range with a default beside it: the
 * agent's own temperature, else the range's lowest. That lowest is no temperature of the agent, so the draft leaves it
 * out: a default in a draft is then the agent's own, or a number the person typed.
 */
export function draftLimits<L extends RangedLimits>(limits: L, own: unknown): L {
  if (!limits?.temperature || typeof own === 'number') return limits;
  return { ...limits, temperature: { min: limits.temperature.min, max: limits.temperature.max } };
}

/**
 * Whether a draft's limits are the saved copy's. A draft range whose Default is empty keeps the agent's own
 * temperature, which is the default the saved copy holds beside its range, so an empty Default is no change. A
 * Default the draft does hold is compared as it is: a typed number is a change until it is saved.
 */
export function sameLimits(saved: RangedLimits | undefined, draft: RangedLimits | undefined, same: (x: unknown, y: unknown) => boolean): boolean {
  const [ts, td] = [saved?.temperature, draft?.temperature];
  if (!ts || !td || td.default !== undefined) return same(saved, draft);
  return same({ ...saved, temperature: { min: ts.min, max: ts.max } }, draft);
}

/**
 * The limit numbers left empty, by the id of their field. An empty number is never sent: the service would put its
 * own in its place (the widest range, the ceiling as the default), which is not what the person saw.
 */
export function emptyLimitNumbers(limits: RangedLimits): Record<string, string> {
  const out: Record<string, string> = {};
  const need = (id: string, v: number | undefined) => {
    if (v === undefined || Number.isNaN(v)) out[id] = 'Enter a number.';
  };
  if (limits.temperature) (need('lim-temp-min', limits.temperature.min), need('lim-temp-max', limits.temperature.max));
  if (limits.budget) (need('lim-budget-default', limits.budget.defaultUsd), need('lim-budget-ceiling', limits.budget.ceilingUsd));
  return out;
}

/**
 * The range the "Callers may set temperature" switch starts with: 0 to 1, reaching up to the agent's own temperature
 * when that is higher, so the range always holds the temperature the agent keeps while Default is empty.
 */
export function startingTemperatureRange(own: unknown): { min: number; max: number } {
  return { min: 0, max: typeof own === 'number' && own > 1 ? own : 1 };
}

/** `spec` with each field of `fields` written at its home; `fields` uses the agent page's draft names. */
export function specWithFields(spec: AgentSpec, fields: AgentPatch): AgentSpec {
  const out: Spec = { ...(spec as unknown as Spec) };
  const f = fields as AgentPatch & Obj;
  for (const key of ['name', 'role', 'model', 'channels', 'toolIds', 'collections', 'skillMenu', 'accounts', 'allTeamKnowledgeBases'] as const) {
    if (f[key] !== undefined) out[key] = f[key];
  }
  if (f.memory !== undefined) out.memory = f.memory;
  if (f.instructions !== undefined) {
    // Instructions and a brief are two ways of writing the prompt; plain instructions replace the brief.
    out.instructions = f.instructions;
    delete out.brief;
    if (out.promptMode === 'brief') delete out.promptMode;
  }
  if (f.brief !== undefined) {
    out.brief = briefSections(f.brief);
    delete out.instructions;
    out.promptMode = f.promptMode ?? 'brief';
  } else if (f.promptMode !== undefined) out.promptMode = f.promptMode;

  const settings: Obj = { ...obj(out.modelSettings) };
  const loop: Obj = { kind: 'auto', ...obj(out.loop) };
  let loopChanged = false;
  if (f.modelSettings !== undefined) {
    // The page's settings are the model's knobs; the fallback alias and the thinking level are kept beside them.
    const keep = defined({ fallback: settings.fallback, thinking: settings.thinking });
    for (const k of Object.keys(settings)) delete settings[k];
    Object.assign(settings, f.modelSettings, keep);
  }
  if (f.patterns !== undefined) {
    if (f.patterns.thinking === 'default') delete settings.thinking;
    else settings.thinking = f.patterns.thinking;
    if (f.patterns.parallelReads) delete loop.parallelReads;
    else loop.parallelReads = false;
    loopChanged = true;
  }

  const limits: Obj = { ...obj(out.limits) };
  let limitsChanged = false;
  if (f.guardrails !== undefined) {
    const g = f.guardrails;
    out.privacy = { maskPersonalData: g.redactPii };
    out.whenUnsure = g.whenUnsure;
    const { rules } = guardrailSet(out);
    out.guardrails = guardrailsOf(rules, g.blockedTopics ?? []);
    for (const [key, value] of [['maxToolCalls', g.maxToolCallsPerTurn], ['maxSteps', g.maxModelCallsPerTurn]] as const) {
      if (value === undefined) continue;
      if (value === null) delete loop[key];
      else loop[key] = value;
    }
    loopChanged = true;
    const budget = defined({ maxModelCalls: g.maxModelCallsPerConversation, maxCostUsd: g.maxCostPerConversation });
    if (Object.keys(budget).length) limits.conversationBudget = budget;
    else delete limits.conversationBudget;
    limitsChanged = true;
  }
  if (f.guardrailPins !== undefined) {
    const { blockedTopics } = guardrailSet(out);
    const rules = f.guardrailPins.map((p) => defined({ id: p.guardrailId, version: p.version || undefined, enabled: p.enabled === false ? false : undefined }));
    out.guardrails = guardrailsOf(rules, blockedTopics);
  }
  if (f.limits !== undefined) {
    const l = f.limits;
    const kept = limits.conversationBudget;
    for (const k of Object.keys(limits)) delete limits[k];
    Object.assign(
      limits,
      defined({
        budget: l.budget,
        allowedModels: l.allowedModels,
        allowedKnowledgeBaseIds: l.allowedKnowledgeBaseIds,
        switchableToolIds: l.switchableToolIds,
        switchableWidgetIds: l.switchableWidgetIds,
        publicKeyMay: l.publicKeyMay,
        callersMayAddInstructions: l.callersMayAddInstructions,
        conversationBudget: kept,
      }),
    );
    // The switch writes only the caller's range, so on and off again leaves the agent as it was. A default is the
    // agent's own model setting, stored when the person typed one: a draft holds a default only when the agent has a
    // temperature of its own or the person typed a number (`draftLimits`). Switching off never takes the agent's
    // temperature away.
    if (l.temperature) {
      limits.temperature = { min: l.temperature.min, max: l.temperature.max };
      const typed = l.temperature.default;
      if (typeof typed === 'number' && !Number.isNaN(typed) && typed !== obj(out.modelSettings).temperature) settings.temperature = typed;
    }
    limitsChanged = true;
  }
  if (f.modelSettings !== undefined || f.patterns !== undefined || f.limits?.temperature) {
    const s = orNull(settings);
    if (s) out.modelSettings = s;
    else delete out.modelSettings;
  }
  if (limitsChanged) {
    const l = orNull(limits);
    if (l) out.limits = l;
    else delete out.limits;
  }
  if (loopChanged) {
    // An automatic loop with nothing set is the same as no loop.
    const { kind, ...rest } = loop;
    if (kind === 'auto' && !Object.keys(rest).length) delete out.loop;
    else out.loop = loop;
  }

  const widgets: Obj = { ...obj(out.widgets) };
  if (f.widgetPins !== undefined) widgets.pins = f.widgetPins.map((p) => defined({ id: p.widgetId, version: p.version || undefined }));
  if (f.widgets !== undefined) Object.assign(widgets, { compose: f.widgets.compose, perTurn: f.widgets.perTurn });
  if (f.widgetPins !== undefined || f.widgets !== undefined) out.widgets = defined(widgets);
  if (f.toolUse !== undefined) {
    // Rebuilt whole from the page: a merge over the spec would keep a value the person cleared. Unset values are left
    // out, and the install's default the read carries beside them is never part of the draft.
    const t = f.toolUse;
    const tools = defined({ pinned: t.pinned.length ? t.pinned : undefined, discoveryCap: t.discoveryCap, knowledgeSearch: t.knowledgeSearch });
    if (Object.keys(tools).length) out.tools = tools;
    else delete out.tools;
  }
  return out as unknown as AgentSpec;
}
