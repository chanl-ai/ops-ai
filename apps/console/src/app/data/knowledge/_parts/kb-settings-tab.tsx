'use client';

import * as React from 'react';
import Link from 'next/link';
import { zodResolver } from '@hookform/resolvers/zod';
import { Controller, useForm, type Control, type FieldPath } from 'react-hook-form';
import { toast } from 'sonner';
import { z } from 'zod';

import { AlertTriangle } from 'lucide-react';

import { ConditionEditor, conditionsComplete } from '@/components/knowledge/condition-editor';
import { KEYWORD_FLOOR_HINT } from '@/components/knowledge/retrieval-meta';
import { EntityPicker } from '@/components/shared/entity-picker';
import { FormField } from '@/components/shared/form-field';
import { NumberSlider } from '@/components/shared/number-slider';
import { PageSaveActions } from '@/components/shared/page-save-actions';
import { SettingsNavLayout } from '@/components/shared/setting/settings-nav-layout';
import { SettingsField, SettingsSection } from '@/components/shared/settings-section';
import { NumberBox } from '@/components/shared/number-box';
import { TagInput } from '@/components/shared/tag-input';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { heldShare } from '@/components/shared/typed-share';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Switch } from '@/components/ui/switch';
import { Textarea } from '@/components/ui/textarea';
import { useReadKb, useUpdateKb } from '@/hooks/knowledge-queries';
import { heldPersonOptions } from '@/hooks/options-queries';
import { embeddingRefusal } from '@/lib/embedding-refusal';
import { count } from '@/lib/format';
import { GIVES_BACK, SYNC_RULES, TABLE_ROWS } from '@/lib/knowledge-words';
import { DEFAULT_SOURCE_STEPS, DEFAULT_SPLIT_SIZES, splitFieldsOf, stepsOfSplitFields } from '@/lib/split-steps';
import type { KnowledgeBaseDetail, KnowledgeBasePatch, BaseSourceDefaults } from '@/lib/types/knowledge';

const MODES = [
  { value: 'hybrid', label: 'Meaning and keyword', hint: 'Searches both ways and ranks the results together. Keyword only while chunks are being embedded.' },
  { value: 'meaning', label: 'Meaning only', hint: 'Chunks close in meaning to the question.' },
  { value: 'keyword', label: 'Keyword only', hint: 'Chunks that share the question’s words.' },
] as const;
const SPLITS = [
  { value: 'structure', label: 'At headings', hint: 'Sections split at headings; a long one splits at sentences.' },
  { value: 'fixed', label: 'Fixed size', hint: 'Equal windows of tokens with overlap, ignoring headings.' },
] as const;
const MIN_SIZE = 100;
const MAX_SIZE = 2000;
const LIMIT_MAX = 20;
const PER_DOCUMENT_MAX = 5;
const RANK_MAX = 10;
const unit = z.number({ error: 'Between 0 and 1.' }).min(0, 'Between 0 and 1.').max(1, 'Between 0 and 1.');
const whole = (min: number, max: number, message: string) => z.number({ error: message }).int(message).min(min, message).max(max, message);

