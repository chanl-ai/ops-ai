'use client';

import * as React from 'react';
import Link from 'next/link';
import { ArrowUpRight, BookOpen, LayoutTemplate, Plus } from 'lucide-react';

import { EvalSummaryLine } from '@/components/evals/eval-meta';
import { AccountSelect } from '@/components/connections/account-select';
import { AgentToolsByApp, Editable } from '@/components/agents/agent-tools-by-app';
import { EntityPicker } from '@/components/shared/entity-picker';
import { OptionAddDialog } from '@/components/shared/option-add-dialog';
import { FormField } from '@/components/shared/form-field';
import { SettingsSection } from '@/components/shared/settings-section';
import { LiveBadge } from '@/components/status-badges';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Checkbox } from '@/components/ui/checkbox';
import { Input } from '@/components/ui/input';
import { Label } from '@/components/ui/label';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { ListSection } from '@/components/shared/list-section';
import { guardrailOptions, knowledgeBaseOptions, useOptionLabels, widgetOptionsFor } from '@/hooks/options-queries';
import { useGuardrailsByIds, type Guardrail } from '@/hooks/guardrail-queries';
import type { Lookups } from '@/lib/api';
import { relativeTime } from '@/lib/format';
import { type AgentKnowledge, DISCOVERY_CAP_MAX, type KnowledgeReach, knowledgeReach, parseDiscoveryCap, pinsGranted, searchesKnowledge, type ToolUseDraft, type ToolUseProblems, toolUseDraftOf } from '@/lib/tool-use';
import type { WidgetPin, WidgetSettings } from '@/lib/types/widgets';
import { sameValue } from '@/lib/autosave';
import { draftLimits, emptyLimitNumbers, sameLimits, startingTemperatureRange } from '@/lib/agent-spec-fields';
import type { Agent, AgentControls, AgentGuardrails, AgentLimits, AgentPatterns, AgentPublicKeyOverride, AgentRun, Channel, GrantableTool, MemorySettings, ModelAlias, ModelSettings, SkillMenu } from '@/lib/types/domain';


/**
 * Everything one save of the agent page can change. The tool list is not here: a grant, an @ insert and a skill
 * attach each change it on the stored agent, so a page's copy of it is never written back over them.
 */
export interface AgentDraft {
  name: string;
  role: string;
  model: string;
  /** The knobs set on the model; one left out takes the catalog default. */
  modelSettings: ModelSettings;
  channels: Channel[];
  instructions: string;
  /** The account each app's calls use (app id to account name); an app it does not name uses its default. */
  accounts: Record<string, string>;
  guardrails: AgentGuardrails;
  guardrailPins: { guardrailId: string; version: number; enabled: boolean }[];
  limits: AgentLimits;
  /** As the API returns them (name and required tools included); the save sends id and version only. */
  widgetPins: WidgetPin[];
  widgets: WidgetSettings;
  memory: MemorySettings;
  skillMenu: SkillMenu;
  /** How the model works through a turn; saved with the version. */
  patterns: AgentPatterns;
  /** The pinned tools, the search cap and the knowledge switch; saved whole as the spec's `tools`. */
  toolUse: ToolUseDraft;
}

export const draftOf = (a: Agent): AgentDraft => ({
  name: a.name,
  role: a.role,
  model: a.model,
  modelSettings: a.modelSettings ?? {},
  channels: a.channels,
  instructions: a.instructions,
  accounts: a.accounts ?? {},
  guardrails: a.guardrails,
  guardrailPins: (a.guardrailPins ?? []).map((p) => ({ guardrailId: p.guardrailId, version: p.version, enabled: p.enabled ?? true })),
  limits: draftLimits(a.limits, a.modelSettings?.temperature),
  widgetPins: a.widgetPins ?? [],
  widgets: a.widgets ?? { compose: false, perTurn: null },
  memory: a.memory ?? { enabled: true, kinds: ['fact', 'preference', 'episode'] },
  skillMenu: a.skillMenu ?? 'team',
  patterns: a.patterns ?? { thinking: 'default', parallelReads: true },
  toolUse: toolUseDraftOf(a.tools),
});

/**
 * Keeps the limits in step with the version they are saved on, as agents-service requires: the agent's model is the
 * default and allowed, its knowledge bases are allowed, and only granted tools may be switched off.
 */
export function followLimits(d: AgentDraft, toolIds: string[], collections: string[]): AgentDraft {
  const l = d.limits;
  const limits: AgentLimits = {
    ...l,
    defaultModel: d.model,
    allowedModels: l.allowedModels.includes(d.model) ? l.allowedModels : [d.model, ...l.allowedModels.filter((m) => m !== l.defaultModel)],
    allowedKnowledgeBaseIds: [...new Set([...collections, ...l.allowedKnowledgeBaseIds])],
    switchableToolIds: l.switchableToolIds.filter((t) => toolIds.includes(t)),
    ...(l.switchableWidgetIds ? { switchableWidgetIds: l.switchableWidgetIds.filter((w) => d.widgetPins.some((p) => p.widgetId === w)) } : {}),
  };
  return JSON.stringify(limits) === JSON.stringify(l) ? d : { ...d, limits };
}

