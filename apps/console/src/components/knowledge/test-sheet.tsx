'use client';

import * as React from 'react';
import Link from 'next/link';
import { Bot, Copy, FileText, FlaskConical, Loader2, Send } from 'lucide-react';
import { toast } from 'sonner';

import { SearchTrace, stepReason } from '@/components/knowledge/search-trace';
import { LoadingButton } from '@/components/shared/loading-button';
import { Row, Rows, Section } from '@/components/shared/surface';
import { Alert, AlertDescription } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { follow, isLive, keepOpen as markOpen, useKeptTurns } from '@/components/knowledge/ask-memory';
import { documentHref } from '@/components/knowledge/document-sheet';
import { type PassageScore, passageScore } from '@/components/knowledge/passage-score';
import { noAnswerReason } from '@/components/knowledge/no-answer-reason';
import { plainFailure } from '@/components/knowledge/plain-failure';
import { sameAnswer } from '@/components/knowledge/same-answer';
import { useAgentsCiting, useAgentTurn, useKbQuery } from '@/hooks/knowledge-queries';
import { useCanBuild } from '@/hooks/me-queries';
import { ms, plural } from '@/lib/format';
import { TRACE_WORDS } from '@/lib/knowledge-words';
import type { AgentTestTurn } from '@/lib/types/domain';
import type { KnowledgeBaseDetail, PlaygroundAnswer } from '@/lib/types/knowledge';

interface Turn {
  id: string;
  question: string;
  agent?: { id: string; name: string };
  search?: PlaygroundAnswer;
  searchError?: string;
  answer?: AgentTestTurn;
  answerError?: string;
}

/** The history-entry key the base's page reads to reopen the sheet when the person comes Back from a cited page. */
export const REOPEN_TEST = 'kbTestOpen';
const keepOpen = () => markOpen(REOPEN_TEST);
const NO_AGENT = 'none';
/** How a cited page was read, for the line under an answer: the model's pictures are marked so they are checked. */
const readByWords = (r: string) => (r === 'model' ? 'Read by a model' : r === 'ocr' ? 'Text read from the page' : 'Text');
const ALL = 'all';

/**
 * Test a knowledge base from any of its tabs: ask a question, optionally narrowed to one collection, and see the pieces
 * the search used with their scores, the search trace, and an agent's answer. The search comes from kb-service's query
 * route; the answer from one test turn of an agent citing this base, so what is shown is what that agent would say.
 * With nothing found, the base's own no-answer message is shown. Nothing is saved.
 */
export function TestSheet({ kb, open, onOpenChange, initial }: { kb: KnowledgeBaseDetail; open: boolean; onOpenChange: (o: boolean) => void; initial?: string }) {
  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent className="w-full gap-0 sm:max-w-2xl" data-testid="kb-test-sheet">
        <SheetHeader className="border-b">
          <SheetTitle className="flex items-center gap-2">
            <FlaskConical className="size-4" /> Test {kb.name}
          </SheetTitle>
          <SheetDescription>Searches the index the same way an agent would. Nothing is saved.</SheetDescription>
        </SheetHeader>
        <div className="min-h-0 flex-1 overflow-y-auto p-4">{open && <TestPanel kb={kb} initial={initial} />}</div>
      </SheetContent>
    </Sheet>
  );
}