/** Every section's fields as one form; kb-service checks the same bounds on save (schemas.py `_Section`). */
const schema = z
  .object({
    chunking: z.object({
      split: z.enum(['structure', 'fixed']),
      size: whole(MIN_SIZE, MAX_SIZE, `${MIN_SIZE} to ${count(MAX_SIZE)} tokens.`),
      overlap: z.number().int('A whole number.').min(0, 'Zero or more.'),
      contextHeaders: z.boolean(),
      tableRows: z.boolean(),
      parentChild: z.boolean(),
      childSize: z.number().int('A whole number.').min(1, 'More than zero.'),
      clean: z.boolean(),
    }),
    search: z.object({
      searchMode: z.enum(['hybrid', 'meaning', 'keyword']),
      hybridWeight: unit,
      threshold: unit,
      meaningThreshold: unit,
      chunkLimit: whole(1, LIMIT_MAX, `A whole number from 1 to ${LIMIT_MAX}.`),
      chunksPerDocument: whole(1, PER_DOCUMENT_MAX, `A whole number from 1 to ${PER_DOCUMENT_MAX}.`),
      answerThreshold: unit,
      answerMeaningThreshold: unit,
      rerankThreshold: z.number({ error: `Between 0 and ${RANK_MAX}.` }).min(0, `Between 0 and ${RANK_MAX}.`).max(RANK_MAX, `Between 0 and ${RANK_MAX}.`),
      scopeCollections: z.array(z.string()),
      scopeSourceIds: z.array(z.string()),
      tagsInclude: z.array(z.string()),
      tagsExclude: z.array(z.string()),
      includeUntagged: z.boolean(),
      filters: z.object({
        match: z.enum(['all', 'any']),
        conditions: z.array(z.object({ id: z.string(), key: z.string(), op: z.enum(['is', 'is_not', 'one_of', 'before', 'after', 'exists']), value: z.string().max(500, 'At most 500 characters.') })),
      }),
      rerank: z.boolean(),
      rewrite: z.boolean(),
      rewriteInstructions: z.string().max(1000, 'At most 1,000 characters.'),
      queryModel: z.string(),
    }),
    answer: z.object({
      shape: z.enum(['answer_with_citations', 'chunks']),
      withholdUncited: z.boolean(),
      declineOtherSubjects: z.boolean(),
      noAnswerMessage: z.string().trim().min(1, 'Say what the agent answers when nothing is found.').max(500, 'At most 500 characters.'),
    }),
    sync: z.object({
      changes: z.enum(['apply', 'review']),
      removedAtSource: z.enum(['remove', 'keep']),
      staleAfterDays: whole(1, 3650, 'A whole number of days from 1 to 3,650.'),
      notifyOnFailure: z.boolean(),
      leaveOutOutdated: z.boolean(),
      keepUnansweredQuestions: z.boolean(),
    }),
    access: z.object({
      owner: z.string().min(1, 'Choose the owner.'),
      mcpEnabled: z.boolean(),
      toolName: z.string().regex(/^[a-z][a-z0-9_]{0,63}$/, 'Lowercase letters, digits and underscores, starting with a letter; at most 64.'),
    }),
  })
  .refine((v) => v.chunking.overlap < v.chunking.size, { message: 'Smaller than the chunk size.', path: ['chunking', 'overlap'] })
  .refine((v) => !v.chunking.parentChild || v.chunking.childSize < v.chunking.size, { message: 'Child chunks are smaller than the chunk size.', path: ['chunking', 'childSize'] })
  .refine((v) => conditionsComplete(v.search.filters.conditions), { message: 'Enter a value for each condition, or remove it.', path: ['search', 'filters'] });
type Values = z.infer<typeof schema>;

/** The stored sections as the form's values. */
function valuesOf(kb: KnowledgeBaseDetail): Values {
  const r = kb.retrieval;
  const sd: BaseSourceDefaults = kb.sourceDefaults ?? { strategies: [...DEFAULT_SOURCE_STEPS], ...DEFAULT_SPLIT_SIZES };
  return {
    chunking: { ...splitFieldsOf(sd.strategies), size: sd.size, overlap: sd.overlap, childSize: sd.childSize },
    search: {
      searchMode: MODES.some((m) => m.value === r.searchMode) ? (r.searchMode as Values['search']['searchMode']) : 'hybrid',
      hybridWeight: r.hybridWeight,
      threshold: r.threshold,
      meaningThreshold: r.meaningThreshold ?? 0.38,
      chunkLimit: r.chunkLimit,
      chunksPerDocument: r.chunksPerDocument ?? 3,
      answerThreshold: r.answerThreshold ?? 0.65,
      answerMeaningThreshold: r.answerMeaningThreshold ?? 0.45,
      rerankThreshold: r.rerankThreshold ?? 1,
      scopeCollections: r.scopeCollections ?? [],
      scopeSourceIds: r.scopeSourceIds ?? [],
      tagsInclude: r.tagsInclude ?? [],
      tagsExclude: r.tagsExclude ?? [],
      includeUntagged: r.includeUntagged ?? true,
      filters: { match: r.filters?.match ?? 'all', conditions: (r.filters?.conditions ?? []).map((c) => ({ id: c.id, key: c.key, op: c.op, value: c.value })) },
      rerank: !!r.rerank,
      rewrite: r.rewrite === 'rewrite',
      rewriteInstructions: r.rewriteInstructions ?? '',
      queryModel: r.queryModel ?? '',
    },
    answer: kb.answer ?? { shape: 'answer_with_citations', withholdUncited: true, declineOtherSubjects: true, noAnswerMessage: 'I could not find that in the knowledge base.' },
    sync: kb.sync ?? { changes: 'apply', removedAtSource: 'remove', staleAfterDays: 365, notifyOnFailure: true, leaveOutOutdated: true, keepUnansweredQuestions: true },
    access: { owner: kb.owner ?? '', mcpEnabled: !!kb.access.mcp?.enabled, toolName: kb.access.mcp?.toolName ?? '' },
  };
}