const SECTION: Record<keyof AgentDraft, string> = {
  name: 'Identity',
  role: 'Identity',
  model: 'Identity',
  modelSettings: 'Identity',
  channels: 'Identity',
  instructions: 'Instructions',
  accounts: 'Tools',
  guardrails: 'Guardrails',
  guardrailPins: 'Guardrails',
  limits: 'Caller limits',
  widgetPins: 'Widgets',
  widgets: 'Widgets',
  memory: 'Memory',
  skillMenu: 'Skills',
  patterns: 'Model and limits',
  toolUse: 'Tools',
};

/** Keeps the pinned tools among the granted ones, as the service does when it removes a grant. */
export function followPins(d: AgentDraft, toolIds: string[]): AgentDraft {
  const toolUse = pinsGranted(d.toolUse, toolIds);
  return toolUse === d.toolUse ? d : { ...d, toolUse };
}

/** The draft's fields whose values differ from the saved agent's: what the page counts as unsaved and what a save sends. */
export function changedFields(saved: AgentDraft, draft: AgentDraft): (keyof AgentDraft)[] {
  const same = (k: keyof AgentDraft) => (k === 'limits' ? sameLimits(saved.limits, draft.limits, sameValue) : sameValue(saved[k], draft[k]));
  return (Object.keys(draft) as (keyof AgentDraft)[]).filter((k) => !same(k));
}

/** Section names whose values differ between the saved agent and the draft. */
export function changedSections(saved: AgentDraft, draft: AgentDraft) {
  return [...new Set(changedFields(saved, draft).map((k) => SECTION[k]))];
}

/** The limit numbers left empty, by field id: each blocks saving until a number is typed (`emptyLimitNumbers`). */
export const limitErrors = (draft: AgentDraft): Record<string, string> => emptyLimitNumbers(draft.limits);


type Set = <K extends keyof AgentDraft>(k: K, v: AgentDraft[K]) => void;

/** The one-line job, asked only while the prompt is plain text: a brief's Purpose is the job. */
export function AgentJobField({ draft, set, error }: { draft: AgentDraft; set: Set; error?: string }) {
  return (
    <FormField id="ag-role" label="Job" error={error}>
      <Input id="ag-role" value={draft.role} onChange={(e) => set('role', e.target.value)} className="bg-card" aria-invalid={!!error} />
    </FormField>
  );
}

/** `toolbar` holds the prompt builder and "Attach always-on skill"; `footer` lists the always-on skills that add to every turn. */
export function InstructionsSection({ draft, set, toolbar, footer, textareaRef }: { draft: AgentDraft; set: Set; toolbar?: React.ReactNode; footer?: React.ReactNode; textareaRef?: React.Ref<HTMLTextAreaElement> }) {
  return (
    <SettingsSection title="Instructions" description="What the agent must always and never do.">
      {toolbar && <div className="mb-2 flex flex-wrap justify-end gap-2">{toolbar}</div>}
      <Textarea
        ref={textareaRef}
        value={draft.instructions}
        onChange={(e) => set('instructions', e.target.value)}
        className="min-h-56 bg-card font-mono text-[13px] leading-relaxed"
        placeholder="Always cite the policy section behind a decision. Never release funds without a confirmed callback."
        aria-label="Instructions"
      />
      <p className="mt-1.5 text-xs text-muted-foreground tabular-nums">{draft.instructions.length.toLocaleString()} characters</p>
      {footer && <div className="mt-2">{footer}</div>}
    </SettingsSection>
  );
}

/** What the knowledge switch says, by what the agent can search and whether the switch is on. */
const KNOWLEDGE_COPY: Record<KnowledgeReach, { on: string; off: string }> = {
  team: { on: 'It searches all of the team’s knowledge and cites it in answers. Turn off to have it answer without it.', off: 'Off: it answers without the team’s knowledge and cites nothing from it.' },
  bases: { on: 'It searches its knowledge bases and cites them in answers. Turn off to have it answer without them.', off: 'Off: it answers without its knowledge bases and cites nothing from them.' },
  none: { on: '', off: 'It has no knowledge bases to search. Add one under Knowledge.' },
};

/**
 * The tools the agent may call, grouped by app, added through the two-step picker. Grants the registry no longer
 * offers (unpublished, hidden or removed from their module) are listed apart with Remove.
 */
