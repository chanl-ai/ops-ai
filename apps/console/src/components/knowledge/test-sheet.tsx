'use client';

import * as React from 'react';
import Link from 'next/link';
import { AlertTriangle, Bot, ChevronDown, ChevronRight, Database, FlaskConical, Loader2, Play, Save } from 'lucide-react';
import { useForm, type UseFormReturn } from 'react-hook-form';
import { toast } from 'sonner';

import { SearchTrace, stepReason } from '@/components/knowledge/search-trace';
import { ChatResponse } from '@/components/shared/chat-blocks';
import { ConfirmActionDialog } from '@/components/shared/confirm-action-dialog';
import { EmptyState } from '@/components/shared/empty-state';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { NumberSlider } from '@/components/shared/number-slider';
import { SearchSelect } from '@/components/shared/search-select';
import { Row, Rows, Section } from '@/components/shared/surface';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Label } from '@/components/ui/label';
import { Input } from '@/components/ui/input';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import type { OpenDocument } from '@/components/chat/citation-popover';
import { follow, isLive, keepOpen as markOpen, useKeptTurns } from '@/components/knowledge/ask-memory';
import { citedPassage } from '@/components/knowledge/cited-passage';
import { DocumentPanel, useOpenDocument } from '@/components/knowledge/document-panel';
import { documentHref } from '@/components/knowledge/document-sheet';
import { passageScore, relevance, relevanceTone } from '@/components/knowledge/passage-score';
import { LeftOutList } from '@/components/knowledge/left-out-list';
import { noAnswerReason, WEAK_MATCHES } from '@/components/knowledge/no-answer-reason';
import { plainFailure } from '@/components/knowledge/plain-failure';
import { KEYWORD_FLOOR_HINT } from '@/components/knowledge/retrieval-meta';
import { sameAnswer } from '@/components/knowledge/same-answer';
import { ConditionEditor } from '@/components/knowledge/condition-editor';
import { MAX_CHUNKS, MODE_WORDS, testOptions, type Narrowing, type SavedFloors, type TestMode, type TestOptions } from '@/components/knowledge/test-options';
import { useAgentsCiting, useAgentTurn, useKbQuery, useUpdateKb } from '@/hooks/knowledge-queries';
import { useCanBuild } from '@/hooks/me-queries';
import { kbDocumentOptions } from '@/hooks/options-queries';
import { ms, pct, plural } from '@/lib/format';
import { pagesOf, TRACE_WORDS } from '@/lib/knowledge-words';
import type { AgentTestTurn } from '@/lib/types/domain';
import type { KnowledgeBaseDetail, PlaygroundAnswer } from '@/lib/types/knowledge';

interface Turn {
  id: string;
  question: string;
  /** The options this run was sent with and the floors saved then, so its summary line never reads today's settings. */
  sent?: TestOptions;
  saved?: SavedFloors;
  agent?: { id: string; name: string };
  search?: PlaygroundAnswer;
  searchError?: string;
  answer?: AgentTestTurn;
  answerError?: string;
}

/** The history-entry key the base's page reads to reopen the sheet when the person comes Back from a cited page. */
export const REOPEN_TEST = 'kbTestOpen';
const keepOpen = () => markOpen(REOPEN_TEST);
/** The select values that stand for no choice: no agent is search only, no collection is every collection. */
const SEARCH_ONLY = 'none';
const ALL = 'all';
/** How a cited page was read, for the line under an answer: the model's pictures are marked so they are checked. */
const readByWords = (r: string) => (r === 'model' ? 'Read by a model' : r === 'ocr' ? 'Text read from the page' : 'Text');
const SKELETON_ROWS = 3;
/** What a test starts narrowed to: the filters of the list it was opened over. */
export type StartNarrowing = Narrowing & { collection?: string | null };

/**
 * Test a knowledge base from any of its tabs: ask a question and see what the search finds. The options start at the
 * base's saved search; a person may narrow one run to part of the base, raise a floor, or add an agent's answer, and the
 * line under the run says what it ran with. The search comes from kb-service's query route; the answer from one test
 * turn of an agent citing this base. Nothing is saved unless a person who may edit the base saves the raised floors.
 */
export function TestSheet({ kb, open, onOpenChange, initial, canSave = false, narrowing }: { kb: KnowledgeBaseDetail; open: boolean; onOpenChange: (o: boolean) => void; initial?: string; canSave?: boolean; /** What the documents list is filtered to: the test starts narrowed to it. */ narrowing?: StartNarrowing }) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full gap-0 sm:max-w-2xl" data-testid="kb-test-sheet">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            <FlaskConical className="size-4 shrink-0" /> Test {kb.name}
          </SheetTitle>
          <SheetDescription>Ask a question and see what it finds.</SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto p-4">{open && <TestPanel kb={kb} initial={initial} canSave={canSave} narrowing={narrowing} />}</div>
      </SheetContent>
    </Sheet>
  );
}