type Sections = Required<Pick<KnowledgeBasePatch, 'sourceDefaults' | 'retrieval' | 'answer' | 'sync' | 'access' | 'owner'>>;

/** The form's values as kb-service stores them, section by section. */
function sectionsOf(v: Values): Sections {
  const { chunking: c, search: s } = v;
  const conditions = s.filters.conditions.map((x) => ({ ...x, value: x.op === 'exists' ? '' : x.value.trim() }));
  return {
    sourceDefaults: { strategies: stepsOfSplitFields(c), size: c.size, overlap: c.overlap, childSize: c.childSize },
    retrieval: { ...s, filters: { ...s.filters, conditions }, rewrite: s.rewrite ? 'rewrite' : 'off', queryModel: s.queryModel.trim() },
    answer: { ...v.answer, noAnswerMessage: v.answer.noAnswerMessage.trim() },
    sync: v.sync,
    access: { mcp: { enabled: v.access.mcpEnabled, toolName: v.access.toolName } },
    owner: v.access.owner,
  };
}

const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);

/** The settings that differ, each on its own: kb-service keeps every key a save leaves out, so nobody else's change goes with it. */
function changesOf(before: Values, after: Values): KnowledgeBasePatch {
  const was = sectionsOf(before);
  const patch: Record<string, unknown> = {};
  for (const [name, now] of Object.entries(sectionsOf(after))) {
    const held = was[name as keyof Sections];
    if (same(held, now)) continue;
    patch[name] = typeof now === 'string' ? now : Object.fromEntries(Object.entries(now).filter(([k, x]) => !same((held as Record<string, unknown>)[k], x)));
  }
  return patch as KnowledgeBasePatch;
}

/** Whether both patches set one setting to two different values. */
function clash(mine: KnowledgeBasePatch, theirs: KnowledgeBasePatch): boolean {
  return Object.entries(mine).some(([name, now]) => {
    const other = (theirs as Record<string, unknown>)[name];
    if (other === undefined) return false;
    if (typeof now === 'string') return !same(now, other);
    return Object.entries(now as object).some(([k, x]) => k in (other as object) && !same((other as Record<string, unknown>)[k], x));
  });
}

/** The groups of the page, each with the form fields it draws, so the list can mark a change or a value to correct. */
const FILTER_FIELDS = ['scopeCollections', 'scopeSourceIds', 'tagsInclude', 'tagsExclude', 'includeUntagged', 'filters'];
const TRUST_FIELDS = ['staleAfterDays', 'leaveOutOutdated', 'keepUnansweredQuestions'];
const GROUPS: { id: string; title: string; holds: (section: string, field: string) => boolean }[] = [
  { id: 'settings-chunks', title: 'Chunks', holds: (s) => s === 'chunking' },
  { id: 'settings-embedding', title: 'Embedding', holds: () => false },
  { id: 'settings-search', title: 'Search', holds: (s, f) => s === 'search' && !FILTER_FIELDS.includes(f) },
  { id: 'settings-filters', title: 'Filters', holds: (s, f) => s === 'search' && FILTER_FIELDS.includes(f) },
  { id: 'settings-answer', title: 'Answer', holds: (s) => s === 'answer' },
  { id: 'settings-sync', title: 'Sync', holds: (s, f) => s === 'sync' && !TRUST_FIELDS.includes(f) },
  { id: 'settings-trust', title: 'Trust and upkeep', holds: (s, f) => s === 'sync' && TRUST_FIELDS.includes(f) },
  { id: 'settings-access', title: 'Access', holds: (s) => s === 'access' },
];

/**
 * Settings: every setting of a knowledge base, in groups listed beside them. Chunks holds the defaults a new source
 * copies; Embedding is the installation's; Search, Filters, Answer and Sync apply to every search and sync of the base; Access names its
 * owner and whether it is offered as an MCP tool. A member sees it read-only (the page's BuilderFieldset). Saving sends
 * only the settings that changed, and is refused when someone else changed one of them since this form was filled.
 */