export function ToolsSection({
  agentId,
  agentName,
  draft,
  set,
  toolIds,
  onChange,
  stale = [],
  canEdit,
  knowledge,
  defaultCap,
  problems,
}: {
  agentId: string;
  agentName: string;
  draft: AgentDraft;
  set: Set;
  toolIds: string[];
  onChange: (change: { add?: string[]; remove?: string[] }) => void;
  stale?: string[];
  /** Whether the person may change the agent; the section stays readable (rows open) when not. */
  canEdit: boolean;
  /** What the agent can search; the knowledge switch reads on by default when there is anything to search. */
  knowledge: AgentKnowledge;
  /** The install's cap on tool searches per reply, shown while the agent sets none of its own. */
  defaultCap: number | null;
  /** What the service refused in the last save, by field. */
  problems: ToolUseProblems;
}) {
  const use = draft.toolUse;
  const setUse = (change: Partial<ToolUseDraft>) => set('toolUse', { ...use, ...change });
  const reach = knowledgeReach(knowledge);
  const searching = searchesKnowledge(use, knowledge);
  return (
    <AgentToolsByApp
      agentId={agentId}
      agentName={agentName}
      count={toolIds.length}
      stale={stale.filter((id) => toolIds.includes(id))}
      onChange={onChange}
      canEdit={canEdit}
      pins={{ ids: use.pinned, problems: problems.pins, onChange: (id, on) => setUse({ pinned: on ? [...new Set([...use.pinned, id])] : use.pinned.filter((p) => p !== id) }) }}
    >
      <Editable canEdit={canEdit}>
        <div className="border-t p-4">
          <FormField id="agent-accounts" label="Account" hint="Which account of an app this agent’s calls use. A workflow step that names its own account wins.">
            <AccountSelect id="agent-accounts" value={draft.accounts} onChange={(v) => set('accounts', v)} />
          </FormField>
        </div>
        <div className="flex flex-col gap-4 border-t p-4" data-testid="agent-tool-use">
          <p className="text-sm font-medium">How it uses its tools</p>
          <CapField
            id="agent-tool-cap"
            testId="agent-tool-cap"
            label="Tool searches per reply"
            value={use.discoveryCap}
            onChange={(v) => setUse({ discoveryCap: v })}
            hint={`How many times it may search for a tool or load a skill in one reply, 0 to ${DISCOVERY_CAP_MAX}.${defaultCap === null ? '' : ` Default: ${defaultCap}.`}`}
            placeholder={defaultCap === null ? 'e.g. 6' : `e.g. ${defaultCap}`}
            read={parseDiscoveryCap}
            min={0}
            max={DISCOVERY_CAP_MAX}
            error={problems.cap}
          />
          <div className="flex items-center justify-between gap-4 rounded-md border bg-card px-3 py-2.5">
            <div className="min-w-0">
              <Label htmlFor="agent-knowledge-search">Search its knowledge</Label>
              <p className="text-xs text-muted-foreground">
                {KNOWLEDGE_COPY[reach][searching ? 'on' : 'off']}
              </p>
            </div>
            <Switch id="agent-knowledge-search" data-testid="agent-knowledge-search" checked={searching} disabled={reach === 'none'} onCheckedChange={(v) => setUse({ knowledgeSearch: v ? null : false })} />
          </div>
        </div>
      </Editable>
    </AgentToolsByApp>
  );
}

/**
 * The knowledge bases the agent may search and cite, picked through the options route. The list is the stored agent's:
 * a pick is its own save (`onChange`), never part of the draft the page autosaves.
 */
export function KnowledgeSection({ collections, onChange }: { collections: string[]; onChange: (change: { add: string[]; remove: string[] }) => void }) {
  const labels = new Map((useOptionLabels(knowledgeBaseOptions, collections).data?.data ?? []).map((o) => [o.id, o]));
  return (
    <ListSection
      id="agent-knowledge"
      icon={BookOpen}
      title="Knowledge"
      count={collections.length}
      description="Knowledge bases the agent may search and cite."
      add={<KnowledgeAdd collections={collections} onAdd={(id) => onChange({ add: [id], remove: [] })} />}
      rows={collections.map((id) => ({ id, title: labels.get(id)?.label ?? id, description: labels.get(id)?.hint ?? undefined, remove: { label: `Remove ${labels.get(id)?.label ?? id}`, onClick: () => onChange({ add: [], remove: [id] }) } }))}
      empty="No knowledge bases. The agent cannot cite policy or product documents."
    >
      <p className="border-t px-4 py-3 text-xs text-muted-foreground" data-testid="agent-knowledge-per-call">Up to 10 knowledge bases are searched in one call.</p>
    </ListSection>
  );
}

