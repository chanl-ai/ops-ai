'use client';

import * as React from 'react';
import { Eye, Plus, ShieldCheck, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { RebuildNotice } from '@/app/data/sources/_parts/rebuild-notice';
import { ModelSelect, modelHint } from '@/components/agents/model-select';
import { RULE_FIELDS, RULE_PLACEHOLDER } from '@/components/knowledge/knowledge-meta';
import { PageSaveActions } from '@/components/shared/page-save-actions';
import { MetadataMappingEditor } from '@/components/sources/metadata-mapping-editor';
import { PRESET_LABEL } from '@/components/sources/ingest-meta';
import { LeftOutTexts } from '@/components/sources/left-out-texts';
import { SchedulePicker } from '@/components/sources/schedule-picker';
import { SettingsPreviewSheet } from '@/components/sources/settings-preview-sheet';
import { changedValues, startSites, valueErrors } from '@/components/sources/source-values';
import { SourceValuesForm } from '@/components/sources/source-values-form';
import { TrustSettings } from '@/components/sources/trust-settings';
import { DangerZone } from '@/components/shared/danger-zone';
import { FieldRow } from '@/components/shared/field-row';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { SettingsNavLayout } from '@/components/shared/setting/settings-nav-layout';
import { SettingsSection } from '@/components/shared/settings-section';
import { NumberBox } from '@/components/shared/number-box';
import { TagInput } from '@/components/shared/tag-input';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { heldShare } from '@/components/shared/typed-share';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { useAiEstimate, useDecideAiSteps, useSourceKinds, useUpdateSource } from '@/hooks/knowledge-queries';
import { useModelAliases } from '@/hooks/queries';
import { useLeaveGuard } from '@/hooks/use-leave-guard';
import { count, dateTime, plural, relativeTime } from '@/lib/format';
import { SYNC_RULES, setBy, TABLE_ROWS } from '@/lib/knowledge-words';
import type { CleaningSettings, OcrMode, Rule, Sensitivity, SettingsTried, SourceDetail, SourcePatch, SyncRun } from '@/lib/types/knowledge';
import type { IngestSettings, IngestStrategy } from '@/lib/types/knowledge-ingest';

type Draft = Required<Pick<SourcePatch, 'name' | 'collection' | 'sensitivity' | 'tags' | 'parsing' | 'cleaning' | 'ingest' | 'rules' | 'metadataMapping' | 'schedule' | 'aiCeiling' | 'trust'>> & { values: Record<string, unknown> };

const valuesOf = (src: SourceDetail): Record<string, unknown> => ('values' in src.config ? (src.config.values ?? {}) : {});
const pick = (src: SourceDetail): Draft => ({
  name: src.name,
  collection: src.collection,
  sensitivity: src.sensitivity,
  tags: src.tags,
  parsing: src.parsing,
  cleaning: src.cleaning,
  ingest: src.ingest,
  rules: src.rules,
  metadataMapping: src.metadataMapping,
  schedule: src.schedule,
  aiCeiling: src.aiCeiling,
  trust: src.trust,
  values: valuesOf(src),
});
const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
/** The website inputs a source's Settings edits: where it starts, its limits, its patterns and its pace. */
const RULE_INPUTS = ['start', 'follow_links', 'depth', 'max_pages', 'include', 'exclude', 'rate'];
const MIN_SIZE = 100;
const MAX_SIZE = 2000;
const MIN_SPEND = 0.1;
const MAX_SPEND = 500;

const OCR: Record<OcrMode, string> = { off: 'Off', auto: 'Auto', always: 'Always' };
const AI_STEPS: { value: IngestStrategy; label: string }[] = [
  { value: 'ai_clean', label: 'AI cleaning' },
  { value: 'faq', label: 'likely questions' },
  { value: 'faq_pairs', label: 'FAQ drafts' },
  { value: 'card', label: 'document cards' },
];

const SPLITTERS: { value: IngestStrategy; label: string; hint: string }[] = [
  { value: 'structure', label: 'At headings', hint: 'Sections split at headings; a long one splits at sentences.' },
  { value: 'fixed', label: 'Fixed size', hint: 'Equal windows of tokens with overlap, ignoring headings.' },
];

/** The sync rules in force on a source, each with its value in words and the base that set it. */
function rulesInForce(rules: SourceDetail['syncRules']) {
  const { changes, removedAtSource, notifyOnFailure, staleAfterDays } = rules;
  return [
    { label: SYNC_RULES.changes.label, value: SYNC_RULES.changes.values[changes.value === 'review' ? 'review' : 'apply'], by: setBy(changes) },
    { label: SYNC_RULES.removedAtSource.label, value: SYNC_RULES.removedAtSource.values[removedAtSource.value === 'keep' ? 'keep' : 'remove'], by: setBy(removedAtSource) },
    { label: SYNC_RULES.notifyOnFailure.label, value: notifyOnFailure.value ? 'On' : 'Off', by: setBy(notifyOnFailure) },
    { label: SYNC_RULES.staleAfterDays.label, value: plural(Number(staleAfterDays.value), 'day'), by: setBy(staleAfterDays) },
  ];
}

/** What the backend refuses in a split, said before the save is sent. */
function splitError(i: IngestSettings) {
  if (!Number.isInteger(i.size) || i.size < MIN_SIZE || i.size > MAX_SIZE) return { size: `Chunk size is ${MIN_SIZE} to ${count(MAX_SIZE)} tokens.` };
  if (!Number.isInteger(i.overlap) || i.overlap < 0 || i.overlap >= i.size) return { overlap: 'Overlap is zero or more and smaller than the chunk size.' };
  if (i.strategies.includes('parent_child') && !(i.childSize > 0 && i.childSize < i.size)) return { childSize: 'Child chunks are smaller than the chunk size.' };
  return {};
}

/** Beside a setting that a preview tries and that is not saved yet. */
const CHANGED = <Badge variant="secondary">Changed</Badge>;

function SwitchRow({ id, label, hint, checked, changed, onChange, children }: { id: string; label: string; hint: string; checked: boolean; changed?: boolean; onChange: (v: boolean) => void; children?: React.ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0">
        <div className="flex flex-wrap items-center gap-2">
          <label htmlFor={id} className="text-sm font-medium">
            {label}
          </label>
          {changed && CHANGED}
        </div>
        <p className="text-xs text-muted-foreground">{hint}</p>
        {children}
      </div>
      <Switch id={id} checked={checked} onCheckedChange={onChange} />
    </div>
  );
}

/**
 * A source's settings as kb-service stores and applies them: reading, cleaning, splitting, likely questions and FAQ
 * drafts with their cost estimate and approval, rules, metadata and schedule. Saving sends only what changed; a change
 * to how items are read, cleaned or split rebuilds them in the background, shown with a link to Sync history.
 */
export function SourceSettingsTab({ source, onDelete }: { source: SourceDetail; onDelete: () => void }) {
  const update = useUpdateSource(source.id);
  const decide = useDecideAiSteps(source.id);
  const kinds = useSourceKinds(source.type === 'tool');
  const saved = React.useMemo(() => pick(source), [source]);
  // Only what the person changed is held; everything else reads from the saved source, so an approval or a save made
  // elsewhere shows at once and is never sent back stale.
  const [edits, setEdits] = React.useState<Partial<Draft>>({});
  const d: Draft = React.useMemo(() => ({ ...saved, ...edits, ingest: { ...(edits.ingest ?? saved.ingest), approval: saved.ingest.approval } }), [saved, edits]);
  const [rebuild, setRebuild] = React.useState<SyncRun | null>(null);
  const [previewing, setPreviewing] = React.useState(false);
  // Opened from Clean with AI, the preview asks the model at once.
  const [asking, setAsking] = React.useState(false);
  React.useEffect(() => {
    setEdits({});
    setRebuild(null);
    setPreviewing(false);
  }, [source.id]);

  const cfg = 'plugin' in source.config ? source.config : null;
  const kind = cfg ? kinds.data?.find((k) => k.plugin === cfg.plugin && k.source === cfg.source) : undefined;
  const ruleInputs = Object.fromEntries(Object.entries(kind?.inputs ?? {}).filter(([n]) => RULE_INPUTS.includes(n)));
  const web = source.kind === 'web';
  const savedAi = AI_STEPS.some((s) => saved.ingest.strategies.includes(s.value));
  const draftAi = AI_STEPS.some((s) => d.ingest.strategies.includes(s.value));
  const estimate = useAiEstimate(source.id, savedAi);
  const models = useModelAliases(draftAi);
  const approval = source.ingest.approval;

  const changed = (Object.keys(edits) as (keyof Draft)[]).filter((k) => !same(d[k], saved[k]));
  const dirty = changed.length > 0;
  const nameError = d.name.trim().length < 2 || d.name.trim().length > 80 ? 'Name it in 2 to 80 characters.' : undefined;
  const sizeErrors: Record<string, string | undefined> = splitError(d.ingest);
  const valuesErrors = Object.keys(ruleInputs).length ? valueErrors(ruleInputs, d.values) : {};
  const spendError = d.aiCeiling >= MIN_SPEND && d.aiCeiling <= MAX_SPEND ? undefined : `The limit is ${MIN_SPEND} to ${MAX_SPEND}.`;
  const trustError = d.trust.rules.some((r) => !r.value.trim()) ? 'Fill in each exception or remove its row.' : undefined;
  const invalid = !!nameError || !!trustError || !!spendError || Object.values(sizeErrors).some(Boolean) || Object.keys(valuesErrors).length > 0;

  // A page is known by its address, so a new site brings every page in as a new document.
  const newSite = 'start' in ruleInputs && !valuesErrors.start && !same(startSites(d.values.start), startSites(saved.values.start));

  useLeaveGuard(dirty);

  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setEdits((x) => ({ ...x, [k]: v }));
  const setIngest = (p: Partial<IngestSettings>) => set('ingest', { ...d.ingest, ...p });
  const setCleaning = (p: Partial<CleaningSettings>) => set('cleaning', { ...d.cleaning, ...p });
  const has = (s: IngestStrategy) => d.ingest.strategies.includes(s);
  const toggle = (s: IngestStrategy, on: boolean) => setIngest({ strategies: on ? [...d.ingest.strategies.filter((x) => x !== s), s] : d.ingest.strategies.filter((x) => x !== s) });
  const splitter = SPLITTERS.find((x) => has(x.value))?.value;
  const setSplitter = (s: IngestStrategy) =>
    setIngest({ strategies: [s, ...d.ingest.strategies.filter((x) => !SPLITTERS.some((p) => p.value === x) && !(s === 'fixed' && x === 'parent_child'))] });
  const setRule = (i: number, p: Partial<Rule>) => set('rules', d.rules.map((r, j) => (j === i ? { ...r, ...p } : r)));

  const save = async () => {
    if (invalid) return;
    // Only what changed is sent; the service merges each part key by key and validates the whole.
    const patch = Object.fromEntries(changed.map((k) => [k, d[k]])) as SourcePatch;
    if (patch.values) {
      // A cleared pattern row is not a pattern: it is dropped, and a save of blank rows alone sends no values.
      const values = changedValues(d.values, saved.values);
      if (values) patch.values = values;
      else delete patch.values;
    }
    // Blank rows were the only edit: nothing to send, and the form goes back to what is saved.
    if (!Object.keys(patch).length) return setEdits({});
    // The approval is the knowledge owner's, on its own route; a save never sends it.
    if (patch.ingest) patch.ingest = { ...d.ingest, approval: undefined } as unknown as IngestSettings;
    try {
      const out = await update.mutateAsync(patch);
      setRebuild(out.rebuild ?? null);
      setEdits({});
      toast.success('Settings saved');
    } catch (e) {
      toast.error('Couldn’t save settings', { description: (e as Error).message });
    }
  };
  // Enter in a field saves, as on every settings form; nothing is sent while the page is unchanged, invalid or saving.
  const submit = (e: React.FormEvent) => {
    e.preventDefault();
    if (dirty && !invalid && !update.isPending) void save();
  };
  const discard = () => {
    const before = edits;
    setEdits({});
    toast('Changes discarded', { action: { label: 'Undo', onClick: () => setEdits(before) } });
  };
  const decideSteps = (decision: 'approve' | 'revoke') =>
    decide.mutate(decision, {
      onSuccess: () => toast.success(decision === 'approve' ? 'AI steps approved' : 'Approval taken back', { description: decision === 'approve' ? 'The chunks are rebuilt with them in the background.' : 'Syncs run without them until they are approved again.' }),
      onError: (e) => toast.error('Couldn’t record the decision', { description: e.message }),
    });
  // Chunks and the AI steps are stored together, so a change is told apart by the keys and steps each group draws.
  const aiPart = ({ strategies, model, questionsPerSection }: IngestSettings) => [AI_STEPS.map((s) => strategies.includes(s.value)), model, questionsPerSection];
  const splitPart = ({ strategies, size, overlap, childSize }: IngestSettings) => [strategies.filter((s) => !AI_STEPS.some((a) => a.value === s)).sort(), size, overlap, childSize];
  // What a preview can show: how the text is cleaned and split. Which copy of a duplicate is searched changes neither.
  const cleaned = (k: 'furniture' | 'mainContent' | 'siteRepeats' | 'leaveOut') => !same(d.cleaning[k], saved.cleaning[k]);
  const stepChanged = (step: IngestStrategy) => has(step) !== saved.ingest.strategies.includes(step);
  const sized = (k: 'size' | 'overlap' | 'childSize') => d.ingest[k] !== saved.ingest[k];
  const splits = !same(splitPart(d.ingest), splitPart(saved.ingest));
  const cleans = cleaned('furniture') || cleaned('mainContent') || cleaned('siteRepeats') || cleaned('leaveOut');
  const { approval: _saved, ...split } = d.ingest;
  // AI cleaning is tried with the model on the page, so its settings go along whenever it is on.
  const aiCleans = has('ai_clean');
  const tried = { ...(cleans && { cleaning: d.cleaning }), ...((splits || aiCleans || stepChanged('ai_clean')) && { ingest: split }) } as SettingsTried;
  const edited = (...keys: (keyof Draft)[]) => keys.some((k) => changed.includes(k));
  const groups = [
    { id: 'settings-source', title: 'Source', unsaved: edited('name', 'collection', 'sensitivity', 'tags'), invalid: !!nameError },
    { id: 'settings-rules', title: 'Rules and metadata', unsaved: edited('rules', 'metadataMapping', 'values'), invalid: Object.keys(valuesErrors).length > 0 },
    { id: 'settings-schedule', title: 'Schedule', unsaved: edited('schedule') },
    { id: 'settings-trust', title: 'Trust', unsaved: edited('trust'), invalid: !!trustError },
    { id: 'settings-cleaning', title: 'Cleaning', unsaved: edited('cleaning') },
    { id: 'settings-questions', title: 'AI steps', unsaved: edited('aiCeiling') || !same(aiPart(d.ingest), aiPart(saved.ingest)), invalid: !!spendError },
    { id: 'settings-reading', title: 'Reading', unsaved: edited('parsing') },
    { id: 'settings-splitting', title: 'Splitting', unsaved: splits, invalid: Object.values(sizeErrors).some(Boolean) },
    { id: 'settings-base-rules', title: 'Rules from its bases' },
  ];
  // Named from the saved settings: the approval covers what is saved, not unsaved edits.
  const aiSteps = AI_STEPS.filter((s) => saved.ingest.strategies.includes(s.value)).map((s) => s.label);
  const aiStepNames = aiSteps.length ? new Intl.ListFormat('en', { type: 'conjunction' }).format(aiSteps).replace(/^./, (c) => c.toUpperCase()) : 'AI steps';
  const baseRules = rulesInForce(source.syncRules);
  // One name for all of them is said once, under the list.
  const oneSetter = baseRules.every((r) => r.by === baseRules[0].by) ? baseRules[0].by : null;
  const found = source.rebuild?.status === 'queued' || source.rebuild?.status === 'running' ? source.rebuild : null;

  return (
    <div className="flex min-w-0 flex-col gap-4">
      {rebuild ? (
        <RebuildNotice key={rebuild.id} started={rebuild} itemCount={source.itemCount} onDismiss={() => setRebuild(null)} />
      ) : (
        found && <RebuildNotice key={found.id} started={found} itemCount={source.itemCount} />
      )}

      <SettingsNavLayout groups={groups}>
        <form id="source-settings-form" className="flex flex-col gap-4" data-testid="source-settings" onSubmit={submit}>
          <SettingsSection id="settings-source" title="Source">
            <div className="grid gap-4 sm:grid-cols-2">
              <FormField id="set-name" label="Name" error={nameError}>
                <Input id="set-name" className="bg-background" value={d.name} onChange={(e) => set('name', e.target.value)} aria-invalid={!!nameError} />
              </FormField>
              <FormField id="set-collection" label="Collection" hint="The department boundary a knowledge base can be limited to.">
                <Input id="set-collection" className="bg-background" value={d.collection} onChange={(e) => set('collection', e.target.value)} placeholder="e.g. Lending" />
              </FormField>
              <FormField id="set-sens" label="Sensitivity">
                <Select value={d.sensitivity} onValueChange={(v) => set('sensitivity', v as Sensitivity)}>
                  <SelectTrigger id="set-sens" className="w-full bg-background">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="internal">Internal</SelectItem>
                    <SelectItem value="confidential">Confidential</SelectItem>
                    <SelectItem value="restricted">Restricted</SelectItem>
                  </SelectContent>
                </Select>
              </FormField>
              <FormField id="set-tags" label="Tags on every item" optional>
                <TagInput id="set-tags" value={d.tags} onChange={(v) => set('tags', v)} placeholder="e.g. policy" />
              </FormField>
            </div>
            {/* A website's Rules hold its addresses. */}
            {!web && <FieldRow label="Takes in" value={source.scopeSummary} />}
          </SettingsSection>

          <SettingsSection id="settings-rules" title="Rules and metadata" description={web ? 'Which pages a sync takes in. Changing them updates the next sync.' : 'Any include rule admits an item; exclude rules win.'}>
            {Object.keys(ruleInputs).length > 0 ? (
              <div className="flex flex-col gap-4">
                {newSite && (
                  <Alert data-testid="new-site-warning">
                    <AlertTitle>Every page comes in as a new document</AlertTitle>
                    <AlertDescription>Old pages are removed or flagged, with their confirmed marks, owners and versions.</AlertDescription>
                  </Alert>
                )}
                <SourceValuesForm idPrefix="set-web" inputs={ruleInputs} values={d.values} onChange={(v) => set('values', v)} errors={valuesErrors} />
              </div>
            ) : (
              <div className="flex flex-col gap-2">
                {d.rules.length === 0 && <p className="text-sm text-muted-foreground">No rules. Every item in scope is indexed.</p>}
                {d.rules.map((r, i) => (
                  <div key={r.id} className="flex flex-wrap items-center gap-2">
                    <Select value={r.kind} onValueChange={(v) => setRule(i, { kind: v as Rule['kind'] })}>
                      <SelectTrigger className="h-8 w-28 bg-background" aria-label="Include or exclude">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        <SelectItem value="include">Include</SelectItem>
                        <SelectItem value="exclude">Exclude</SelectItem>
                      </SelectContent>
                    </Select>
                    <Select value={r.field} onValueChange={(v) => setRule(i, { field: v as Rule['field'] })}>
                      <SelectTrigger className="h-8 w-40 bg-background" aria-label="Field">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {RULE_FIELDS.map((f) => (
                          <SelectItem key={f.value} value={f.value}>
                            {f.label}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <Input className="h-8 min-w-36 flex-1 bg-background font-mono text-xs" value={r.value} aria-label="Value" placeholder={RULE_PLACEHOLDER[r.field]} onChange={(e) => setRule(i, { value: e.target.value })} />
                    <Button type="button" variant="ghost" size="icon" className="size-8" onClick={() => set('rules', d.rules.filter((_, j) => j !== i))} aria-label="Remove rule">
                      <Trash2 className="size-3.5" />
                    </Button>
                  </div>
                ))}
                <Button type="button" variant="outline" size="sm" className="w-fit" onClick={() => set('rules', [...d.rules, { id: `r${Date.now()}`, kind: 'exclude', field: 'path', value: '' }])}>
                  <Plus className="size-3.5" /> Add rule
                </Button>
              </div>
            )}
            <div className="flex flex-col gap-2 pt-4">
              <span className="text-sm font-medium">Metadata</span>
              <MetadataMappingEditor value={d.metadataMapping} onChange={(v) => set('metadataMapping', v)} required={source.requiredMetadata} fields={source.type === 'tool' && !web} />
            </div>
          </SettingsSection>

          <SettingsSection id="settings-schedule" title="Schedule" description="Unchanged items cost no model calls.">
            <SchedulePicker id="set-schedule" value={d.schedule} onChange={(v) => set('schedule', v)} />
            <p className="pt-2 text-xs text-muted-foreground">
              {source.status === 'paused' ? 'Paused: scheduled syncs are skipped.' : source.nextSyncAt ? `Next sync ${relativeTime(source.nextSyncAt)} · ${dateTime(source.nextSyncAt)}` : 'Syncs only when someone presses Sync now.'}
            </p>
          </SettingsSection>

          <SettingsSection id="settings-trust" title="Trust" description="Applies to the next question; nothing is rebuilt.">
            <TrustSettings value={d.trust} error={trustError} onChange={(trust) => set('trust', trust)} />
          </SettingsSection>

          <SettingsSection id="settings-cleaning" title="Cleaning" description="What is left out of search and answers.">
            <div className="flex flex-col gap-4">
              <SwitchRow id="set-furniture" label="Remove page furniture" hint="Menus, footers, cookie banners and other blocks the reading marked." checked={d.cleaning.furniture} changed={cleaned('furniture')} onChange={(v) => setCleaning({ furniture: v })} />
              <SwitchRow id="set-main" label="Main content only" hint="Keeps the page’s main article when it has one." checked={d.cleaning.mainContent} changed={cleaned('mainContent')} onChange={(v) => setCleaning({ mainContent: v })} />
              {web && <SwitchRow id="set-repeats" label="Lines repeated across the site" hint="Drops a line found on more than half of this source’s pages." checked={d.cleaning.siteRepeats} changed={cleaned('siteRepeats')} onChange={(v) => setCleaning({ siteRepeats: v })} />}
              <FormField id="set-dupes" label="Duplicates" hint="An item with the same cleaned text as another in a knowledge base this source feeds.">
                <Select value={d.cleaning.duplicates} onValueChange={(v) => setCleaning({ duplicates: v as CleaningSettings['duplicates'] })}>
                  <SelectTrigger id="set-dupes" className="w-64 bg-background">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value="flag">Flag both, search the newer</SelectItem>
                    <SelectItem value="skip">Skip the new copy</SelectItem>
                  </SelectContent>
                </Select>
              </FormField>
              <LeftOutTexts value={d.cleaning.leaveOut} changed={cleaned('leaveOut') && CHANGED} onChange={(leaveOut) => setCleaning({ leaveOut })} />
            </div>
          </SettingsSection>

          <SettingsSection id="settings-questions" title="AI steps" description="They run at each sync, for what changed only.">
            <div className="flex flex-col gap-4">
              <SwitchRow
                id="set-ai-clean"
                label="Clean with AI"
                hint="Leaves out made-up people, chats and scores shown in pictures of a screen."
                checked={aiCleans}
                changed={stepChanged('ai_clean')}
                onChange={(v) => toggle('ai_clean', v)}
              >
                {aiCleans && (
                  <Button type="button" variant="outline" size="sm" className="mt-2" disabled={Object.values(sizeErrors).some(Boolean)} onClick={() => { setAsking(true); setPreviewing(true); }} data-testid="preview-ai-clean">
                    <Eye className="size-3.5" /> Try it
                  </Button>
                )}
              </SwitchRow>
              <SwitchRow id="set-faq" label="Likely questions" hint="Writes questions each chunk answers, so more searches find it." checked={has('faq')} onChange={(v) => toggle('faq', v)}>
                {has('faq') && (
                  <div className="mt-2 flex items-center gap-2 text-sm">
                    <Select value={String(d.ingest.questionsPerSection)} onValueChange={(v) => setIngest({ questionsPerSection: Number(v) })}>
                      <SelectTrigger className="h-8 w-20 bg-background" aria-label="Questions per chunk">
                        <SelectValue />
                      </SelectTrigger>
                      <SelectContent>
                        {[1, 2, 3, 4, 5].map((n) => (
                          <SelectItem key={n} value={String(n)}>
                            {n}
                          </SelectItem>
                        ))}
                      </SelectContent>
                    </Select>
                    <span className="text-muted-foreground">a chunk</span>
                  </div>
                )}
              </SwitchRow>
              <SwitchRow id="set-faq-pairs" label="FAQ drafts" hint="Drafts questions with answers. Each waits in Changes for a person to approve." checked={has('faq_pairs')} onChange={(v) => toggle('faq_pairs', v)} />
              <SwitchRow id="set-card" label="Document cards" hint="Writes a summary of each document with its author, date and claims. One model call per document." checked={has('card')} onChange={(v) => toggle('card', v)} />

              {draftAi && (
                <div className="grid gap-4 sm:grid-cols-2">
                  <FormField id="set-ai-model" label="Model" hint={modelHint(models.data ?? [], d.ingest.model, aiCleans ? 'Some small models take out real facts, so try Clean with AI first.' : undefined)}>
                    <ModelSelect id="set-ai-model" className="bg-background" value={d.ingest.model} onValueChange={(model) => setIngest({ model })} aliases={models.data ?? []} />
                  </FormField>
                  <FormField id="set-ai-limit" label="Spending limit per run" hint="In the price table’s currency. A run that reaches it goes on without AI steps." error={spendError}>
                    <NumberBox id="set-ai-limit" className="w-32 bg-background tabular-nums" inputMode="decimal" value={d.aiCeiling} held={heldShare} aria-invalid={!!spendError} onChange={(aiCeiling) => set('aiCeiling', aiCeiling)} />
                  </FormField>
                </div>
              )}

              {savedAi && (
                <div className="flex flex-col gap-1 text-sm" data-testid="ai-estimate">
                  <span className="font-medium">Cost estimate</span>
                  {estimate.isPending ? (
                    <p className="text-muted-foreground">Estimating…</p>
                  ) : estimate.isError ? (
                    <p className="text-destructive-text">Couldn’t estimate: {estimate.error.message}</p>
                  ) : (
                    <>
                      <p>About {plural(estimate.data.calls, 'model call')} for the whole source</p>
                      <details className="text-xs text-muted-foreground" data-testid="ai-estimate-details">
                        <summary className="w-fit cursor-pointer">How it is counted</summary>
                        <FieldRow label="Sample" value={`${count(estimate.data.sampledItems)} of ${plural(estimate.data.totalItems, 'item')}`} />
                        <FieldRow label="Tokens" value={`${count(estimate.data.inputTokens)} in · ${count(estimate.data.outputTokens.low)} to ${count(estimate.data.outputTokens.high)} out`} />
                        <FieldRow label="Model" value={estimate.data.model} />
                        <p className="pt-2">{estimate.data.basis}</p>
                      </details>
                    </>
                  )}
                  {dirty && changed.includes('ingest') && <p className="text-xs text-muted-foreground">The estimate is for the saved settings; save to see the new one.</p>}
                </div>
              )}

              {approval.status === 'pending' ? (
                <Alert data-testid="ai-approval">
                  <ShieldCheck className="size-4" />
                  <AlertTitle>Approve AI steps</AlertTitle>
                  <AlertDescription className="flex flex-col items-start gap-2">
                    <p>{aiStepNames} call a model at each sync. The knowledge owner approves them once, with this estimate in view. Until then syncs run without them.</p>
                    <LoadingButton type="button" size="sm" isLoading={decide.isPending} onClick={() => decideSteps('approve')} data-testid="approve-ai-steps">
                      Approve AI steps
                    </LoadingButton>
                  </AlertDescription>
                </Alert>
              ) : approval.status === 'approved' ? (
                <div className="flex flex-wrap items-center justify-between gap-2 text-sm text-muted-foreground">
                  <span>
                    Approved{approval.decidedBy ? ` by ${approval.decidedBy}` : ''}
                    {approval.decidedAt ? ` · ${dateTime(approval.decidedAt)}` : ''}
                  </span>
                  <LoadingButton type="button" size="sm" variant="ghost" isLoading={decide.isPending} onClick={() => decideSteps('revoke')}>
                    Take approval back
                  </LoadingButton>
                </div>
              ) : null}
            </div>
          </SettingsSection>

          <SettingsSection id="settings-reading" title="Reading">
            <FormField id="set-ocr" label="OCR" hint="Auto reads scanned pages and the picture parts of mixed pages. Changing it reads every file again.">
              <Select value={d.parsing.ocr} onValueChange={(v) => set('parsing', { ...d.parsing, ocr: v as OcrMode })}>
                <SelectTrigger id="set-ocr" className="w-40 bg-background">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(Object.keys(OCR) as OcrMode[]).map((o) => (
                    <SelectItem key={o} value={o}>
                      {OCR[o]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </FormField>
          </SettingsSection>

          <SettingsSection id="settings-splitting" title="Splitting" description={`How items become chunks. Preset: ${PRESET_LABEL[saved.ingest.preset] ?? saved.ingest.preset}.`}>
            <div className="flex flex-col gap-4">
              <FormField id="set-split" label="Split" action={(stepChanged('structure') || stepChanged('fixed')) && CHANGED} hint={SPLITTERS.find((x) => x.value === splitter)?.hint}>
                <Select value={splitter} onValueChange={(v) => setSplitter(v as IngestStrategy)}>
                  <SelectTrigger id="set-split" className="w-48 bg-background">
                    <SelectValue placeholder="Choose" />
                  </SelectTrigger>
                  <SelectContent>
                    {SPLITTERS.map((x) => (
                      <SelectItem key={x.value} value={x.value}>
                        {x.label}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </FormField>
              <div className="grid gap-4 sm:grid-cols-2">
                <FormField id="set-size" label="Chunk size (tokens)" action={sized('size') && CHANGED} hint={`${MIN_SIZE} to ${count(MAX_SIZE)}.`} error={sizeErrors.size}>
                  <NumberBox id="set-size" className="w-32 bg-background tabular-nums" value={d.ingest.size} held={heldShare} aria-invalid={!!sizeErrors.size} onChange={(size) => setIngest({ size })} />
                </FormField>
                <FormField id="set-overlap" label="Overlap (tokens)" action={sized('overlap') && CHANGED} hint="Smaller than the chunk size." error={sizeErrors.overlap}>
                  <NumberBox id="set-overlap" className="w-32 bg-background tabular-nums" value={d.ingest.overlap} held={heldShare} aria-invalid={!!sizeErrors.overlap} onChange={(overlap) => setIngest({ overlap })} />
                </FormField>
              </div>
              <SwitchRow id="set-headers" label="Context headers" hint="Each chunk starts with the document title and heading path." checked={has('context_headers')} changed={stepChanged('context_headers')} onChange={(v) => toggle('context_headers', v)} />
              <SwitchRow id="set-table-rows" label={TABLE_ROWS.label} hint={TABLE_ROWS.hint} checked={has('table_rows')} changed={stepChanged('table_rows')} onChange={(v) => toggle('table_rows', v)} />
              {splitter !== 'fixed' && (
                <SwitchRow id="set-parent" label="Parent and child" hint="Small child chunks are searched; a match returns and cites the whole parent chunk." checked={has('parent_child')} changed={stepChanged('parent_child')} onChange={(v) => toggle('parent_child', v)}>
                  {has('parent_child') && (
                    <FormField id="set-child" label="Child size (tokens)" action={sized('childSize') && CHANGED} error={sizeErrors.childSize} className="mt-2">
                      <NumberBox id="set-child" className="w-32 bg-background tabular-nums" value={d.ingest.childSize} held={heldShare} aria-invalid={!!sizeErrors.childSize} onChange={(childSize) => setIngest({ childSize })} />
                    </FormField>
                  )}
                </SwitchRow>
              )}
            </div>
          </SettingsSection>

          <SettingsSection id="settings-base-rules" title="Rules from its bases" description="Set in each knowledge base’s Settings. The strictest applies.">
            <div data-testid="source-sync-rules">
              {source.readers.length === 0 ? (
                <p className="text-sm text-muted-foreground">No knowledge base reads this source yet, so the defaults apply.</p>
              ) : (
                <>
                  {baseRules.map((r) => (
                    <FieldRow key={r.label} wrap label={r.label} value={r.value} note={oneSetter ? undefined : <span className="text-xs text-muted-foreground">{r.by}</span>} />
                  ))}
                  {oneSetter && <p className="pt-2 text-xs text-muted-foreground">{oneSetter}</p>}
                </>
              )}
            </div>
          </SettingsSection>
        </form>

        <DangerZone items={[{ title: 'Delete this source', description: `Removes ${plural(source.itemCount, 'item')}, the sync history and their chunks from every knowledge base that reads it.`, action: 'Delete source', onClick: onDelete, destructive: true }]} />
      </SettingsNavLayout>

      <PageSaveActions
        dirty={dirty}
        saving={update.isPending}
        invalid={invalid}
        form="source-settings-form"
        onDiscard={discard}
        extra={
          (cleans || splits) && (
            <Button type="button" variant="outline" size="sm" disabled={update.isPending || Object.values(sizeErrors).some(Boolean)} onClick={() => { setAsking(false); setPreviewing(true); }} data-testid="preview-source-settings">
              <Eye className="size-3.5" /> Preview
            </Button>
          )
        }
        testId="save-source-settings"
      />
      <SettingsPreviewSheet sourceId={source.id} tried={tried} aiCleaning={aiCleans} asksAtOnce={asking} open={previewing} onOpenChange={setPreviewing} />
    </div>
  );
}