function TestPanel({ kb, initial = '' }: { kb: KnowledgeBaseDetail; initial?: string }) {
  const query = useKbQuery(kb.id);
  const turn = useAgentTurn();
  // A test turn is an agent edit at agents-service (Builder or Admin); anyone else sees the search only.
  const canTest = useCanBuild('agents');
  const agents = useAgentsCiting(kb.id, canTest);
  const [agentId, setAgentId] = React.useState<string>(NO_AGENT);
  const [collection, setCollection] = React.useState<string>(ALL);
  // The base's scope, or with none, the collections its sources write, both on its detail.
  const collections = kb.collections.length ? kb.collections : [...new Set(kb.attached.map((a) => a.source.collection).filter(Boolean))].sort();
  const [turns, setTurns, key] = useKeptTurns<Turn>(`kb-test-turns:${kb.id}`);
  const [input, setInput] = React.useState(initial);
  const endRef = React.useRef<HTMLDivElement>(null);
  const citing = canTest ? (agents.data ?? []) : [];
  React.useEffect(() => {
    if (agentId === NO_AGENT && citing.length) setAgentId(citing[0].id);
  }, [citing, agentId]);
  React.useEffect(() => {
    // From the second question on, the newest answer scrolls into view; the first leaves the form in sight.
    if (turns.length > 1) endRef.current?.scrollIntoView({ block: 'end' });
  }, [turns]);
  const busy = query.isPending || turn.isPending;
  const patch = (id: string, p: Partial<Turn>) => setTurns((ts) => ts.map((t) => (t.id === id ? { ...t, ...p } : t)));

  function ask(text: string) {
    const question = text.trim();
    if (!question || busy) return;
    const id = `q_${Date.now()}`;
    const agent = citing.find((a) => a.id === agentId);
    setInput('');
    setTurns((ts) => [...ts, { id, question, agent }]);
    // mutateAsync, not mutate's own callbacks: those stop once the sheet closes, and the result must still reach the turn.
    follow(key, id, query.mutateAsync({ question, ...(collection !== ALL ? { collection } : {}) })).then(
      (search) => patch(id, { search }),
      () => {
        patch(id, { searchError: plainFailure('The search') });
        setInput((cur) => cur || question);
      },
    );
    if (agent)
      follow(key, `${id}:agent`, turn.mutateAsync({ agentId: agent.id, message: question })).then(
        (answer) => patch(id, { answer }),
        () => patch(id, { answerError: plainFailure('The agent’s answer') }),
      );
  }
  // A turn sent before a reload has no request running any more, so it is shown as failed with Try again.
  const LOST = 'The answer did not arrive before the page was reloaded.';
  const searchError = (t: Turn) => t.searchError ?? (!t.search && !isLive(key, t.id) ? LOST : undefined);
  const answerError = (t: Turn) => t.answerError ?? (t.agent && !t.answer && !isLive(key, `${t.id}:agent`) ? LOST : undefined);

  return (
    <div className="flex min-w-0 flex-col gap-4" data-testid="kb-playground">
      <form
        className="flex flex-col gap-3"
        onSubmit={(e) => {
          e.preventDefault();
          ask(input);
        }}
      >
        <div className="flex flex-col gap-1">
          <label htmlFor="pg-question" className="text-xs text-muted-foreground">
            Question
          </label>
          <Input id="pg-question" value={input} onChange={(e) => setInput(e.target.value)} placeholder="e.g. how long do I have to dispute a card charge?" />
        </div>
        {canTest && (
        <div className="flex flex-col gap-1">
          <label htmlFor="pg-agent" className="text-xs text-muted-foreground">
            As agent
          </label>
          <Select value={agentId} onValueChange={setAgentId} disabled={!citing.length}>
            <SelectTrigger id="pg-agent" className="w-56" data-testid="pg-agent">
              <SelectValue placeholder={agents.isPending ? 'Loading agents…' : 'No agent cites it'} />
            </SelectTrigger>
            <SelectContent>
              {citing.map((a) => (
                <SelectItem key={a.id} value={a.id}>
                  {a.name}
                </SelectItem>
              ))}
              {!citing.length && (
                <SelectItem value={NO_AGENT} disabled>
                  No agent cites this base
                </SelectItem>
              )}
            </SelectContent>
          </Select>
        </div>
        )}
        <div className="flex flex-col gap-1">
          <label htmlFor="pg-collection" className="text-xs text-muted-foreground">
            Collection
          </label>
          <Select value={collection} onValueChange={setCollection}>
            <SelectTrigger id="pg-collection" className="w-56" data-testid="pg-collection">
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
        </div>
        <LoadingButton type="submit" disabled={!input.trim()} isLoading={busy} loadingText="Asking…" data-testid="pg-ask">
          <Send className="size-4" /> Ask
        </LoadingButton>
      </form>
      {agents.isError && <p className="text-xs text-destructive-text">Couldn’t list the agents citing this base: {agents.error.message}</p>}
      {!canTest && <p className="text-xs text-muted-foreground">An agent’s answer needs a Builder or Admin of this team to run its test turn, so only the search is shown.</p>}
      {canTest && !agents.isPending && !agents.isError && !citing.length && (
        <p className="text-xs text-muted-foreground">
          No agent in this team cites {kb.name}, so only the search is shown. Give an agent this knowledge base on its page under{' '}
          <Link href="/build/agents" className="underline underline-offset-4">
            Agents
          </Link>{' '}
          to see its answer here.
        </p>
      )}

      {turns.length === 0 && kb.suggestedQuestions.length > 0 && (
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

      {turns.map((t) => (
        <div key={t.id} className="flex flex-col gap-3" data-testid="pg-turn">
          <p className="text-sm font-medium">{t.question}</p>
          {t.agent && (
            <Section title={`Answer · from ${t.agent.name}`} description={t.answer ? `${t.answer.citations.length ? `${plural(t.answer.citations.length, 'citation')} · ` : ''}${ms(t.answer.tookMs)}` : undefined}>
              {answerError(t) ? (
                <p className="text-sm text-destructive-text">{answerError(t)}</p>
              ) : !t.answer ? (
                <Working>{t.agent.name} is answering…</Working>
              ) : (
                <AgentAnswer answer={t.answer} />
              )}
            </Section>
          )}
          {searchError(t) ? (
            <Alert variant="destructive" data-testid="pg-search-failed">
              <AlertDescription className="flex flex-col items-start gap-2">
                {searchError(t)}
                <Button size="sm" variant="outline" disabled={busy} data-testid="pg-try-again" onClick={() => ask(t.question)}>
                  Try again
                </Button>
              </AlertDescription>
            </Alert>
          ) : !t.search ? (
            <Working>Searching {kb.name}…</Working>
          ) : (
            <>
              {t.search.noAnswer && (
                <Section title="Answer" description={noAnswerReason(t.search.chunks?.length ?? 0)}>
                  <p className="text-sm" data-testid="pg-no-answer">
                    {t.search.answer}
                  </p>
                </Section>
              )}
              {/* When the agent said the same as the base, the base's copy is left out so one answer is not read twice. */}
              {!t.search.noAnswer && t.search.shape === 'answer_with_citations' && !sameAnswer(t.answer?.reply, t.search.answer) && <WrittenAnswer result={t.search} />}
              {!t.search.noAnswer && t.search.answerSkipped && (
                <Alert data-testid="pg-answer-skipped">
                  <AlertDescription>No answer was written, so the passages are shown: {stepReason(t.search.answerSkipped)}.</AlertDescription>
                </Alert>
              )}
              <PiecesUsed result={t.search} />
              <Section title="Search trace" description="What the search did, before any agent reads it" flush>
                <div className="p-3">
                  <SearchTrace result={t.search} settings={kb.retrieval} />
                </div>
              </Section>
            </>
          )}
        </div>
      ))}
      <div ref={endRef} />
    </div>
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

/** The answer the base itself writes from the pieces (shape answer_with_citations), as the query route returns it. */
function WrittenAnswer({ result: r }: { result: PlaygroundAnswer }) {
  const cited = new Set([...r.answer.matchAll(/\[(\d{1,2})\]/g)].map((m) => Number(m[1])));
  const shown = r.citations.filter((c) => cited.has(c.n));
  return (
    <Section title="Answer · written by this base" description={`${shown.length ? `${plural(shown.length, 'citation')} · ` : ''}${ms(r.synthesisMs)}`}>
      <div className="flex flex-col gap-3" data-testid="pg-base-answer">
        <p className="text-sm leading-relaxed whitespace-pre-wrap">{r.answer}</p>
        {shown.length > 0 && (
          <ol className="flex flex-col gap-1.5 text-xs">
            {shown.map((c) => (
              <li key={c.n}>
                <Link href={documentHref(c.documentId, c.page)} onClick={keepOpen} className="underline underline-offset-4" data-testid="pg-citation-link">
                  <span className="font-mono">[{c.n}]</span> {c.title} › {c.section}
                  {c.page ? ` · page ${c.page}` : ''}
                </Link>
                {c.readBy && <span className="text-muted-foreground" data-testid="pg-read-by"> · {readByWords(c.readBy)}</span>}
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
          {open ? 'Show less' : 'Show the whole passage'}
        </button>
      )}
    </span>
  );
}

function AgentAnswer({ answer: a }: { answer: AgentTestTurn }) {
  return (
    <div className="flex flex-col gap-3" data-testid="pg-answer">
      {a.wouldPause && (
        <Alert>
          <AlertDescription>In production this turn would pause at {a.wouldPause.gate} for {a.wouldPause.reviewers}.</AlertDescription>
        </Alert>
      )}
      <p className="text-sm leading-relaxed whitespace-pre-wrap">{a.reply}</p>
      {a.citations.length > 0 && (
        <ol className="flex flex-col gap-1.5 text-xs">
          {a.citations.map((c, i) => (
            <li key={i} className="flex flex-col gap-0.5">
              <span>
                <span className="font-mono">[{i + 1}]</span> {c.source} › {c.section}
                {c.page ? ` · page ${c.page}` : ''}
                {c.kbName ? <span className="text-muted-foreground"> · {c.kbName}</span> : null}
              </span>
              {c.quote && <span className="text-muted-foreground italic">“{c.quote}”</span>}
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

/** The score that set a passage's place, with what it is: a rerank score of 10, or the passage's rank. */
function Decided({ shown }: { shown: PassageScore }) {
  return (
    <span className="text-xs whitespace-nowrap text-muted-foreground" title={shown.detail || undefined} data-testid="pg-piece-score">
      {shown.label} <span className="font-mono text-foreground tabular-nums">{shown.value}</span>
    </span>
  );
}

/**
 * The pieces the search returned, best first, each with its document, place and score; Copy as JSON gives them all. The
 * score shown is the one that set the piece's place (`passageScore`), since the fused rank score is only for ordering;
 * the link opens the document at the passage.
 */
function PiecesUsed({ result }: { result: PlaygroundAnswer }) {
  const pieces = result.chunks ?? [];
  // The reply lists the same passages twice, in the same order: `passages` holds each one's page, number and scores.
  const found = (n: number) => result.passages?.[n];
  const lanes = result.lanes?.ran.length ? ` · ${result.lanes.ran.join(' and ')}` : '';
  return (
    <Section
      title={TRACE_WORDS.passagesHeading}
      description={`${plural(pieces.length, 'passage')}${lanes} · ${ms(result.retrievalMs)}`}
      flush
      actions={
        pieces.length > 0 && (
          <Button
            variant="ghost"
            size="sm"
            onClick={() => void navigator.clipboard.writeText(JSON.stringify(pieces, null, 2)).then(() => toast.success('Copied the passages as JSON'))}
            data-testid="pg-copy-json"
          >
            <Copy className="size-3.5" /> Copy as JSON
          </Button>
        )
      }
    >
      {pieces.length === 0 ? (
        <p className="p-4 text-sm text-muted-foreground">Nothing matched the question closely enough. Add documents that cover it, or let weaker matches through in Settings.</p>
      ) : (
        <Rows testId="pg-pieces">
          {pieces.map((c, n) => (
            <Row
              key={c.chunkId}
              leading={<FileText className="size-4 text-muted-foreground" />}
              title={
                <Link href={documentHref(c.documentId, found(n)?.page ?? undefined, found(n)?.pieceNumber ?? undefined)} onClick={keepOpen} className="underline underline-offset-4" data-testid="pg-piece-link">
                  {c.documentTitle} <span className="text-muted-foreground">· {c.version}{c.location ? ` · ${c.location}` : ''}{c.readBy && c.readBy !== 'text' ? ` · ${readByWords(c.readBy)}` : ''}</span>
                </Link>
              }
              description={<Quote text={c.text} source={c.sourceName} />}
              trailing={<Decided shown={passageScore(found(n) ?? c, n + 1)} />}
            />
          ))}
        </Rows>
      )}
    </Section>
  );
}