/** Add opens the shared search-and-add dialog over the team's knowledge bases; the one chosen is its own save. */
function KnowledgeAdd({ collections, onAdd }: { collections: string[]; onAdd: (id: string) => void }) {
  const [open, setOpen] = React.useState(false);
  return (
    <>
      <Button type="button" variant="outline" size="sm" onClick={() => setOpen(true)} data-testid="agent-knowledge-picker">
        <Plus /> Add
      </Button>
      <OptionAddDialog source={knowledgeBaseOptions} held={collections} open={open} onOpenChange={setOpen} title="Add knowledge" description="The agent may search and cite what it holds." what="knowledge bases" empty="This team has no knowledge bases yet. A builder can add one in Knowledge." onAdd={onAdd} testId="knowledge-picker" />
    </>
  );
}

/** Widgets the agent may show in chat: pinned templates by version, composition and a per-answer cap. */
export function WidgetsSection({ draft, set, toolIds }: { draft: AgentDraft; set: Set; toolIds: string[] }) {
  // A new pin takes the published version on save (version 0 is sent as none); a held pin keeps its version.
  const choose = (ids: string[]) => set('widgetPins', ids.map((id) => draft.widgetPins.find((p) => p.widgetId === id) ?? { widgetId: id, version: 0, name: id }));
  return (
    <SettingsSection title={`Widgets · ${draft.widgetPins.length}`} description="Widgets the agent may fill in a chat answer, and whether it may lay out its own from the approved building blocks.">
      <div className="flex flex-col gap-4">
        {draft.widgetPins.length === 0 && <p className="text-sm text-muted-foreground">No widgets. The agent answers with text, tables and charts only.</p>}
        <EntityPicker source={widgetOptionsFor(toolIds)} value={draft.widgetPins.map((p) => p.widgetId)} onChange={choose} addLabel="Choose widgets" searchPlaceholder="Search widgets…" emptyText="No published widget matches." icon={LayoutTemplate} testId="agent-widget-pins" />
        <div className="flex items-center justify-between gap-4 rounded-md border bg-card px-3 py-2.5">
          <div>
            <Label htmlFor="widgets-compose">Lay out its own widgets</Label>
            <p className="text-xs text-muted-foreground">Built only from the approved building blocks, checked before anything is shown, and marked as composed by the agent.</p>
          </div>
          <Switch id="widgets-compose" checked={draft.widgets.compose} onCheckedChange={(v) => set('widgets', { ...draft.widgets, compose: v })} />
        </div>
        <FormField id="widgets-per-turn" label="Widgets per answer" optional hint="Leave empty for no limit.">
          <Input
            id="widgets-per-turn"
            type="number"
            min={1}
            className="w-32"
            value={draft.widgets.perTurn ?? ''}
            placeholder="e.g. 3"
            onChange={(e) => set('widgets', { ...draft.widgets, perTurn: e.target.value === '' ? null : Math.max(1, Number(e.target.value)) })}
          />
        </FormField>
      </div>
    </SettingsSection>
  );
}

const UNSURE: Record<AgentGuardrails['whenUnsure'], string> = {
  handoff: 'Hand to a person',
  ask: 'Ask the customer to clarify',
  decline: 'Decline and explain why',
};

/** A cap as a number field: empty is no cap, so a real agent is not held to a small menu of choices. */
function CapField({
  id,
  label,
  value,
  onChange,
  hint,
  placeholder,
  decimal,
  read,
  min,
  max,
  error,
  testId,
}: {
  id: string;
  label: string;
  value: number | null;
  onChange: (v: number | null) => void;
  hint: string;
  placeholder: string;
  decimal?: boolean;
  /** Reads the typed text for a cap with its own range (zero allowed, an upper limit); the default reads a count or a cost of at least the smallest unit. */
  read?: (raw: string) => { cap: number | null } | { problem: string };
  min?: number;
  max?: number;
  /** What the service refused, shown while nothing typed is refused here. */
  error?: string;
  testId?: string;
}) {
  // A cost cap takes cents; a count cap is a whole number of at least one.
  const least = decimal ? 0.01 : 1;
  const parse = (raw: string) => (decimal ? Math.round(Number(raw) * 100) / 100 : Math.floor(Number(raw)));
  const reading = (raw: string): { cap: number | null } | { problem: string } => {
    if (read) return read(raw);
    if (raw === '') return { cap: null };
    return parse(raw) >= least ? { cap: parse(raw) } : { problem: `Enter ${least} or more, or leave it empty for no cap.` };
  };
  // What is typed while it is not a cap the agent can hold (zero, a negative): shown with its error, and not saved.
  const [refused, setRefused] = React.useState<string | null>(null);
  const typed = refused === null ? null : reading(refused.trim());
  return (
    <FormField id={id} label={label} hint={hint} error={typed && 'problem' in typed ? typed.problem : error}>
      <Input
        id={id}
        data-testid={testId}
        type="number"
        min={min ?? least}
        max={max}
        step={least}
        inputMode={decimal ? 'decimal' : 'numeric'}
        placeholder={placeholder}
        value={refused ?? value ?? ''}
        aria-invalid={refused !== null || !!error}
        onChange={(e) => {
          const next = reading(e.target.value.trim());
          if ('problem' in next) return setRefused(e.target.value);
          setRefused(null);
          onChange(next.cap);
        }}
        className="bg-card"
      />
    </FormField>
  );
}

