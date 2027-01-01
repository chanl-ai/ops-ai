'use client';

import * as React from 'react';
import Link from 'next/link';
import { AlertTriangle, Brain, ChevronRight, Copy, FileX2, ListTree, Paperclip, Pencil, RefreshCw, SearchX, ShieldAlert, Sparkles, Square, ThumbsDown, ThumbsUp, Users } from 'lucide-react';

import { ChatButton } from '@/components/shared/chat-button';
import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { ChatAction, ChatBubble, ChatResponse, ChatThinking } from '@/components/shared/chat-blocks';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Label } from '@/components/ui/label';
import { RadioGroup, RadioGroupItem } from '@/components/ui/radio-group';
import { Skeleton } from '@/components/ui/skeleton';
import { Textarea } from '@/components/ui/textarea';
import { useCan, useMyPermissions } from '@/hooks/me-queries';
import { bytes } from '@/lib/format';
import { modelRefusal, refusalReader } from '@/lib/model-refusals';
import { failureKindWords } from '@/lib/failure-words';
import { codeOf } from '@chanl-ai/ops-ai';
import { inviteAnswer } from '@/lib/invite-answer';
import { knowledgeSearch, searchedLine } from '@/lib/knowledge-search';
import { foldedLine, orderReply, partOf } from '@/lib/reply-order';
import { teamLoginLines } from '@/lib/login-words';
import { shown, shownMasked } from '@/lib/masked-values';
import { startedRun } from '@/lib/chat-run';
import { toKind } from '@/lib/widgets/kinds';
import type { ChatMessage, MessageFeedback, ToolCall, WidgetAction } from '@/lib/types/chat';
import { isLayoutPart, type MessagePart } from '@/lib/types/widgets';
import { cn } from '@/lib/utils';

import { CitationPopover, SourcesList, type OpenDocument } from './citation-popover';
import { DocumentCard, DocumentLineInReply, DocumentsInChat } from './document-card';
import { OpsCallCards, opsCards } from './ops-call-cards';
import { InviteCard } from './invite-card';
import { KnowledgeSearchLine } from './knowledge-search-line';
import { ToolCallCard } from './tool-call-card';
import { AccountChoiceCard, AppOffCard, ConnectionRequiredCard, accountChoice, appOffForTeam, connectionRequired } from './connection-required-card';
import { MemorySuggestion } from '@/components/memory/memory-suggestion';
import { rememberedLine } from '@/components/memory/remembered-line';
import { SkillChip } from '@/components/chat/skill-menu';
import { Suggestion, Suggestions } from '@/components/ai-elements/suggestion';
import { LayoutWidget } from './widget-layout';
import { isQuestion } from './question-card';
import { HandoffDivider, splitAtHandoffs, TurnBlocksView } from './turn-blocks';
import { pickRenderer } from './widget-registry';
import { WidgetView } from './widget-view';
import { ChatWidgetView } from './widgets';
import { wasNotRun } from '@/lib/tool-calls';
import { isWrite, savedNothing, unchangedWhy, writtenIn } from '@/lib/written/in-chat';

const FEEDBACK_REASONS = ['Wrong answer', 'Missing from the knowledge base', 'Cited the wrong document', 'Tool returned the wrong data', 'Not what I asked'];