function TestPanel({ kb, initial = '', canSave, narrowing }: { kb: KnowledgeBaseDetail; initial?: string; canSave: boolean; narrowing?: StartNarrowing }) {
  const query = useKbQuery(kb.id);
  const turn = useAgentTurn();
  const update = useUpdateKb(kb.id);
  // A test turn is an agent edit at agents-service (Builder or Admin); anyone else sees the search only.
  const canTest = useCanBuild('agents');
  const agents = useAgentsCiting(kb.id, canTest);
  const saved: SavedFloors = {
    threshold: kb.retrieval.threshold,
    meaningThreshold: kb.retrieval.meaningThreshold ?? 0,
    searchMode: kb.retrieval.searchMode as TestMode,
    rerank: kb.retrieval.rerank,
    answer: kb.answer.shape === 'answer_with_citations',
    limit: kb.retrieval.chunkLimit,
    // Trying other settings than the saved ones is for a person who may edit the base; the query route checks it.
    free: canSave,
  };
  const form = useForm<TestOptions>({ defaultValues: { ...testOptions.start(saved), ...narrowing, collection: narrowing?.collection ?? null } });
  // The fields hold what is typed; what a run uses is settled, so a floor is never below the saved one.
  const options = testOptions.settled(form.watch(), saved);
  // The base's scope, or with none, the collections its sources write, both on its detail.
  const collections = kb.collections.length ? kb.collections : [...new Set(kb.attached.map((a) => a.source.collection).filter(Boolean))].sort();
  const tags = [...new Set(kb.attached.flatMap((a) => a.source.tags))].sort();
  const documents = React.useMemo(() => kbDocumentOptions(kb.id), [kb.id]);
  const [turns, setTurns, key] = useKeptTurns<Turn>(`kb-test-turns:${kb.id}`);
  const [input, setInput] = React.useState(initial);
  const [more, setMore] = React.useState(false);
  const [saving, setSaving] = React.useState(false);
  // A citation opens its document over this sheet, at the cited passage.
  const document = useOpenDocument();
  const citing = canTest ? (agents.data ?? []) : [];
  const agent = citing.find((a) => a.id === options.agentId);
  const changedLine = testOptions.changedLine(options, saved);
  const settingsPatch = testOptions.settingsPatch(options, saved);
  const nothingIndexed = testOptions.outcome({}, kb.stats.chunks) === 'nothing_indexed';
  const busy = query.isPending || turn.isPending;
  const patch = (id: string, p: Partial<Turn>) => setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, ...p } : t)));

  function ask(text: string) {
    const body = testOptions.body(text, options, saved);
    if (!body.question || busy || nothingIndexed) return;
    const id = `q_${Date.now()}`;
    setInput(body.question);
    // The fields show the floors the run uses.
    form.setValue('threshold', options.threshold);
    form.setValue('meaningThreshold', options.meaningThreshold);
    // One run is shown at a time, with the options it was sent with.
    setTurns(() => [{ id, question: body.question, sent: options, saved, agent }]);
    // mutateAsync, not mutate's own callbacks: those stop once the sheet closes, and the result must still reach the turn.
    follow(key, id, query.mutateAsync(body)).then(
      (search) => patch(id, { search }),
      () => patch(id, { searchError: plainFailure('The search') }),
    );
    if (agent)
      follow(key, `${id}:agent`, turn.mutateAsync({ agentId: agent.id, message: body.question })).then(
        (answer) => patch(id, { answer }),
        () => patch(id, { answerError: plainFailure('The agent’s answer') }),
      );
  }
  // A turn sent before a reload has no request running any more, so it is shown as failed with Try again.
  const LOST = 'The answer did not arrive before the page was reloaded.';
  const searchError = (t: Turn) => t.searchError ?? (!t.search && !isLive(key, t.id) ? LOST : undefined);
  const answerError = (t: Turn) => t.answerError ?? (t.agent && !t.answer && !isLive(key, `${t.id}:agent`) ? LOST : undefined);
  const shown = turns.at(-1);

  if (nothingIndexed)
    return (
      <div className="flex min-w-0 flex-col gap-4" data-testid="kb-playground">
        <FormField id="pg-question" label="Question" hint="Asking is off until at least one document has been read.">
          <Input id="pg-question" data-testid="pg-question" disabled placeholder="e.g. how long does a refund take?" />
        </FormField>
        <LoadingButton type="button" disabled className="self-start" data-testid="pg-ask">
          <Play className="size-4" /> Run
        </LoadingButton>
        <div className="rounded-lg border border-dashed" data-testid="pg-nothing-indexed">
          <EmptyState
            icon={Database}
            title="Nothing to search yet"
            description={`No document of ${kb.name} has been read. Add documents or connect a source on its Documents tab.`}
            action={{ label: 'Open Documents', href: `/data/knowledge/${kb.id}?tab=documents` }}
          />
        </div>
      </div>
    );

  const search = (t: Turn) => {
    const error = searchError(t);
    if (testOptions.outcome({ failed: !!error }, kb.stats.chunks) === 'error')
      return (
        <Alert variant="destructive" data-testid="pg-search-failed">
          <AlertTitle>The search did not finish</AlertTitle>
          <AlertDescription className="flex flex-col items-start gap-2">
            <p>{error === LOST ? LOST : 'No answer came back.'} Your question and options are kept.</p>
            <Button size="sm" variant="outline" disabled={busy} data-testid="pg-try-again" onClick={() => ask(t.question)}>
              Try again
            </Button>
          </AlertDescription>
        </Alert>
      );
    if (!t.search)
      return (
        <>
          <Working>Searching {kb.name}…</Working>
          <Section title={(t.sent ?? options).answer ? 'Answer' : TRACE_WORDS.passagesHeading}>
            <div className="flex flex-col gap-2" aria-busy="true" aria-label="Loading the result">
              {Array.from({ length: SKELETON_ROWS }, (_, i) => (
                <Skeleton key={i} className="h-3.5 w-full last:w-2/3" />
              ))}
            </div>
          </Section>
        </>
      );
    const r = t.search;
    const sent = t.sent ?? testOptions.start(t.saved ?? saved);
    const lanes = r.lanes ?? { ran: [], skipped: [] };
    // `noAnswer` says the base gave its no-answer message, or, over chunks no answer was written from, that they are weak matches.
    const weak = !!r.noAnswer && r.shape === 'chunks' && (r.chunks?.length ?? 0) > 0;
    const declined = !!r.noAnswer && !weak;
    const answered = !r.noAnswer && r.shape === 'answer_with_citations' && !r.answerSkipped;
    const ranWith = testOptions.ranWith(sent, t.saved ?? saved, { ran: lanes.ran, rerank: !!r.rerank?.ran, answer: answered });
    // When the agent said the same as the base, the base's copy is left out so one answer is not read twice.
    const written = answered && !sameAnswer(t.answer?.reply, r.answer);
    const pieces = r.chunks?.length ?? 0;
    return (
      <>
        {declined && (
          <Section title="Answer">
            <p className="text-sm" data-testid="pg-no-answer">
              {r.answer}
            </p>
            <p className="mt-2 text-xs text-muted-foreground">{noAnswerReason(pieces, r.answerSkipped)}</p>
          </Section>
        )}
        {written && <WrittenAnswer result={r} onOpen={document.open} />}
        {weak && (
          <Alert data-testid="pg-weak-matches">
            <AlertDescription>{WEAK_MATCHES}</AlertDescription>
          </Alert>
        )}
        {!declined && r.answerSkipped && (
          <Alert data-testid="pg-answer-skipped">
            <AlertDescription>No answer was written, so the chunks are shown: {stepReason(r.answerSkipped)}.</AlertDescription>
          </Alert>
        )}
        {testOptions.meaningDown(lanes) && (
          <p className="text-xs text-warning-text" data-testid="pg-meaning-down">
            <AlertTriangle className="inline size-3.5" aria-hidden /> Meaning search was down, so only keywords ran.
          </p>
        )}
        {/* An answer is what a tester reads; the chunks behind it are one press away, and open when there is no answer. */}
        {pieces > 0 ? (
          <Fold
            key={t.id}
            label={`${plural(pieces, 'chunk')} found`}
            hint={typeof r.averageRelevance === 'number' && <span data-testid="pg-average">Average match {pct(r.averageRelevance)}</span>}
            startOpen={!written && (!declined || !!r.answerSkipped)}
            testId="pg-chunks"
          >
            <PiecesUsed result={r} />
            <LeftOutList chunks={r.leftOut ?? []} kbId={kb.id} meaningFloor={sent.meaningThreshold} canSave={canSave} onOpen={keepOpen} />
          </Fold>
        ) : (
          <>
            {!declined && (
              <p className="text-sm text-muted-foreground" data-testid="pg-no-passages">
                No chunk{sent.collection ? ` in collection ${sent.collection}` : ''} passed the keyword floor or the meaning floor. Add documents that cover the question, or search with lower floors in Settings.
              </p>
            )}
            <LeftOutList chunks={r.leftOut ?? []} kbId={kb.id} meaningFloor={sent.meaningThreshold} canSave={canSave} onOpen={keepOpen} />
          </>
        )}
        <Fold label="How this ran" testId="pg-how">
          <p role="status" className="text-xs text-muted-foreground" data-testid="pg-summary">
            {testOptions.summary(pieces, r.retrievalMs + (answered ? r.synthesisMs : 0), ranWith)}
          </p>
          <div className="rounded-md border p-3">
            <SearchTrace result={r} settings={kb.retrieval} />
          </div>
        </Fold>
      </>
    );
  };

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="kb-playground">
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          ask(input);
        }}
      >
        <div className="flex flex-wrap items-center gap-2">
          <Input id="pg-question" data-testid="pg-question" aria-label="Question" className="min-w-48 flex-1" value={input} onChange={(e) => setInput(e.target.value)} placeholder="e.g. how long does a refund take?" />
          <LoadingButton type="submit" disabled={!input.trim()} isLoading={busy} loadingText="Running…" data-testid="pg-ask">
            <Play className="size-4" /> Run
          </LoadingButton>
        </div>
      </form>

      {changedLine && (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-md border bg-muted/40 px-3 py-2 text-xs" data-testid="pg-changed-line">
          <span>{changedLine}</span>
          <Button type="button" variant="link" size="sm" data-testid="pg-reset" onClick={() => form.reset(testOptions.reset(options, saved))}>
            Reset
          </Button>
          {canSave && settingsPatch && (
            <Button type="button" variant="outline" size="sm" className="ml-auto" data-testid="pg-save" onClick={() => setSaving(true)}>
              <Save className="size-3.5" /> Save as this base’s settings
            </Button>
          )}
        </div>
      )}

      <Collapsible open={more} onOpenChange={setMore}>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
          <CollapsibleTrigger className="flex items-center gap-1 text-sm font-medium focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" data-testid="pg-more">
            {more ? <ChevronDown className="size-4" aria-hidden /> : <ChevronRight className="size-4" aria-hidden />}
            More options
          </CollapsibleTrigger>
          <span className="text-xs text-muted-foreground" data-testid="pg-more-hint">
            {testOptions.moreHint(options, saved, agent?.name)}
          </span>
        </div>
        <CollapsibleContent className="mt-3 flex flex-col gap-4 rounded-md border p-3">
          {canSave && (
            <div className="flex flex-wrap items-center gap-x-4 gap-y-3 text-sm" data-testid="pg-options">
              <Select value={options.searchMode} onValueChange={(v) => form.setValue('searchMode', v as TestMode)}>
                <SelectTrigger className="w-32 shrink-0" aria-label="Search mode" data-testid="pg-mode">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  {(Object.keys(MODE_WORDS) as TestMode[]).map((m) => (
                    <SelectItem key={m} value={m}>
                      {MODE_WORDS[m]}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
              <Label className="flex items-center gap-2 font-normal">
                <Checkbox checked={options.answer} onCheckedChange={(v) => form.setValue('answer', v === true)} data-testid="pg-answer-on" /> Write an answer
              </Label>
              <Label className="flex items-center gap-2 font-normal">
                <Checkbox checked={options.rerank} onCheckedChange={(v) => form.setValue('rerank', v === true)} data-testid="pg-rerank" /> Re-rank results
              </Label>
              <Label className="flex items-center gap-2 font-normal">
                Chunks
                <Input
                  type="number"
                  min={1}
                  max={MAX_CHUNKS}
                  className="w-16 tabular-nums"
                  value={Number.isNaN(form.watch('limit')) ? '' : form.watch('limit')}
                  onChange={(e) => form.setValue('limit', e.target.valueAsNumber)}
                  data-testid="pg-limit"
                />
              </Label>
            </div>
          )}
          <FloorFields form={form} saved={saved} />
          <div className="flex flex-col gap-3">
            <p className="text-xs text-muted-foreground">Narrowing only reduces the search to part of what you may read. It is for this test and is never saved with the settings.{agent ? ' The agent’s answer is not narrowed.' : ''}</p>
            <div className="grid gap-3 sm:grid-cols-2">
            <FormField id="pg-collection" label="Collection">
              <Select value={options.collection ?? ALL} onValueChange={(v) => form.setValue('collection', v === ALL ? null : v)}>
                <SelectTrigger id="pg-collection" className="w-full" data-testid="pg-collection">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL}>All collections</SelectItem>
                  {collections.map((c) => (
                    <SelectItem key={c} value={c}>
                      {c}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </FormField>
            <FormField id="pg-source" label="Source">
              <Select value={options.source?.id ?? ALL} onValueChange={(v) => form.setValue('source', v === ALL ? null : { id: v, label: kb.attached.find((a) => a.source.id === v)?.source.name ?? v })}>
                <SelectTrigger id="pg-source" className="w-full" data-testid="pg-source">
                  <SelectValue />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={ALL}>All sources</SelectItem>
                  {kb.attached.map((a) => (
                    <SelectItem key={a.source.id} value={a.source.id}>
                      {a.source.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </FormField>
            <FormField id="pg-document" label="Document">
              <SearchSelect
                id="pg-document"
                source={documents}
                value={options.document ?? null}
                onChange={(id, o) => form.setValue('document', o ? { id, label: o.label } : null)}
                placeholder="All documents"
                noneLabel="All documents"
                searchPlaceholder="Search documents…"
                emptyText="No document matches."
                className="w-full"
                testId="pg-document"
              />
            </FormField>
            {tags.length > 0 && (
              <FormField id="pg-tag" label="Tag">
                <Select value={options.tag ?? ALL} onValueChange={(v) => form.setValue('tag', v === ALL ? null : v)}>
                  <SelectTrigger id="pg-tag" className="w-full" data-testid="pg-tag">
                    <SelectValue />
                  </SelectTrigger>
                  <SelectContent>
                    <SelectItem value={ALL}>All tags</SelectItem>
                    {tags.map((t) => (
                      <SelectItem key={t} value={t}>
                        {t}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </FormField>
            )}
            </div>
            {kb.metadataKeys.length > 0 && (
              <FormField id="pg-conditions" label="Metadata conditions" hint="Only documents whose metadata fits are searched, on top of the base’s own conditions.">
                <ConditionEditor value={options.filters ?? { match: 'all', conditions: [] }} onChange={(v) => form.setValue('filters', v.conditions.length ? v : null)} keys={kb.metadataKeys} />
              </FormField>
            )}
          </div>
          {canTest ? (
            <FormField
              id="pg-agent"
              label="Answer from an agent"
              hint={
                agents.isError
                  ? undefined
                  : !agents.isPending && !citing.length
                    ? <>No agent in this team uses {kb.name}. Give an agent this knowledge base on its page under <Link href="/build/agents" className="underline underline-offset-4">Agents</Link> to see its answer here.</>
                    : 'Search only runs no agent. Choosing an agent adds an Agent’s answer tab beside Search.'
              }
              error={agents.isError ? `Couldn’t list the agents that use this base: ${agents.error.message}` : undefined}
            >
              <Select value={agent?.id ?? SEARCH_ONLY} onValueChange={(v) => form.setValue('agentId', v === SEARCH_ONLY ? null : v)} disabled={!citing.length}>
                <SelectTrigger id="pg-agent" className="w-56" data-testid="pg-agent">
                  <SelectValue placeholder={agents.isPending ? 'Loading agents…' : 'Search only'} />
                </SelectTrigger>
                <SelectContent>
                  <SelectItem value={SEARCH_ONLY}>Search only</SelectItem>
                  {citing.map((a) => (
                    <SelectItem key={a.id} value={a.id}>
                      {a.name}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </FormField>
          ) : (
            <p className="text-xs text-muted-foreground">An agent’s answer needs a builder or admin of this team to run it, so a test shows the search only.</p>
          )}
        </CollapsibleContent>
      </Collapsible>

      {!shown && kb.suggestedQuestions.length > 0 && (
        <div className="rounded-lg border border-dashed p-6">
          <p className="mb-3 text-sm font-medium">Try a question agents ask this knowledge base</p>
          <div className="flex flex-wrap gap-2">
            {kb.suggestedQuestions.map((q) => (
              <Button key={q} variant="outline" size="sm" onClick={() => ask(q)} className="rounded-full font-normal">
                {q}
              </Button>
            ))}
          </div>
        </div>
      )}

      {shown && (
        <div className="flex flex-col gap-3" data-testid="pg-turn">
          {/* The box above still holds the question that was asked, until something else is typed there. */}
          {input.trim() !== shown.question && <p className="text-sm font-medium">{shown.question}</p>}
          {shown.agent ? (
            <Tabs defaultValue="search" className="gap-3">
              <TabsList>
                <TabsTrigger value="search" data-testid="pg-tab-search">
                  Search
                </TabsTrigger>
                <TabsTrigger value="agent" data-testid="pg-tab-agent">
                  Agent’s answer
                </TabsTrigger>
              </TabsList>
              <TabsContent value="search" className="flex flex-col gap-3">
                {search(shown)}
              </TabsContent>
              <TabsContent value="agent" className="flex flex-col gap-3">
                <Section title={`Answer from ${shown.agent.name}`}>
                  {answerError(shown) ? (
                    <p className="text-sm text-destructive-text">{answerError(shown)}</p>
                  ) : !shown.answer ? (
                    <Working>{shown.agent.name} is answering…</Working>
                  ) : (
                    <AgentAnswer answer={shown.answer} onOpen={document.open} />
                  )}
                </Section>
                {shown.answer && (
                  <p role="status" className="text-xs text-muted-foreground" data-testid="pg-agent-summary">
                    {plural(shown.answer.citations.length, 'citation')} · {ms(shown.answer.tookMs)}
                    {shown.answer.knowledgeBases?.length ? ` · could search ${shown.answer.knowledgeBases.map((k) => k.name).join(', ')}` : ''}. This test’s search options do not apply to the agent.
                  </p>
                )}
              </TabsContent>
            </Tabs>
          ) : (
            search(shown)
          )}
        </div>
      )}

      <DocumentPanel {...document.panel} />
      <ConfirmActionDialog
        open={saving}
        onOpenChange={setSaving}
        title={`Save as ${kb.name}’s settings?`}
        consequence="Every agent and every search that uses this base follows them from the next question."
        details={testOptions.saveDetails(options, saved)}
        runsNow
        note={testOptions.notSaved(options) ?? 'Only the floors below are saved.'}
        confirmLabel="Save settings"
        isPending={update.isPending}
        onConfirm={async () => {
          if (!settingsPatch) return;
          await update.mutateAsync(settingsPatch);
          toast.success(`Saved as ${kb.name}’s settings`);
        }}
      />
    </div>
  );
}

/** Said under a floor while what is typed is below the saved one: the run does not use it. */
const belowSaved = (saved: number) => `A test can only raise this floor. This run uses the saved ${pct(saved)}.`;

/**
 * The two floors of a test search. A field keeps exactly what is typed while it has focus, so a number can be typed
 * through a lower one; when focus leaves the fields a floor below the saved one settles to the saved one.
 */
export function FloorFields({ form, saved }: { form: UseFormReturn<TestOptions>; saved: SavedFloors }) {
  const typed = form.watch();
  const changed = testOptions.changed(typed, saved);
  const settle = (e: React.FocusEvent<HTMLDivElement>) => {
    if (e.currentTarget.contains(e.relatedTarget)) return;
    const settled = testOptions.settled(form.getValues(), saved);
    form.setValue('threshold', settled.threshold);
    form.setValue('meaningThreshold', settled.meaningThreshold);
  };
  return (
    <div className="flex flex-col gap-4" onBlur={settle}>
      <div className="flex flex-col gap-1">
        {changed.threshold && <ChangedMark testId="pg-changed-threshold" />}
        <NumberSlider
          control={form.control}
          name="threshold"
          id="pg-keyword-floor"
          label="Keyword floor"
          hint={`${KEYWORD_FLOOR_HINT} ${saved.free ? `Saved: ${pct(saved.threshold)}.` : `A test can only raise it from the saved ${pct(saved.threshold)}.`}`}
          error={!saved.free && typed.threshold < saved.threshold ? belowSaved(saved.threshold) : undefined}
        />
      </div>
      <div className="flex flex-col gap-1">
        {changed.meaningThreshold && <ChangedMark testId="pg-changed-meaning" />}
        <NumberSlider
          control={form.control}
          name="meaningThreshold"
          id="pg-meaning-floor"
          label="Meaning floor"
          hint={`How close in meaning a chunk must be. ${saved.free ? `Saved: ${pct(saved.meaningThreshold)}.` : `A test can only raise it from the saved ${pct(saved.meaningThreshold)}.`}`}
          error={!saved.free && typed.meaningThreshold < saved.meaningThreshold ? belowSaved(saved.meaningThreshold) : undefined}
        />
      </div>
    </div>
  );
}

/** Beside an option that differs from the saved search for this test. */
function ChangedMark({ testId }: { testId: string }) {
  return (
    <Badge variant="secondary" className="h-5 w-fit px-1.5" data-testid={testId}>
      changed
    </Badge>
  );
}

/** A part of a result that is one press away: a line that opens in place. */
function Fold({ label, hint, startOpen = false, testId, children }: { label: string; hint?: React.ReactNode; startOpen?: boolean; testId: string; children: React.ReactNode }) {
  return (
    <Collapsible defaultOpen={startOpen}>
      <div className="flex flex-wrap items-center gap-x-3 gap-y-1">
        <CollapsibleTrigger className="group flex items-center gap-1 text-sm font-medium focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" data-testid={testId}>
          <ChevronRight className="size-4 transition-transform group-data-[state=open]:rotate-90" aria-hidden />
          {label}
        </CollapsibleTrigger>
        {hint && <span className="text-xs text-muted-foreground tabular-nums">{hint}</span>}
      </div>
      <CollapsibleContent className="mt-2 flex flex-col gap-3">{children}</CollapsibleContent>
    </Collapsible>
  );
}

/** A step still running, said to a screen reader as it starts. */
export function Working({ children }: { children: React.ReactNode }) {
  return (
    <p role="status" className="flex items-center gap-2 text-sm text-muted-foreground">
      <Loader2 className="size-4 animate-spin" aria-hidden />
      {children}
    </p>
  );
}

/** What a citation of a test answer needs to be opened and named: the base's own citations and an agent's both give it. */
interface Opens {
  n: number;
  title: string;
  documentId?: string | null;
  page?: number | null;
  pieceNumber?: number | null;
  version?: string | null;
}

const openLabel = (c: Opens) => `Citation ${c.n}: open the chunk in ${c.title}`;
const press = (c: Opens, onOpen: OpenDocument) => () => {
  const at = citedPassage(c);
  if (at) onOpen(at.id, at.page, at.piece);
};

/** A marker in an answer: a control that opens the cited passage in place, or the marker as text when it names no document. */
function Marker({ citation: c, n, onOpen }: { citation: Opens | undefined; n: number; onOpen: OpenDocument }) {
  if (!c || !citedPassage(c)) return <span className="text-xs text-muted-foreground">[{n}]</span>;
  return (
    <button
      type="button"
      className="-ml-1 cursor-pointer rounded-sm px-0.5 align-super text-xs leading-none text-muted-foreground tabular-nums hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      aria-label={openLabel(c)}
      data-testid="pg-marker"
      onClick={press(c, onOpen)}
    >
      {c.n}
    </button>
  );
}

/** An answer's words with each marker drawn as its citation's control, by the renderer chat answers use. */
function AnswerText({ text, citations, onOpen }: { text: string; citations: Opens[]; onOpen: OpenDocument }) {
  const marker = React.useCallback((n: number) => <Marker citation={citations.find((c) => c.n === n)} n={n} onOpen={onOpen} />, [citations, onOpen]);
  return <ChatResponse text={text} renderCitation={marker} citations={citations.length} />;
}

/** One entry of the list under an answer: its number and where it is, opening the passage when it names a document. */
function Entry({ citation: c, onOpen, children }: { citation: Opens; onOpen: OpenDocument; children: React.ReactNode }) {
  if (!citedPassage(c)) return <span>{children}</span>;
  return (
    <button
      type="button"
      className="cursor-pointer rounded-sm py-1 text-left underline-offset-4 hover:text-foreground hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none"
      aria-label={openLabel(c)}
      data-testid="pg-citation-link"
      onClick={press(c, onOpen)}
    >
      {children}
    </button>
  );
}

/** The answer the base itself writes from the pieces (shape answer_with_citations), as the query route returns it. */
export function WrittenAnswer({ result: r, onOpen }: { result: PlaygroundAnswer; onOpen: OpenDocument }) {
  const cited = new Set([...r.answer.matchAll(/\[(\d{1,2})\]/g)].map((m) => Number(m[1])));
  const shown = r.citations.filter((c) => cited.has(c.n));
  return (
    <Section title="Answer">
      <div className="flex flex-col gap-3" data-testid="pg-base-answer">
        <AnswerText text={r.answer} citations={r.citations} onOpen={onOpen} />
        {shown.length > 0 && (
          <ol className="flex flex-wrap gap-x-4 text-xs text-muted-foreground" aria-label="Sources">
            {shown.map((c) => (
              <li key={c.n}>
                <Entry citation={c} onOpen={onOpen}>
                  <span className="tabular-nums">{c.n}</span> {c.title}
                  {c.section && c.section !== c.title ? ` › ${c.section}` : ''}
                  {c.page ? ` · ${pagesOf(c.page, c.pageEnd)}` : ''}
                </Entry>
                {c.readBy && c.readBy !== 'text' && <span data-testid="pg-read-by"> · {readByWords(c.readBy)}</span>}
              </li>
            ))}
          </ol>
        )}
      </div>
    </Section>
  );
}

/** A piece's words cut to two lines, with a way to read the rest. */
function Quote({ text, source }: { text: string; source: string }) {
  const [open, setOpen] = React.useState(false);
  const long = text.length > 220;
  return (
    <span className="flex flex-col items-start gap-1">
      <span className={open ? undefined : 'line-clamp-2'}>
        “{open || !long ? text : `${text.slice(0, 220)}…`}” · {source}
      </span>
      {long && (
        <button type="button" className="text-xs underline underline-offset-4" aria-expanded={open} data-testid="pg-quote-toggle" onClick={() => setOpen(!open)}>
          {open ? 'Show less' : 'Show the whole chunk'}
        </button>
      )}
    </span>
  );
}

export function AgentAnswer({ answer: a, onOpen }: { answer: AgentTestTurn; onOpen: OpenDocument }) {
  // A citation keeps the number the reply cites it by; a reply from before the number was returned falls back to its place.
  const citations: (Opens & AgentTestTurn['citations'][number])[] = a.citations.map((c, i) => ({ ...c, n: c.n ?? i + 1, title: c.source }));
  return (
    <div className="flex flex-col gap-3" data-testid="pg-answer">
      {a.wouldPause && (
        <Alert>
          <AlertDescription>In production this turn would pause at {a.wouldPause.gate} for {a.wouldPause.reviewers}.</AlertDescription>
        </Alert>
      )}
      <AnswerText text={a.reply} citations={citations} onOpen={onOpen} />
      {citations.length > 0 && (
        <ol className="flex flex-col gap-1.5 text-xs text-muted-foreground" aria-label="Sources">
          {citations.map((c) => (
            <li key={c.n} className="flex flex-col items-start gap-0.5">
              <span>
                <Entry citation={c} onOpen={onOpen}>
                  <span className="tabular-nums">{citedPassage(c) ? c.n : `[${c.n}]`}</span> {c.source}
                  {c.section && c.section !== c.source ? ` › ${c.section}` : ''}
                  {c.page ? ` · page ${c.page}` : ''}
                </Entry>
                {c.kbName ? <span> · {c.kbName}</span> : null}
              </span>
              {c.quote && <span className="italic">“{c.quote}”</span>}
            </li>
          ))}
        </ol>
      )}
      {a.toolCalls.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5 text-xs">
          <Bot className="size-3.5 text-muted-foreground" />
          {a.toolCalls.map((c, i) => (
            <Badge key={i} variant="outline" className="font-mono text-[11px] font-normal">
              {c.name}
              {c.status && c.status !== 'ok' ? ` · ${c.status}` : ''}
            </Badge>
          ))}
        </div>
      )}
    </div>
  );
}

const TONE = {
  strong: 'border-success/40 bg-success/10 text-success-text',
  middling: 'border-warning/40 bg-warning/10 text-warning-text',
  weak: 'border-destructive/40 bg-destructive/10 text-destructive-text',
};

/** How strong a match is, as a coloured share; what decided its place (rerank score or rank, and each lane's score) is its title. */
function Relevance({ share, detail, testId = 'pg-piece-score' }: { share: number | null; detail?: string; testId?: string }) {
  if (share === null) return null;
  return (
    <Badge variant="outline" className={`font-mono tabular-nums ${TONE[relevanceTone(share)]}`} title={detail || undefined} data-testid={testId}>
      {pct(share)}
    </Badge>
  );
}

/**
 * The pieces the search returned, best first, each with its document, place and score. The score shown is the one that
 * set the piece's place (`passageScore`), since the fused rank score is only for ordering; the link opens the document
 * at the passage.
 */
function PiecesUsed({ result }: { result: PlaygroundAnswer }) {
  const pieces = result.chunks ?? [];
  // The reply lists the same passages twice, in the same order: `passages` holds each one's page, number and scores.
  const found = (n: number) => result.passages?.[n];
  return (
    <Rows className="rounded-md border" testId="pg-pieces">
          {pieces.map((c, n) => (
            <Row
              key={c.chunkId}
              wrap
              leading={<span className="flex size-6 items-center justify-center rounded-full bg-muted text-xs tabular-nums" aria-hidden>{n + 1}</span>}
              title={
                <Link href={documentHref(c.documentId, found(n)?.page ?? undefined, found(n)?.pieceNumber ?? undefined)} onClick={keepOpen} className="underline underline-offset-4" data-testid="pg-piece-link">
                  {c.documentTitle} <span className="text-muted-foreground">{c.location ? ` · ${c.location}` : ''}{c.readBy && c.readBy !== 'text' ? ` · ${readByWords(c.readBy)}` : ''}</span>
                </Link>
              }
              description={<Quote text={c.text} source={c.sourceName} />}
              trailing={
                <span className="flex items-center gap-1.5">
                  {c.cited && (
                    <Badge variant="secondary" data-testid="pg-piece-cited">
                      Cited
                    </Badge>
                  )}
                  {found(n)?.trust && (
                    <Badge variant="outline" data-testid="pg-piece-trust">
                      {found(n)?.trust === 'high' ? 'High trust' : 'Low trust'}
                    </Badge>
                  )}
                  <Relevance share={relevance(found(n) ?? c)} detail={[`${passageScore(found(n) ?? c, n + 1).label} ${passageScore(found(n) ?? c, n + 1).value}`, passageScore(found(n) ?? c, n + 1).detail].filter(Boolean).join(' · ')} />
                </span>
              }
            />
      ))}
    </Rows>
  );
}