export function KbSettingsTab({ kb }: { kb: KnowledgeBaseDetail }) {
  const update = useUpdateKb(kb.id);
  const read = useReadKb(kb.id);
  const saved = React.useMemo(() => valuesOf(kb), [kb]);
  const form = useForm<Values>({ resolver: zodResolver(schema), defaultValues: saved, mode: 'onChange' });
  const { control, formState, watch, handleSubmit } = form;
  // What the form was last filled from. The base is read again while it syncs, so `saved` can hold a newer change
  // than the values a person started from; a save compares with these.
  const filled = React.useRef({ id: kb.id, values: saved });
  const fill = (values: Values) => {
    filled.current = { id: kb.id, values };
    form.reset(values);
  };
  React.useEffect(() => {
    if (filled.current.id !== kb.id || !form.formState.isDirty) fill(saved);
  }, [saved]); // eslint-disable-line react-hooks/exhaustive-deps
  const v = watch();
  const err = (path: string) => path.split('.').reduce<unknown>((o, k) => (o as Record<string, unknown> | undefined)?.[k], formState.errors) as { message?: string } | undefined;
  const ownerSource = React.useMemo(() => heldPersonOptions({ value: kb.owner, name: kb.ownerName }), [kb.owner, kb.ownerName]);
  const sources = kb.attached.map((a) => ({ id: a.sourceId, name: a.source.name }));
  const sourceName = (id: string) => sources.find((s) => s.id === id)?.name ?? id;
  const collections = Array.from(new Set([...kb.collections, ...kb.attached.map((a) => a.source.collection).filter((c): c is string => !!c)]));

  // The saved values compared field by field: a field put back to what it was is no longer a change.
  const groups = GROUPS.map(({ id, title, holds }) => {
    const fields = Object.entries(v).flatMap(([section, values]) => Object.keys(values).filter((f) => holds(section, f)).map((f) => [section, f] as const));
    const saves = (from: Values, [section, f]: readonly [string, string]) => (from as unknown as Record<string, Record<string, unknown>>)[section][f];
    return { id, title, unsaved: formState.isDirty && fields.some((f) => !same(saves(v, f), saves(filled.current.values, f))), invalid: fields.some(([section, f]) => !!err(`${section}.${f}`)) };
  });

  const save = handleSubmit(async (values) => {
    const mine = changesOf(filled.current.values, values);
    try {
      const latest = valuesOf(await read.mutateAsync());
      if (clash(mine, changesOf(filled.current.values, latest))) {
        toast.error('Someone else changed the same setting', {
          description: 'Nothing was saved. Load their settings, then make your change again.',
          action: { label: 'Load theirs', onClick: () => fill(latest) },
        });
        return;
      }
      await update.mutateAsync(mine);
      fill(valuesOf(await read.mutateAsync()));
      toast.success('Settings saved', { description: 'They apply to the next search and sync of this knowledge base.' });
    } catch (e) {
      toast.error('Couldn’t save the settings', { description: (e as Error).message });
    }
  });

  return (
    <form className="flex flex-col gap-4" data-testid="kb-settings" onSubmit={(e) => void save(e)}>
      <SettingsNavLayout groups={groups}>
        <SettingsSection id="settings-chunks" title="Chunks" description="Defaults for each new source of this base. A source keeps its own copy, changed on its Settings; changing these never re-splits a source.">
          <div className="flex flex-col gap-5">
            <FormField id="set-split" label="Split" hint={SPLITS.find((s) => s.value === v.chunking.split)?.hint}>
              <Controller control={control} name="chunking.split" render={({ field }) => (
                <Select value={field.value} onValueChange={field.onChange}>
                  <SelectTrigger id="set-split" className="w-60 bg-background"><SelectValue /></SelectTrigger>
                  <SelectContent>{SPLITS.map((s) => <SelectItem key={s.value} value={s.value}>{s.label}</SelectItem>)}</SelectContent>
                </Select>
              )} />
            </FormField>
            <div className="grid gap-4 sm:grid-cols-2">
              <NumberInput control={control} name="chunking.size" id="set-size" label="Chunk size (tokens)" hint={`${MIN_SIZE} to ${count(MAX_SIZE)}.`} error={err('chunking.size')?.message} />
              <NumberInput control={control} name="chunking.overlap" id="set-overlap" label="Overlap (tokens)" hint="Smaller than the chunk size." error={err('chunking.overlap')?.message} />
            </div>
            <SwitchField control={control} name="chunking.contextHeaders" id="set-headers" label="Context headers" description="Each chunk starts with the document title and heading path." />
            <SwitchField control={control} name="chunking.tableRows" id="set-table-rows" label={TABLE_ROWS.label} description={TABLE_ROWS.hint} />
            {v.chunking.split !== 'fixed' && (
              <SwitchField control={control} name="chunking.parentChild" id="set-parent" label="Parent and child" description="Small child chunks are searched; a match returns and cites the whole parent chunk." />
            )}
            {v.chunking.parentChild && v.chunking.split !== 'fixed' && (
              <NumberInput control={control} name="chunking.childSize" id="set-child" label="Child size (tokens)" error={err('chunking.childSize')?.message} />
            )}
          </div>
        </SettingsSection>

        <SettingsSection id="settings-embedding" title="Embedding" description="One embedding model for the whole installation, so every base can be searched together.">
          {kb.embedding?.refusal && (
            <Alert className="mb-4" data-testid="kb-settings-embedding-refusal">
              <AlertTriangle className="size-4" />
              <AlertTitle>{kb.retrieval.searchMode === 'meaning' ? 'Search finds nothing: this base searches by meaning only' : 'Search uses keywords only'}</AlertTitle>
              <AlertDescription>{embeddingRefusal(kb.embedding.refusal)}</AlertDescription>
            </Alert>
          )}
          {kb.embedding ? (
            <dl className="grid gap-4 sm:grid-cols-2" data-testid="kb-settings-embedding">
              <div>
                <dt className="text-sm font-medium">Model</dt>
                <dd className="text-sm">{kb.embedding.model ? `${kb.embedding.model} · ${count(kb.embedding.width)} wide` : 'None has answered yet'}</dd>
              </div>
              <div>
                <dt className="text-sm font-medium">Chunks embedded</dt>
                <dd className="text-sm tabular-nums">{count(kb.embedding.embedded)} of {count(kb.embedding.units)}</dd>
              </div>
            </dl>
          ) : (
            <p className="text-sm text-muted-foreground">{kb.retrieval.searchMode === 'meaning' ? 'No embedding model is set up and this base searches by meaning only, so a search finds nothing. Choose another mode under Search.' : 'No embedding model is set up, so this base is searched by keyword only.'}</p>
          )}
          <p className="mt-4 text-xs text-muted-foreground">
            Changed by a workspace admin under <Link className="text-primary underline" href="/settings/workspace/model-aliases">Settings › Model aliases</Link>, as a new version of the embedding alias; a new model embeds every chunk again in the background and reads no file again. Until then {kb.retrieval.searchMode === 'meaning' ? 'a search by meaning only finds nothing' : 'search uses keywords'}.
          </p>
        </SettingsSection>

        <SettingsSection id="settings-search" title="Search" description="Applied to every search of this base: by agents, the query route, MCP and Test.">
          <div className="flex flex-col gap-5">
            <FormField id="set-mode" label="Mode" hint={MODES.find((m) => m.value === v.search.searchMode)?.hint}>
              <Controller control={control} name="search.searchMode" render={({ field }) => (
                <Select value={field.value} onValueChange={field.onChange}>
                  <SelectTrigger id="set-mode" className="w-60 bg-background" data-testid="kb-settings-mode"><SelectValue /></SelectTrigger>
                  <SelectContent>{MODES.map((m) => <SelectItem key={m.value} value={m.value}>{m.label}</SelectItem>)}</SelectContent>
                </Select>
              )} />
            </FormField>
            {v.search.searchMode === 'hybrid' && (
              <NumberSlider control={control} name="search.hybridWeight" id="set-weight" label="Weight toward meaning" hint="0 is keyword only, 1 is meaning only." error={err('search.hybridWeight')?.message} />
            )}
            <div className="grid gap-4 sm:grid-cols-2">
              <NumberSlider control={control} name="search.threshold" id="set-keyword-floor" label="Keyword floor" hint={KEYWORD_FLOOR_HINT} error={err('search.threshold')?.message} />
              <NumberSlider control={control} name="search.meaningThreshold" id="set-meaning-floor" label="Meaning floor" hint="How close in meaning a chunk must be." error={err('search.meaningThreshold')?.message} />
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <NumberSlider control={control} name="search.answerThreshold" id="set-keyword-answer" label="Keyword score that answers" hint="A chunk under both of these scores is a weak match." error={err('search.answerThreshold')?.message} />
              <NumberSlider control={control} name="search.answerMeaningThreshold" id="set-meaning-answer" label="Meaning score that answers" hint="With only weak matches, an agent is told nothing clearly answers." error={err('search.answerMeaningThreshold')?.message} />
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <NumberInput control={control} name="search.chunkLimit" id="set-limit" label="Chunks returned" hint={`At most this many. 1 to ${LIMIT_MAX}.`} error={err('search.chunkLimit')?.message} />
              <NumberInput control={control} name="search.chunksPerDocument" id="set-per-document" label="Chunks from one document" hint={`At most this many of them. 1 to ${PER_DOCUMENT_MAX}.`} error={err('search.chunksPerDocument')?.message} />
            </div>
            <SwitchField control={control} name="search.rerank" id="set-rerank" label="Rerank" description="A model scores the best chunks from 0 to 10 for how well they answer, and they come back in its order. A chunk under a floor comes back only when it scores 6 or more. Test scores 20; an agent’s search scores twice the chunks returned." />
            {v.search.rerank && (
              <NumberInput control={control} name="search.rerankThreshold" id="set-rank-floor" label="Lowest rerank score" hint={`0 to ${RANK_MAX}. A chunk scored lower is left out.`} error={err('search.rerankThreshold')?.message} />
            )}
            <SwitchField control={control} name="search.rewrite" id="set-rewrite" label="Rewrite the question" description="A model rewrites the question with your instruction before it is searched. Test shows the question as asked and as searched." />
            {v.search.rewrite && (
              <FormField id="set-instruction" label="Rewrite instruction" hint="For example: name the product the customer asks about, and use the bank’s terms for it." error={err('search.rewriteInstructions')?.message}>
                <Controller control={control} name="search.rewriteInstructions" render={({ field }) => <Textarea id="set-instruction" rows={3} {...field} />} />
              </FormField>
            )}
            {(v.search.rerank || v.search.rewrite || v.answer.shape !== 'chunks') && (
              <FormField id="set-query-model" label="Model alias" hint="The models-service chat alias the rewrite, the rerank and the query route’s written answer call. Empty uses the installation’s default.">
                <Controller control={control} name="search.queryModel" render={({ field }) => <Input id="set-query-model" className="w-60 bg-background font-mono text-sm" placeholder="Installation default" {...field} />} />
              </FormField>
            )}
          </div>
        </SettingsSection>

        <SettingsSection id="settings-filters" title="Filters" description="Which documents a search of this base looks at. A filter narrows what is relevant; it is not access.">
          <div className="flex flex-col gap-5">
            <div className="grid gap-4 sm:grid-cols-2">
              <FormField id="set-collections" label="Collections searched" hint={collections.length ? `Empty searches every collection: ${collections.join(', ')}.` : 'Empty searches every collection.'}>
                <Controller control={control} name="search.scopeCollections" render={({ field }) => (
                  <TagInput id="set-collections" value={field.value} onChange={field.onChange} suggestions={collections} placeholder="All collections" validate={(c) => (collections.includes(c) ? undefined : 'Not a collection of this base.')} />
                )} />
              </FormField>
              <FormField id="set-sources" label="Sources searched" hint={`Empty searches every attached source (${count(sources.length)}).`}>
                <Controller control={control} name="search.scopeSourceIds" render={({ field }) => (
                  <TagInput
                    id="set-sources"
                    value={field.value}
                    onChange={(next) => field.onChange(next.map((n) => sources.find((s) => s.name === n || s.id === n)?.id ?? n))}
                    suggestions={sources.map((s) => s.name)}
                    format={sourceName}
                    placeholder="All attached sources"
                    validate={(n) => (sources.some((s) => s.name === n || s.id === n) ? undefined : 'Not a source of this base.')}
                  />
                )} />
              </FormField>
            </div>
            <div className="grid gap-4 sm:grid-cols-2">
              <FormField id="set-tags-in" label="Only documents tagged" hint="Empty searches every tag.">
                <Controller control={control} name="search.tagsInclude" render={({ field }) => <TagInput id="set-tags-in" value={field.value} onChange={field.onChange} placeholder="Any tag" />} />
              </FormField>
              <FormField id="set-tags-out" label="Never documents tagged" hint="Wins over Only documents tagged.">
                <Controller control={control} name="search.tagsExclude" render={({ field }) => <TagInput id="set-tags-out" value={field.value} onChange={field.onChange} placeholder="No tag" />} />
              </FormField>
            </div>
            <SwitchField control={control} name="search.includeUntagged" id="set-untagged" label="Include untagged documents" description="Documents with no tag are searched along with the tagged ones." />
            <FormField id="set-conditions" label="Metadata conditions" hint={kb.metadataKeys.length ? 'Only documents whose metadata fits are searched. Dates compare as written: 2026-01-31.' : 'No metadata field is mapped on this base’s sources yet.'} error={err('search.filters')?.message}>
              <Controller control={control} name="search.filters" render={({ field }) => <ConditionEditor value={field.value} onChange={field.onChange} keys={kb.metadataKeys} error={err('search.filters')?.message} />} />
            </FormField>
          </div>
        </SettingsSection>

        <SettingsSection id="settings-answer" title="Answer" description="What a search of this base gives back. In a conversation the agent’s own model writes the words; the query route writes them with the query model.">
          <div className="flex flex-col gap-5">
            <FormField id="set-shape" label="Gives back" hint={GIVES_BACK[v.answer.shape].hint}>
              <Controller control={control} name="answer.shape" render={({ field }) => (
                <Select value={field.value} onValueChange={field.onChange}>
                  <SelectTrigger id="set-shape" className="w-60 bg-background"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    {(Object.keys(GIVES_BACK) as (keyof typeof GIVES_BACK)[]).map((shape) => (
                      <SelectItem key={shape} value={shape}>{GIVES_BACK[shape].label}</SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              )} />
            </FormField>
            {v.answer.shape !== 'chunks' && (
              <>
                <SwitchField control={control} name="answer.withholdUncited" id="set-withhold" label="Withhold an answer with no cited chunk" description="An answer that cites nothing from this base is replaced by the message below." />
                <SwitchField control={control} name="answer.declineOtherSubjects" id="set-other-subjects" label="Decline a question about a subject no chunk names" description="A question naming a product or team that no cited chunk mentions gets the message below. It covers the answer the base writes itself, not an agent’s reply. The check reads English words, so turn it off for a base in another language." />
              </>
            )}
            <FormField id="set-no-answer" label="When nothing is found" hint="Said when no chunk passes the floors, or an answer is withheld." error={err('answer.noAnswerMessage')?.message}>
              <Controller control={control} name="answer.noAnswerMessage" render={({ field }) => <Textarea id="set-no-answer" rows={2} {...field} aria-invalid={!!err('answer.noAnswerMessage')} data-testid="kb-settings-no-answer" />} />
            </FormField>
          </div>
        </SettingsSection>

        <SettingsSection id="settings-sync" title="Sync" description="How this base takes changes from its sources. A source that several bases read follows the strictest of their rules; its Settings name whose. Schedules, website crawl and AI steps are per source on the Sources tab.">
          <div className="flex flex-col gap-5">
            <FormField id="set-changes" label={SYNC_RULES.changes.label} hint={v.sync.changes === 'review' ? 'A changed document waits in Changes; the version before it stays searchable until it is approved.' : 'Apply at once puts a changed document in search as soon as it is indexed.'}>
              <Controller control={control} name="sync.changes" render={({ field }) => (
                <Select value={field.value} onValueChange={field.onChange}>
                  <SelectTrigger id="set-changes" className="w-60 bg-background"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="apply">{SYNC_RULES.changes.values.apply}</SelectItem>
                    <SelectItem value="review">{SYNC_RULES.changes.values.review}</SelectItem>
                  </SelectContent>
                </Select>
              )} />
            </FormField>
            <FormField id="set-removed" label={SYNC_RULES.removedAtSource.label} hint="Keep and flag leaves the last version searchable, marked Removed at source.">
              <Controller control={control} name="sync.removedAtSource" render={({ field }) => (
                <Select value={field.value} onValueChange={field.onChange}>
                  <SelectTrigger id="set-removed" className="w-60 bg-background"><SelectValue /></SelectTrigger>
                  <SelectContent>
                    <SelectItem value="remove">{SYNC_RULES.removedAtSource.values.remove}</SelectItem>
                    <SelectItem value="keep">{SYNC_RULES.removedAtSource.values.keep}</SelectItem>
                  </SelectContent>
                </Select>
              )} />
            </FormField>
            <SwitchField control={control} name="sync.notifyOnFailure" id="set-notify" label={SYNC_RULES.notifyOnFailure.label} description="After two failed syncs in a row, an event naming the source and its owner is recorded. No message is sent." />
          </div>
        </SettingsSection>

        <SettingsSection id="settings-trust" title="Trust and upkeep" description="Verified and outdated documents, and what is kept about questions.">
          <div className="flex flex-col gap-5">
            <NumberInput control={control} name="sync.staleAfterDays" id="set-review-period" label="Review period (days)" hint={`Verified documents are due for review after ${v.sync.staleAfterDays} days.`} error={err('sync.staleAfterDays')?.message} />
            <SwitchField control={control} name="sync.leaveOutOutdated" id="set-leave-outdated" label="Leave out outdated documents" description={v.sync.leaveOutOutdated ? 'On: outdated documents are left out of search and answers. They stay in the Documents list.' : 'Off: outdated documents are still used in search and answers.'} />
            <SwitchField control={control} name="sync.keepUnansweredQuestions" id="set-keep-unanswered" label="Keep unanswered questions" description={v.sync.keepUnansweredQuestions ? 'On: questions this base could not answer are listed in Changes, with personal data removed.' : 'Off: questions this base could not answer are not kept.'} />
            <div className="flex flex-col gap-1 text-xs text-muted-foreground">
              <p>Documents past their review date are still used, and marked stale.</p>
              <p>Verified documents rank higher. Flagged documents and those past their review date show in their owner’s Needs my check view.</p>
            </div>
          </div>
        </SettingsSection>

        <SettingsSection id="settings-access" title="Access" description="Knowledge is shared by the team: everyone in it may search this base, and its builders and admins change it.">
          <div className="flex flex-col gap-5">
            <FormField id="set-owner" label="Owner" hint="Answers for what this base serves; named on every citation’s source." error={err('access.owner')?.message}>
              <Controller control={control} name="access.owner" render={({ field }) => (
                <EntityPicker source={ownerSource} multiple={false} value={field.value ? [field.value] : []} onChange={(next) => field.onChange(next[0] ?? '')} addLabel="Choose the owner" searchPlaceholder="Search people…" testId="kb-settings-owner" />
              )} />
            </FormField>
            {/* Offer as an MCP tool and its tool name (access.mcp) are kept but not shown: no MCP search tool reads them yet. */}
          </div>
        </SettingsSection>
      </SettingsNavLayout>

      <div className="flex flex-wrap items-center justify-end gap-2">
        <PageSaveActions dirty={formState.isDirty} saving={formState.isSubmitting} invalid={!formState.isValid} onSave={() => void save()} onDiscard={() => fill(saved)} testId="kb-settings-save" />
      </div>
    </form>
  );
}

function SwitchField({ control, name, id, label, description }: { control: Control<Values>; name: FieldPath<Values>; id: string; label: string; description: string }) {
  return (
    <Controller control={control} name={name} render={({ field }) => (
      <SettingsField label={label} description={description} htmlFor={id} className="gap-4">
        <Switch id={id} checked={field.value as boolean} onCheckedChange={field.onChange} data-testid={`kb-settings-${id.replace(/^set-/, '')}`} />
      </SettingsField>
    )} />
  );
}

function NumberInput({ control, name, id, label, hint, error }: { control: Control<Values>; name: FieldPath<Values>; id: string; label: string; hint?: string; error?: string }) {
  return (
    <FormField id={id} label={label} hint={hint} error={error}>
      <Controller control={control} name={name} render={({ field }) => (
        <NumberBox id={id} className="w-28 bg-background tabular-nums" value={field.value as number} held={heldShare} onChange={field.onChange} onBlur={field.onBlur} aria-invalid={!!error} />
      )} />
    </FormField>
  );
}