/** `skill` names the skill picked from the / menu for this message, shown as its token before the text. */
export function UserMessage({ message, onEdit, disabled, skill }: { message: ChatMessage; onEdit?: (text: string) => void; disabled?: boolean; skill?: string }) {
  const [editing, setEditing] = React.useState(false);
  const [draft, setDraft] = React.useState(message.content);
  if (editing)
    return (
      <div className="ml-auto w-full max-w-[85%] space-y-2">
        <Textarea
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          rows={3}
          autoFocus
          aria-label="Edit message"
          placeholder="Your message"
          data-testid="chat-message-edit"
          onKeyDown={(e) => {
            if (e.key === 'Escape') setEditing(false);
          }}
        />
        <div className="flex justify-end gap-2">
          <ChatButton variant="outline" onClick={() => setEditing(false)}>
            Cancel
          </ChatButton>
          <ChatButton
            disabled={!draft.trim() || draft.trim() === message.content}
            onClick={() => {
              onEdit?.(draft.trim());
              setEditing(false);
            }}
          >
            Save and resend
          </ChatButton>
        </div>
        <p className="text-right text-xs text-muted-foreground">Everything after this message is replaced by the new answer.</p>
      </div>
    );
  return (
    <div className="flex flex-col items-end gap-1">
      {message.attachments?.map((a) => (
        <Link key={a.fileId} href={`/data/files/${encodeURIComponent(a.fileId)}`} className="inline-flex max-w-[85%] items-center gap-1 rounded-md border px-2 py-1 text-xs text-muted-foreground underline-offset-2 hover:underline" data-testid="chat-message-attachment">
          <Paperclip className="size-3 shrink-0" /> <span className="min-w-0 wrap-anywhere">{a.name} · {bytes(a.size)}</span>
        </Link>
      ))}
      <ChatBubble
        from="user"
        className="max-w-[85%]"
        actions={
          onEdit &&
          !disabled && (
            <ChatAction
              label="Edit and resend"
              onClick={() => {
                setDraft(message.content);
                setEditing(true);
              }}
            >
              <Pencil className="size-3.5" />
            </ChatAction>
          )
        }
      >
        {skill && (
          <span className="mb-1 block">
            <SkillChip label={skill} />
          </span>
        )}
        {message.content}
      </ChatBubble>
    </div>
  );
}

/** The way from a reply to the run that wrote it. */
function RunTrace({ href }: { href: string }) {
  return (
    <ChatButton asChild variant="outline" className="w-fit">
      <Link href={href} data-testid="run-trace">
        <ListTree className="size-3.5" /> Run trace
      </Link>
    </ChatButton>
  );
}