/** `shown` are the settings a turn acts on (`Agent.controls.guardrails`); the page offers no other. */
export function GuardrailsSection({ draft, set, shown }: { draft: AgentDraft; set: Set; shown: AgentControls['guardrails'] }) {
  const g = draft.guardrails;
  const put = (patch: Partial<AgentGuardrails>) => set('guardrails', { ...g, ...patch });
  const pinned = new Map(draft.guardrailPins.map((p) => [p.guardrailId, p.version]));
  const off = new Set(draft.guardrailPins.filter((p) => !p.enabled).map((p) => p.guardrailId));
  // Off is saved on the version and goes live with it; the guardrail stays pinned but is not checked.
  const setEnabled = (x: Guardrail, enabled: boolean) => set('guardrailPins', draft.guardrailPins.map((p) => (p.guardrailId === x.id ? { ...p, enabled } : p)));
  // A pin keeps its version; a new pin takes the published one. Deprecated guardrails take no new pins.
  // The picker adds and removes pins (searched on the server); the rows below are the pinned ones, with their
  // version and on/off. A new pin takes the published version on save (version 0 is sent as none).
  const library = useGuardrailsByIds(draft.guardrailPins.map((p) => p.guardrailId));
  const choices = library.data ?? [];
  const choose = (ids: string[]) =>
    set('guardrailPins', ids.map((id) => draft.guardrailPins.find((p) => p.guardrailId === id) ?? { guardrailId: id, version: 0, enabled: true }));
  // Any published version may be pinned; the guardrail's own page lists them all.
  const published = (x: Guardrail) => (x.versions ?? []).filter((v) => v.state === 'published').map((v) => v.version);
  const pinVersion = (x: Guardrail, version: number) => set('guardrailPins', draft.guardrailPins.map((p) => (p.guardrailId === x.id ? { ...p, version } : p)));
  return (
    <SettingsSection title="Guardrails" description="Saved with the agent version. Chat uses the published version; a workflow keeps the version it was published with until it is republished.">
      <div className="flex flex-col gap-4">
        <FormField id="g-topics" label="Blocked topics" hint="Checked on the question and on the answer. A question on a blocked topic gets the guardrail's message instead of an answer. While a guardrail is pinned, answers are checked before they are shown, so they arrive whole instead of streaming.">
          <EntityPicker source={guardrailOptions} value={draft.guardrailPins.map((p) => p.guardrailId)} onChange={choose} addLabel="Pin guardrails" searchPlaceholder="Search guardrails…" emptyText="No published guardrail matches." testId="guardrail-picker" />
          {choices.length === 0 ? null : (
            <div className="flex flex-col gap-2">
              {choices.map((x) => {
                const version = pinned.get(x.id);
                return (
                  // A div, not a label: a label would pass a click on the on/off switch to the pin checkbox.
                  <div key={x.id} className="flex items-start gap-3 rounded-lg border bg-card p-3" data-testid="guardrail-pin">
                    <div className="flex min-w-0 flex-1 flex-col gap-1">
                      <div className="flex flex-wrap items-center gap-2 text-sm font-medium">
                        <Link href={`/build/guardrails/${x.id}`} className="underline-offset-2 hover:underline" data-testid="guardrail-pin-link">
                          {x.name}
                        </Link>
                        {version !== undefined && published(x).length > 1 ? (
                          <Select value={String(version)} onValueChange={(v) => pinVersion(x, Number(v))}>
                            <SelectTrigger className="w-24" aria-label={`${x.name} version`}>
                              <SelectValue />
                            </SelectTrigger>
                            <SelectContent>
                              {published(x).map((n) => (
                                <SelectItem key={n} value={String(n)}>
                                  v{n}
                                </SelectItem>
                              ))}
                            </SelectContent>
                          </Select>
                        ) : (
                          <span className="text-xs font-normal text-muted-foreground">v{version || x.publishedVersion}</span>
                        )}
                        {version !== undefined && (off.has(x.id) ? <Badge variant="outline" className="border-warning/50 text-warning-text" data-testid="guardrail-off">Off · not checked</Badge> : <Badge variant="secondary">Enforced</Badge>)}
                        {x.status === 'deprecated' && <Badge variant="outline">Deprecated</Badge>}
                      </div>
                      <div className="flex flex-wrap gap-1.5">
                        {x.config.topics.map((t) => (
                          <Badge key={t} variant="outline" className="font-normal">
                            {t}
                          </Badge>
                        ))}
                      </div>
                    </div>
                    {version !== undefined && (
                      <Switch checked={!off.has(x.id)} onCheckedChange={(v) => setEnabled(x, v)} aria-label={`Check ${x.name}`} className="mt-0.5" />
                    )}
                  </div>
                );
              })}
            </div>
          )}
        </FormField>
        {shown.includes('redactPii') && (
          <div className="flex items-start justify-between gap-4 rounded-lg border bg-card p-3">
            <div>
              <label htmlFor="g-pii" className="text-sm font-medium">
                Redact personal data
              </label>
              <p className="text-xs text-muted-foreground">SSNs, card and account numbers, emails and phones are masked in replies, stored messages and tool results people see. The agent still reads the real values.</p>
            </div>
            <Switch id="g-pii" checked={g.redactPii} onCheckedChange={(v) => put({ redactPii: v })} />
          </div>
        )}
        <div className="grid gap-4 md:grid-cols-2">
          {shown.includes('maxToolCallsPerTurn') && <CapField id="g-max" label="Tool calls per turn" value={g.maxToolCallsPerTurn} onChange={(v) => put({ maxToolCallsPerTurn: v })} hint="Empty means no cap; the model-call cap still bounds the turn." placeholder="No cap" />}
          {shown.includes('maxModelCallsPerTurn') && <CapField id="g-model-calls" label="Model calls per turn" value={g.maxModelCallsPerTurn ?? null} onChange={(v) => put({ maxModelCallsPerTurn: v })} hint="Empty means the platform default, 50." placeholder="50" />}
          {shown.includes('maxModelCallsPerConversation') && <CapField id="g-conversation-calls" label="Model calls per conversation" value={g.maxModelCallsPerConversation ?? null} onChange={(v) => put({ maxModelCallsPerConversation: v })} hint="When a chat reaches it, the chat pauses until its owner continues. Empty means the platform default, 200." placeholder="200" />}
          {shown.includes('maxCostPerConversation') && <CapField id="g-conversation-cost" label="Cost per conversation" value={g.maxCostPerConversation ?? null} onChange={(v) => put({ maxCostPerConversation: v })} hint="In the price table’s currency. Empty means the platform default, 5.00." placeholder="5.00" decimal />}
          {shown.includes('whenUnsure') && (
          <FormField id="g-unsure" label="When unsure">
            <Select value={g.whenUnsure} onValueChange={(v) => put({ whenUnsure: v as AgentGuardrails['whenUnsure'] })}>
              <SelectTrigger id="g-unsure" className="w-full bg-card">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {Object.entries(UNSURE).map(([v, l]) => (
                  <SelectItem key={v} value={v}>
                    {l}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </FormField>
          )}
        </div>
      </div>
    </SettingsSection>
  );
}

const PUBLIC_KEY: Record<AgentPublicKeyOverride, string> = {
  tools: 'Switch tools off',
  knowledge: 'Narrow knowledge',
  budget: 'Lower the budget',
  outputSchema: 'Set an output schema',
  variables: 'Set variables',
};

const num = (v: string) => (v.trim() === '' ? Number.NaN : Number(v));

type TemperatureLimit = NonNullable<AgentLimits['temperature']>;

/** The limit with one of its fields typed. An emptied Default is no default: the agent keeps its own temperature. */
function withTemperature(t: TemperatureLimit, key: 'min' | 'default' | 'max', typed: string): TemperatureLimit {
  if (key !== 'default' || typed.trim() !== '') return { ...t, [key]: num(typed) };
  return { min: t.min, max: t.max };
}

/** Under an empty Default: what the agent answers with until a number is typed. */
function defaultTemperatureHint(typed: number | undefined, own: unknown): string | undefined {
  if (typed !== undefined) return undefined;
  return typeof own === 'number' ? `Empty keeps the agent’s ${own}.` : 'Empty uses Lowest.';
}

/**
 * What callers may change when they use this agent: a banker in chat, a service through the API, a widget on a public
 * key. Saved with the version and approved in its publish review; anything outside these is refused, never adjusted.
 */
export function LimitsSection({ draft, set, models, tools, toolIds, collections }: { draft: AgentDraft; set: Set; models: ModelAlias[]; tools: GrantableTool[]; toolIds: string[]; collections: string[] }) {
  const l = draft.limits;
  const put = (patch: Partial<AgentLimits>) => set('limits', { ...l, ...patch });
  const toggle = <T,>(list: T[], x: T, on: boolean) => (on ? [...list, x] : list.filter((y) => y !== x));
  const modelNames = [...new Set([draft.model, ...models.map((m) => m.name), ...l.allowedModels])].filter(Boolean);
  const granted = tools.filter((t) => toolIds.includes(t.id));
  const t = l.temperature;
  const b = l.budget;
  const empty = limitErrors(draft);
  return (
    <div data-testid="agent-limits">
    <SettingsSection title="Caller limits" description="What callers may change when they use this agent. Published with the version through its review; a request outside them is refused.">
      <div className="flex flex-col gap-4">
        <FormField id="lim-models" label="Models callers may choose" hint={`The default is the agent's model, ${draft.model || 'the runtime model'}.`}>
          <div className="flex flex-col gap-2">
            {modelNames.map((m) => (
              <label key={m} className="flex items-center gap-2 text-sm">
                <Checkbox checked={l.allowedModels.includes(m)} disabled={m === draft.model} onCheckedChange={(v) => put({ allowedModels: toggle(l.allowedModels, m, v === true) })} aria-label={`Allow ${m}`} />
                <code className="font-mono text-xs">{m}</code>
                {m === draft.model && <Badge variant="secondary">Default</Badge>}
              </label>
            ))}
          </div>
        </FormField>
        <div className="grid gap-4 md:grid-cols-2">
          <div className="flex flex-col gap-2 rounded-lg border bg-card p-3">
            <label className="flex items-center justify-between gap-3 text-sm font-medium" htmlFor="lim-temp">
              Callers may set temperature
              <Switch id="lim-temp" checked={!!t} onCheckedChange={(on) => put({ temperature: on ? startingTemperatureRange(draft.modelSettings.temperature) : undefined })} />
            </label>
            {t && (
              <div className="grid grid-cols-3 gap-2">
                {(['min', 'default', 'max'] as const).map((k) => (
                  <FormField key={k} id={`lim-temp-${k}`} label={k === 'default' ? 'Default' : k === 'min' ? 'Lowest' : 'Highest'} hint={k === 'default' ? defaultTemperatureHint(t.default, draft.modelSettings.temperature) : undefined} error={empty[`lim-temp-${k}`]}>
                    <Input id={`lim-temp-${k}`} type="number" step="0.1" min={0} max={2} value={t[k] === undefined || Number.isNaN(t[k]) ? '' : t[k]} onChange={(e) => put({ temperature: withTemperature(t, k, e.target.value) })} className="bg-background" aria-invalid={!!empty[`lim-temp-${k}`]} />
                  </FormField>
                ))}
              </div>
            )}
          </div>
          <div className="flex flex-col gap-2 rounded-lg border bg-card p-3">
            <label className="flex items-center justify-between gap-3 text-sm font-medium" htmlFor="lim-budget">
              Budget per run
              <Switch id="lim-budget" checked={!!b} onCheckedChange={(on) => put({ budget: on ? { ceilingUsd: 1, defaultUsd: 0.25 } : undefined })} />
            </label>
            {b && (
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
                <FormField id="lim-budget-default" label="Default (USD)" error={empty['lim-budget-default']}>
                  <Input id="lim-budget-default" type="number" step="0.05" min={0} value={Number.isNaN(b.defaultUsd) ? '' : b.defaultUsd} onChange={(e) => put({ budget: { ...b, defaultUsd: num(e.target.value) } })} className="bg-background" aria-invalid={!!empty['lim-budget-default']} />
                </FormField>
                <FormField id="lim-budget-ceiling" label="Ceiling (USD)" hint="Callers may only lower it." error={empty['lim-budget-ceiling']}>
                  <Input id="lim-budget-ceiling" type="number" step="0.05" min={0} value={Number.isNaN(b.ceilingUsd) ? '' : b.ceilingUsd} onChange={(e) => put({ budget: { ...b, ceilingUsd: num(e.target.value) } })} className="bg-background" aria-invalid={!!empty['lim-budget-ceiling']} />
                </FormField>
              </div>
            )}
          </div>
        </div>
        <FormField id="lim-kb" label="Knowledge callers may choose from" hint="The agent's own knowledge is always allowed.">
          {/* The agent's own bases stay allowed: followLimits adds them back whatever is removed here. */}
          <EntityPicker source={knowledgeBaseOptions} value={l.allowedKnowledgeBaseIds} onChange={(ids) => put({ allowedKnowledgeBaseIds: [...new Set([...collections, ...ids])] })} addLabel="Allow knowledge bases" searchPlaceholder="Search knowledge bases…" emptyText="No knowledge base matches." icon={BookOpen} testId="agent-limits-knowledge-picker" />
        </FormField>
        <FormField id="lim-tools" label="Tools callers may switch off" hint="Callers never add a tool.">
          {granted.length === 0 ? (
            <p className="text-sm text-muted-foreground">No tools granted.</p>
          ) : (
            <div className="flex flex-wrap gap-x-4 gap-y-2">
              {granted.map((x) => (
                <label key={x.id} className="flex items-center gap-2 text-sm">
                  <Checkbox checked={l.switchableToolIds.includes(x.id)} onCheckedChange={(v) => put({ switchableToolIds: toggle(l.switchableToolIds, x.id, v === true) })} aria-label={`Callers may switch off ${x.name}`} />
                  <code className="font-mono text-xs">{x.name}</code>
                </label>
              ))}
            </div>
          )}
        </FormField>
        <div className="flex items-start justify-between gap-4 rounded-lg border bg-card p-3">
          <div>
            <label htmlFor="lim-instr" className="text-sm font-medium">
              Callers may add instructions
            </label>
            <p className="text-xs text-muted-foreground">Added after the agent's instructions; never replaces them.</p>
          </div>
          <Switch id="lim-instr" checked={l.callersMayAddInstructions} onCheckedChange={(v) => put({ callersMayAddInstructions: v })} />
        </div>
        <FormField id="lim-public" label="A public widget key may" hint="Model, temperature and instructions are never open to a public key.">
          <div className="flex flex-wrap gap-x-4 gap-y-2">
            {(Object.keys(PUBLIC_KEY) as AgentPublicKeyOverride[]).map((k) => (
              <label key={k} className="flex items-center gap-2 text-sm">
                <Checkbox checked={l.publicKeyMay.includes(k)} onCheckedChange={(v) => put({ publicKeyMay: toggle(l.publicKeyMay, k, v === true) })} aria-label={`Public key may ${PUBLIC_KEY[k].toLowerCase()}`} />
                {PUBLIC_KEY[k]}
              </label>
            ))}
          </div>
        </FormField>
      </div>
    </SettingsSection>
    </div>
  );
}

/** Rail card: the agent's newest chats and runs, from agents-service. */
export function RecentRunsCard({ runs, loading }: { runs?: AgentRun[]; loading: boolean }) {
  return (
    <Card className="gap-3" data-testid="recent-runs-card">
      <CardHeader className="px-4">
        <CardTitle className="text-sm">Recent runs</CardTitle>
      </CardHeader>
      <CardContent className="px-4">
        {loading ? (
          <p className="text-sm text-muted-foreground">Loading…</p>
        ) : !runs?.length ? (
          <p className="text-sm text-muted-foreground">No runs yet. Chats with the agent and runs of its workflow appear here.</p>
        ) : (
          <ol className="flex flex-col gap-2 text-sm">
            {runs.map((r) => (
              <li key={r.threadId} className="flex flex-col">
                <span className="truncate font-medium">{r.title || (r.kind === 'chat' ? 'Chat' : 'Workflow run')}</span>
                <span className="text-xs text-muted-foreground">
                  {r.kind === 'chat' ? 'Chat' : 'Run'} · {r.status}
                  {r.version !== undefined && ` · v${r.version}`} · {relativeTime(r.startedAt)}
                </span>
              </li>
            ))}
          </ol>
        )}
      </CardContent>
    </Card>
  );
}

/** Rail card: where the agent runs, and which agent version each workflow is pinned to. */
export function UsedInCard({ agent }: { agent: Agent }) {
  // Its own one-step workflow publishes with the agent, so it is never behind.
  const behind = agent.usedIn.filter((u) => !u.own && u.pinnedVersion < agent.version);
  return (
    <Card className="gap-3" data-testid="used-in-card">
      <CardHeader className="px-4">
        <CardTitle className="text-sm">Used in workflows</CardTitle>
      </CardHeader>
      <CardContent className="flex flex-col gap-3 px-4">
        {agent.usedIn.length === 0 ? (
          <p className="text-sm text-muted-foreground">Not in any workflow yet. Add it to a workflow's agent step on the canvas, or deploy it to a channel.</p>
        ) : (
          <ul className="flex flex-col gap-2">
            {agent.usedIn.map((u) => (
              <li key={u.workflowId}>
                <Link href={`/build/workflows/${u.workflowId}`} className="group flex items-center justify-between gap-2 rounded-md border px-2.5 py-2 text-sm hover:bg-muted/40">
                  <span className="min-w-0">
                    <span className="block truncate font-medium">{u.workflowName}</span>
                    <span className="flex items-center gap-2 text-xs text-muted-foreground">
                      <LiveBadge status={u.status} /> uses v{u.pinnedVersion}
                    </span>
                  </span>
                  <ArrowUpRight className="size-4 shrink-0 text-muted-foreground group-hover:text-foreground" />
                </Link>
              </li>
            ))}
          </ul>
        )}
        {behind.length > 0 && (
          <p className="rounded-md bg-warning/10 px-2.5 py-2 text-xs text-warning-text">
            v{agent.version} reaches production when {behind.length === 1 ? behind[0].workflowName : `${behind.length} workflows`} {behind.length === 1 ? 'is' : 'are'} republished.
          </p>
        )}
      </CardContent>
    </Card>
  );
}