export function AssistantMessage({
  message: given,
  phaseLabel,
  streaming,
  readOnly,
  arriving,
  noAnswerHint,
  onOpenDocument,
  onCopy,
  onRegenerate,
  onRetry,
  onFeedback,
  onWidgetAction,
  onReply,
  onOpenTrace,
  runTraceHref,
  budgetCard,
  byline,
  skills,
  onOpenMemory,
  cardsReadOnly,
  followUps,
  asker = false,
}: {
  message: ChatMessage;
  /** The reader is the person this chat belongs to, whose calls these are. */
  asker?: boolean;
  /** The turn's next asks as chips; given for the conversation's latest reply only, so older turns offer none. */
  followUps?: string[];
  /** Draws Ops cards with Open and no buttons: the embedded chat, whose widget API serves no record routes. */
  cardsReadOnly?: boolean;
  /** Set while the reply is in flight and nothing has been written yet. */
  phaseLabel?: string;
  streaming?: boolean;
  readOnly?: boolean;
  /** Read-only only until this reply ends: the person may then act on its cards. */
  arriving?: boolean;
  noAnswerHint?: React.ReactNode;
  onOpenDocument: OpenDocument;
  onCopy: (text: string) => void;
  onRegenerate?: () => void;
  /** Runs a failed reply again from the call that failed; the Retry button shows when the service says the reply `canRetry`. */
  onRetry?: () => void;
  onFeedback?: (feedback: MessageFeedback | null) => void;
  onWidgetAction?: (widgetId: string, action: WidgetAction) => Promise<unknown>;
  /** Sends a widget button's reply as the person's next message; undefined in a read-only conversation. */
  onReply?: (text: string) => void;
  /** Opens how the cited passages were found: queries, filters, scores and precedence. */
  onOpenTrace?: (trace: NonNullable<ChatMessage['trace']>) => void;
  /** This turn's run trace: every step it took, its time and its cost. */
  runTraceHref?: string;
  /** The conversation's budget card when this turn paused on it; the page decides who may answer. */
  budgetCard?: React.ReactNode;
  /** Names the agent that wrote this reply, shown once a conversation has had more than one agent. */
  byline?: string;
  /** The skills this reply used, said behind the quiet line; always-on ones are left to the reply's details. */
  skills?: ChatMessage['skills'];
  /** Opens What I remember from the line saying what this reply saved; absent in someone else's chat. */
  onOpenMemory?: () => void;
}) {
  // One place for the whole reply: its text, cards, widgets and tool inputs read a masked value as hidden in words.
  // What a click sends back (a form's values, a button's reply) is left as written, and the account a person picks is
  // read from `given`: the words stand for a value the services must still see as masked.
  const message = React.useMemo(() => shownMasked(given), [given]);
  const asGiven = (c: ToolCall) => given.toolCalls?.find((x) => x.id === c.id) ?? c;
  const [feedbackOpen, setFeedbackOpen] = React.useState(false);
  const [reason, setReason] = React.useState(FEEDBACK_REASONS[0]);
  const [comment, setComment] = React.useState('');
  const cites = message.citations ?? [];
  const renderCitation = (n: number) => {
    const c = cites.find((x) => x.n === n);
    return c ? <CitationPopover citation={c} onOpenDocument={onOpenDocument} onOpenTrace={message.trace && onOpenTrace ? () => onOpenTrace(message.trace!) : undefined} /> : null;
  };
  const settled = !streaming && !phaseLabel;
  // A knowledge base also holds back an answer that cites none of its passages, so the reply's own search may have found some.
  const foundDocuments = !!message.toolCalls?.some((c) => !!knowledgeSearch(c)?.documents.length);
  // The server says this for an ask about a chosen part; for the rest the reply's own calls say it.
  const unchanged = message.documentUnchanged || savedNothing(message);
  // A refused model call reads by its code, worded for whether this reader manages settings; live and on reload alike.
  // Undefined while permissions load; the wording then waits rather than guessing the reader is a member. A failed
  // permissions request never answers, so it reads as a member rather than leaving the placeholder up.
  const managesSettings = refusalReader(useCan('settings', 'manage'), useMyPermissions().isError);
  const refusal = message.error ? modelRefusal(message.errorCode, managesSettings, message.error) : undefined;
  // Kind and retryable from the stream's error event; on reload from the stored code, through the one code table.
  const failed = message.error ? codeOf(message.errorCode) : undefined;
  const failKind = message.errorKind ?? failed?.kind ?? 'internal';
  // A failed reply the service cannot run again in place (one drawn after an approval or a budget answer) is asked
  // again instead, when its failure is one that clears.
  const mayRegenerate = message.errorRetryable ?? failed?.retryable ?? false;
  // A listed refusal has its own words for the reader; anything else is worded by its kind, never by its exception text.
  const failText = message.pageError?.text ?? (refusal && (refusal.own || !refusal.code) ? refusal.text : `${failureKindWords(failKind, 'reply')}.`);
  // What the reply suggests keeping asks its own line; what it kept, or anyone else's suggestion, is told in one line.
  const suggested = (message.remembered ?? []).filter((r) => r.status === 'suggested' && !!r.value);
  const kept = (message.remembered ?? []).filter((r) => !suggested.includes(r));
  const isCard = (c: ToolCall) => !!c.gated || !!connectionRequired(c) || !!appOffForTeam(c) || !!accountChoice(c) || !!opsCards(c) || !!inviteAnswer(c) || !!startedRun(c);
  // What the reply wrote is a card of its own, and the calls that wrote it are not listed as steps.
  const written = React.useContext(DocumentsInChat) ? writtenIn(message) : [];
  // An invite's card says its result in words, in place of the part the reply drew for the call.
  const invites = new Set((message.toolCalls ?? []).filter((c) => inviteAnswer(c)).map((c) => partOf(c.id)));
  // A call its app asks about first waits for the person who asked, as the card under it does.
  const ownAnswer = message.widgets?.find((w) => w.kind === 'approval' && w.askFirst && w.state === 'pending');
  const askedFirst = ownAnswer?.kind === 'approval' ? (ownAnswer.canDecide === false ? 'asker' : 'you') : undefined;
  // What asks the person something, or what the reply wrote, comes first; its tables and charts back that up.
  const asked = !!message.widgets?.some((w) => w.kind === 'form' && isQuestion(w));
  const aside = written.length > 0 || asked;
  const used = (skills ?? []).filter((s) => s.how !== 'always' && s.matched !== 'Always on');
  const isRecord = (p: MessagePart) => !isLayoutPart(p) && toKind(pickRenderer(p), p.hint).type === 'entity';
  const drawn = (message.parts ?? []).filter((p) => !invites.has(p.id));
  // A record behind a question or a document only backs it up: it waits behind the quiet line.
  const records = aside ? drawn.filter(isRecord) : [];
  const calls = (message.toolCalls ?? []).filter((c) => !wasNotRun(c) && !(written.length && isWrite(c)));
  const ordered = orderReply(calls, drawn.filter((p) => !records.includes(p)), isCard, used.length > 0 || records.length > 0);
  // Whose login ran: behind the quiet line, or in the row of a call that stands alone.
  const isRow = (c: ToolCall) => !isCard(c) || (!!c.gated && !startedRun(c));
  const logins = teamLoginLines(ordered.folded.concat(ordered.shown.filter((c) => !isRow(c))));
  const renderPart = (p: MessagePart) =>
    isLayoutPart(p) ? <LayoutWidget key={p.id} part={p} onReply={readOnly ? undefined : onReply} /> : <WidgetView key={p.id} part={p} aside={aside} />;

  return (
    <div className="group flex flex-col gap-2">
      {byline && (
        <span className="text-xs font-medium text-muted-foreground" data-testid="reply-agent">
          {byline}
        </span>
      )}
      {/* The plan first, then one quiet line that opens to the skill, the plain calls and whose login they ran as, then
          the cards, then the text. Calls the
          reply's limits stopped before they ran did nothing; the call log still lists them. */}
      {message.turn && <TurnBlocksView turn={message.turn} stopped={!!message.stopped} planShown={!!ordered.plan} />}
      {ordered.plan && renderPart(ordered.plan)}
      {(ordered.folded.length > 0 || used.length > 0 || records.length > 0 || logins.length > 0) && (
        <HowItWent calls={ordered.folded} beside={ordered.shown} askedFirst={askedFirst} skills={used} logins={logins} onOpenDocument={onOpenDocument}>
          {records.map(renderPart)}
        </HowItWent>
      )}
      {ordered.shown.map((c) => {
        const cards = opsCards(c);
        const need = connectionRequired(c);
        if (need) return <ConnectionRequiredCard key={c.id} call={c} need={need} onReply={readOnly ? undefined : onReply} />;
        const off = appOffForTeam(c);
        if (off) return <AppOffCard key={c.id} call={c} off={off} readOnly={readOnly} />;
        const choice = accountChoice(asGiven(c));
        if (choice) return <AccountChoiceCard key={c.id} call={c} choice={choice} onReply={readOnly ? undefined : onReply} />;
        const invite = inviteAnswer(asGiven(c));
        if (invite) return <InviteCard key={c.id} call={c} answer={invite} asker={asker} />;
        const search = knowledgeSearch(c);
        if (search) return <KnowledgeSearchLine key={c.id} search={search} onOpenDocument={onOpenDocument} />;
        return cards ? <OpsCallCards key={c.id} call={c} cards={cards} readOnly={cardsReadOnly} /> : <ToolCallCard key={c.id} call={c} askedFirst={askedFirst} login />;
      })}
      {written.map((w, i) => (
        <DocumentLineInReply key={w.id ?? i} item={w} turnId={message.turnId} />
      ))}
      {message.widgets?.map((w) => (
        <ChatWidgetView key={w.id} widget={w} onAction={readOnly || !onWidgetAction ? undefined : (a) => onWidgetAction(w.id, a)} arriving={arriving} />
      ))}
      {ordered.parts.map(renderPart)}

      {phaseLabel && !message.content ? (
        <ChatThinking label={phaseLabel} />
      ) : message.content && message.turn?.handoffs?.length ? (
        splitAtHandoffs(message.content, message.turn.handoffs).map((seg, i, all) => (
          <React.Fragment key={seg.from?.at ?? 'first'}>
            {seg.from && (
              <>
                <HandoffDivider handoff={seg.from} />
                <span className="text-xs font-medium text-muted-foreground" data-testid="reply-agent">
                  {seg.from.toName}
                </span>
              </>
            )}
            {seg.text.trim() && <ChatResponse text={seg.text} renderCitation={renderCitation} streaming={streaming && i === all.length - 1} citations={cites.length} />}
          </React.Fragment>
        ))
      ) : message.content ? (
        <ChatResponse text={message.content} renderCitation={renderCitation} streaming={streaming} citations={cites.length} />
      ) : null}
      {written.map((w) => w.id && <DocumentCard key={w.id} item={w} />)}

      {/* Set when nothing matched and when a base withheld an uncited answer over chunks that did match, so the note
          claims neither. Such a reply is often a full answer (a question back, a plan) and keeps its formatting. */}
      {message.noAnswer && settled && (
        <div className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <SearchX className="size-3.5 shrink-0" />
          <span>{foundDocuments ? 'The documents found did not give an answer.' : 'The knowledge searched did not support an answer.'}</span>
          {!foundDocuments && noAnswerHint}
        </div>
      )}

      {settled && cites.length > 0 && <SourcesList citations={cites} onOpenDocument={onOpenDocument} />}
      {settled && message.trace && onOpenTrace && (
        <ChatButton type="button" variant="outline" className="h-auto min-h-7 w-fit max-w-full py-1 text-left whitespace-normal" onClick={() => onOpenTrace(message.trace!)}>
          <ListTree /> How this was found · {message.trace.candidates.filter((c) => c.outcome === 'returned').length} of {message.trace.searched} passages
          {message.trace.precedence.length ? ` · ${message.trace.precedence.length} precedence ${message.trace.precedence.length === 1 ? 'decision' : 'decisions'}` : ''}
        </ChatButton>
      )}

      {/* A reply with no row of actions (it failed, or wrote nothing) still shows where to look. Not under a question on a
          phone: nothing hides there without a mouse, so an interview would have this row after every question. */}
      {settled && runTraceHref && (message.error || !message.content) && (
        <div className={message.error ? undefined : cn('-mt-1 -mb-3 opacity-100 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100', asked && 'max-md:hidden')}>
          <RunTrace href={runTraceHref} />
        </div>
      )}

      {settled && onReply && !readOnly && !!followUps?.length && (
        <Suggestions data-testid="follow-ups" className="flex-wrap">
          {followUps.slice(0, 3).map((f) => (
            <Suggestion key={f} suggestion={f} onClick={() => onReply(f)} className="h-7 rounded-full px-3 text-xs font-normal" data-testid="follow-up">{shown(f)}</Suggestion>
          ))}
        </Suggestions>
      )}

      {kept.length && settled ? (
        <p className="flex flex-wrap items-center gap-1.5 text-xs text-muted-foreground" data-testid="saved-to-memory">
          <Brain className="size-3" />
          {rememberedLine(kept)}
          {onOpenMemory && (
            <ChatButton type="button" variant="outline" onClick={onOpenMemory} data-testid="open-memory">
              What I remember
            </ChatButton>
          )}
        </p>
      ) : null}
      {settled && !readOnly && suggested.map((r) => <MemorySuggestion key={r.id} item={r} />)}

      {message.guardrail && settled && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground" data-testid="guardrail-refusal">
          <ShieldAlert className="size-3" />
          {{ before: 'Not answered', after: 'Answer withdrawn', corrected: 'Answer rewritten' }[message.guardrail.when]}: {message.guardrail.name} v{message.guardrail.version} blocks “{message.guardrail.topic}”.
        </p>
      )}

      {message.guardrailAudit?.length && settled ? (
        // Present only for a reader the roles grid lets view the audit: what the guardrail kept or took back.
        <Collapsible data-testid="guardrail-audit">
          <CollapsibleTrigger asChild>
            <ChatButton variant="outline">
              <ShieldAlert className="size-3" /> Audit: what the guardrail {message.guardrailAudit.some((a) => a.kind === 'retracted') ? 'took back' : 'kept back'}
            </ChatButton>
          </CollapsibleTrigger>
          <CollapsibleContent className="space-y-2 pt-1">
            {message.guardrailAudit.map((a, i) => (
              <div key={i} className="rounded-md border bg-muted/40 p-2 text-xs">
                <p className="text-muted-foreground">
                  {a.kind === 'retracted' ? 'Shown, then withdrawn' : 'Never shown'}
                  {a.guardrail ? ` · ${a.guardrail.name} v${a.guardrail.version} · “${a.guardrail.topic}”` : ''}
                  {a.at ? ` · ${new Date(a.at).toLocaleString()}` : ''}
                </p>
                <p className="mt-1 whitespace-pre-wrap break-words">{a.text}</p>
              </div>
            ))}
          </CollapsibleContent>
        </Collapsible>
      ) : null}

      {budgetCard}

      {message.stopped && settled && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground">
          <Square className="size-3" /> {message.content.trim() ? 'Stopped. The answer above is what arrived before you stopped it.' : 'Stopped.'}
        </p>
      )}

      {(unchanged || message.documentUnchangedReason) && settled && (
        <p className="flex items-center gap-1.5 text-xs text-muted-foreground" data-testid="reply-document-unchanged">
          <FileX2 className="size-3 shrink-0" aria-hidden />
          <span>
            {unchanged && 'No change made to the document'}
            {unchanged && message.documentUnchangedReason && '. '}
            {unchangedWhy(message.documentUnchangedReason)}
          </span>
        </p>
      )}

      {message.error && settled && (
        <Alert variant="destructive">
          <AlertTriangle className="size-4" />
          <AlertTitle>{message.pageError?.title ?? (message.content.trim() || message.widgets?.length || ordered.plan || ordered.parts.length || ordered.shown.some(isCard) ? 'The answer stopped part-way' : 'No answer came')}</AlertTitle>
          <AlertDescription className="space-y-2">
            {refusal?.pending ? (
              <Skeleton className="h-4 w-3/4" data-testid="reply-error-loading" />
            ) : (
              <p data-testid="reply-error">{failText}</p>
            )}
            {refusal?.code && (
              <details className="text-xs text-muted-foreground">
                <summary className="cursor-pointer">Details</summary>
                <span data-testid="reply-error-code">Code: {refusal.code}</span>
              </details>
            )}
            <div className="flex flex-wrap gap-2">
              {refusal?.fixAt && (
                <ChatButton variant="outline" className="border-destructive/40 text-foreground" asChild>
                  <Link href={refusal.fixAt}>Open Model providers</Link>
                </ChatButton>
              )}
              {!readOnly && (message.canRetry ? onRetry : mayRegenerate && onRegenerate) && (
                <ChatButton
                  variant="outline"
                  className="border-destructive/40 text-foreground"
                  onClick={message.canRetry ? onRetry : onRegenerate}
                >
                  <RefreshCw className="size-3.5" /> Retry
                </ChatButton>
              )}
            </div>
          </AlertDescription>
        </Alert>
      )}

      {settled && !message.error && message.content && (
        <div className="-mt-1 -mb-3 flex flex-wrap items-center gap-0.5 opacity-100 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100">
          <ChatAction label="Copy" onClick={() => onCopy(message.content.replace(/\s?\[\^?\d+\]/g, ''))}>
            <Copy className="size-3.5" />
          </ChatAction>
          {!readOnly && onRegenerate && (
            <ChatAction label="Regenerate" onClick={onRegenerate}>
              <RefreshCw className="size-3.5" />
            </ChatAction>
          )}
          {!readOnly && onFeedback && (
            <>
              <ChatAction label="Good answer" active={message.feedback?.rating === 'up'} onClick={() => onFeedback(message.feedback?.rating === 'up' ? null : { rating: 'up' })}>
                <ThumbsUp className="size-3.5" />
              </ChatAction>
              <ChatAction
                label={message.feedback?.rating === 'down' ? `Bad answer: ${message.feedback.reason ?? 'no reason'}` : 'Bad answer'}
                active={message.feedback?.rating === 'down'}
                onClick={() => (message.feedback?.rating === 'down' ? onFeedback(null) : setFeedbackOpen(true))}
              >
                <ThumbsDown className="size-3.5" />
              </ChatAction>
            </>
          )}
          {runTraceHref && <RunTrace href={runTraceHref} />}
        </div>
      )}
      {readOnly && message.feedback && (
        <p className="flex items-center gap-1 text-xs text-muted-foreground">
          {message.feedback.rating === 'up' ? <ThumbsUp className="size-3" /> : <ThumbsDown className="size-3" />} Rated {message.feedback.rating === 'up' ? 'helpful' : `not helpful${message.feedback.reason ? `: ${message.feedback.reason}` : ''}`}
        </p>
      )}

      <DialogShell
        open={feedbackOpen}
        onOpenChange={setFeedbackOpen}
        size="sm"
        title="What was wrong with this answer?"
        description="Feedback goes to the agent’s owner and shows in its test suite as a candidate case."
        footer={
          <>
            <Button variant="outline" onClick={() => setFeedbackOpen(false)}>
              Cancel
            </Button>
            <Button
              onClick={() => {
                onFeedback?.({ rating: 'down', reason: comment.trim() ? `${reason}: ${comment.trim()}` : reason });
                setFeedbackOpen(false);
                setComment('');
              }}
            >
              Send feedback
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <RadioGroup value={reason} onValueChange={setReason} className="gap-2">
            {FEEDBACK_REASONS.map((r) => (
              <div key={r} className="flex items-center gap-2">
                <RadioGroupItem value={r} id={`fb-${r}`} />
                <Label htmlFor={`fb-${r}`} className="font-normal">
                  {r}
                </Label>
              </div>
            ))}
          </RadioGroup>
          <FormField id="fb-comment" label="Details" optional>
            <Textarea id="fb-comment" data-testid="chat-feedback-comment" rows={2} value={comment} onChange={(e) => setComment(e.target.value)} placeholder="e.g. The playbook was updated to v5.1 last week" />
          </FormField>
        </div>
      </DialogShell>
    </div>
  );
}

const HOW: Record<string, string> = { picked: 'picked by you', carried: 'carried from the reply before', loaded: 'loaded for this question', started: 'started for this question', always: 'always on' };

/**
 * How a reply came about, as one quiet line ("3 steps · Salesforce") that opens to the skills it used, its plain calls,
 * the records behind it and whose login ran. With no plain call the line names the calls drawn as cards, or the skill.
 */
function HowItWent({ calls, beside, askedFirst, skills, logins, onOpenDocument, children }: { calls: ToolCall[]; beside: ToolCall[]; askedFirst?: 'you' | 'asker'; skills: NonNullable<ChatMessage['skills']>; logins: string[]; onOpenDocument: OpenDocument; children?: React.ReactNode }) {
  const counted = calls.length ? calls : beside;
  const searches = counted.flatMap((c) => knowledgeSearch(c) ?? []);
  const searched = searchedLine(searches, useCan('knowledge', 'view') === true);
  // The searches are said in words, so their server is not one of the systems named.
  const steps = foldedLine(counted.map((c) => (knowledgeSearch(c) ? { server: '' } : c)));
  const how = !searches.length ? steps : searches.length === counted.length ? searched : `${steps} · ${searched}`;
  return (
    <Collapsible className="group/fold">
      <CollapsibleTrigger className="flex w-fit items-center gap-1 text-left text-xs text-muted-foreground hover:text-foreground" data-testid="folded-calls">
        <ChevronRight className="size-3 transition-transform group-data-[state=open]/fold:rotate-90" aria-hidden />
        {counted.length || !skills.length ? how : `Skill: ${[...new Set(skills.map((s) => s.name))].join(', ')}`}
      </CollapsibleTrigger>
      <CollapsibleContent className="mt-2 flex flex-col gap-2">
        {skills.length > 0 && (
          <ul className="flex flex-col gap-1 text-xs text-muted-foreground" data-testid="used-skills">
            {skills.map((s) => (
              <li key={`${s.skillId}/${s.part ?? ''}`} className="flex min-w-0 items-start gap-1.5">
                <Sparkles className="mt-0.5 size-3 shrink-0" aria-hidden />
                <span className="min-w-0 break-words">
                  Used skill <span className="font-medium text-foreground">{s.name}</span>
                  {s.part ? ` · ${s.part.replace(/-/g, ' ')}` : ''} v{s.version}
                  {s.how && HOW[s.how] ? `, ${HOW[s.how]}` : ''}
                  {s.inputs && Object.keys(s.inputs).length ? ` · ${Object.entries(s.inputs).map(([k, v]) => `${k}: ${v}`).join(' · ')}` : ''}
                </span>
              </li>
            ))}
          </ul>
        )}
        {calls.map((c) => {
          const search = knowledgeSearch(c);
          return search ? <KnowledgeSearchLine key={c.id} search={search} listed onOpenDocument={onOpenDocument} /> : <ToolCallCard key={c.id} call={c} askedFirst={askedFirst} />;
        })}
        {children}
        {logins.map((line) => (
          <p key={line} className="flex items-start gap-1.5 text-xs text-muted-foreground" data-testid="team-login-line">
            <Users className="mt-0.5 size-3 shrink-0" aria-hidden />
            <span className="min-w-0 break-words">{line}</span>
          </p>
        ))}
      </CollapsibleContent>
    </Collapsible>
  );
}
