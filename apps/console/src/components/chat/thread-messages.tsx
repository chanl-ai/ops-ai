'use client';

import * as React from 'react';
import Link from 'next/link';
import { Sparkles } from 'lucide-react';

import { BudgetCard } from '@/components/chat/budget-card';
import type { OpenDocument } from '@/components/chat/citation-popover';
import { DocumentQuestionCard } from '@/components/chat/document-question';
import { SendFailedAlert } from '@/components/chat/send-failed';
import { SkillEnded, SkillTracker } from '@/components/chat/skill-status';
import { AssistantMessage, UserMessage } from '@/components/chat/message-view';
import { answerOnly } from '@/lib/asked';
import { resendable } from '@/lib/written/in-chat';
import { ChatConversation } from '@/components/shared/chat-blocks';
import { type LiveTurn, useAnswerBudget } from '@/hooks/chat-queries';
import { visibleMessages } from '@/components/chat/visible-messages';

export { visibleMessages };
import { useCan } from '@/hooks/me-queries';
import { endedInReply, newestRun } from '@/lib/skill-run';
import type { ChatMessage, ChatThread, MessageFeedback, SendInput, WidgetAction } from '@/lib/types/chat';
import type { RetrievalTrace } from '@/lib/types/knowledge-retrieval';

export function phaseLabel(t: LiveTurn, kbNames: string[]) {
  if (t.assistant.content) return undefined;
  if (t.lost) return 'The connection is lost. Waiting for it to come back…';
  if (t.stopping) return 'Stopping…';
  if (t.phase === 'retrieving') return `Searching ${kbNames.length ? kbNames.join(', ') : 'knowledge'}…`;
  if (t.phase === 'calling_tool') return 'Calling tools…';
  if (t.phase === 'writing') return 'Writing…';
  if (t.phase === 'checking') return 'Checking the answer…';
  return 'Thinking…';
}

/** Beside Stop while a reply runs: "Replying" ("Still working" on a reply the page joined), and on a plan which step it is on. */
export function runningLine(t: LiveTurn | undefined) {
  if (!t?.streaming) return undefined;
  if (t.lost) return 'Connection lost';
  if (t.stopping) return 'Stopping…';
  const steps = t.assistant.turn?.plan?.steps;
  const doing = t.rejoined ? 'Still working' : 'Replying';
  if (!steps?.length) return doing;
  // The step in progress, else the first not yet done (a step ticks before the next one starts).
  const open = steps.findIndex((s) => s.status === 'doing') >= 0 ? steps.findIndex((s) => s.status === 'doing') : steps.findIndex((s) => s.status !== 'done' && s.status !== 'skipped');
  const at = open >= 0 ? open + 1 : steps.length;
  return `${doing} · step ${at} of ${steps.length}`;
}

const HOW: Record<string, string> = { picked: 'picked by you', carried: 'carried from the reply before', loaded: 'loaded for this question', started: 'started for this question', always: 'always on' };

/** Which skills a reply used and how each came in; always-on skills are left to the reply's details. */
export function UsedSkills({ skills }: { skills: NonNullable<ChatMessage['skills']> }) {
  const shown = skills.filter((s) => s.how !== 'always' && s.matched !== 'Always on');
  if (!shown.length) return null;
  return (
    <ul className="flex flex-col gap-1 text-xs text-muted-foreground" data-testid="used-skills">
      {shown.map((s) => (
        <li key={`${s.skillId}/${s.part ?? ''}`} className="flex min-w-0 items-center gap-1.5">
          <Sparkles className="size-3 shrink-0" />
          <span className="truncate">
            Used skill <span className="font-medium text-foreground">{s.name}</span>
            {s.part ? ` · ${s.part.replace(/-/g, ' ')}` : ''} v{s.version}
            {s.how && HOW[s.how] ? `, ${HOW[s.how]}` : ''}
            {s.inputs && Object.keys(s.inputs).length ? ` · ${Object.entries(s.inputs).map(([k, v]) => `${k}: ${v}`).join(' · ')}` : ''}
          </span>
        </li>
      ))}
    </ul>
  );
}

/**
 * A thread's messages with its in-flight reply: the one renderer for every chat in the console, the chat page and an
 * agent's test panel alike, so a test shows exactly what a person chatting sees.
 */
export function ThreadMessages({
  threadId,
  messages,
  live,
  kbIds,
  kbNames,
  readOnly,
  owner,
  archived,
  severalAgents,
  onOpenMemory,
  onSend,
  onDismissFailed,
  onOpenDocument,
  onOpenTrace,
  onCopy,
  onFeedback,
  onWidgetAction,
  afterReply,
}: {
  threadId: string;
  messages: ChatMessage[];
  live?: LiveTurn;
  kbIds: string[];
  kbNames: string[];
  readOnly: boolean;
  owner: boolean;
  archived: boolean;
  /** Replies name their agent once the conversation has had more than one (a handover). */
  severalAgents: boolean;
  onOpenMemory?: () => void;
  onSend: (input: SendInput, cutFrom?: string) => void;
  onDismissFailed: () => void;
  onOpenDocument: OpenDocument;
  onOpenTrace: (trace: RetrievalTrace) => void;
  onCopy: (text: string, what?: string) => void;
  onFeedback: (messageId: string, fb: MessageFeedback | null) => void;
  onWidgetAction: (messageId: string, widgetId: string, action: WidgetAction) => Promise<void>;
  /** Drawn under a finished reply, as the agent page's test chat draws what the agent did. */
  afterReply?: (message: ChatMessage) => React.ReactNode;
}) {
  const streaming = !!live?.streaming;
  const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant');
  const mayResend = resendable(messages);
  const answerBudget = useAnswerBudget();
  // Raise is a team admin's; the server checks it again from the token.
  const canRaise = useCan('chat', 'manage') === true;
  return (
    <>
    <ChatConversation>
        {messages.length === 0 && <p className="py-10 text-center text-sm text-muted-foreground">No messages yet. Ask something below.</p>}
        {messages.map((m, i) => {
          const isLive = !!live && m.id === live.assistant.id;
          if (m.role === 'user') {
            // The reply records the skill this message picked from the / menu.
            const picked = messages[i + 1]?.skills?.find((s) => s.how === 'picked');
            return (
              <UserMessage
                key={m.id}
                message={{ ...m, content: answerOnly(m.content, messages[i - 1]) }}
                skill={picked && (picked.part ? `${picked.name} · ${picked.part.replace(/-/g, ' ')}` : picked.name)}
                disabled={streaming || readOnly}
                onEdit={readOnly || !mayResend(i) ? undefined : (text) => onSend({ content: text, edit: m.id }, m.id)}
              />
            );
          }
          return (
            <React.Fragment key={m.id}>
            {m.skills?.length ? <UsedSkills skills={m.skills} /> : null}
            <AssistantMessage
              message={m}
              asker={owner}
              streaming={isLive && streaming && !!m.content}
              phaseLabel={isLive && streaming ? phaseLabel(live, kbNames) : undefined}
              readOnly={readOnly || isLive}
              arriving={isLive && !readOnly}
              noAnswerHint={
                kbIds[0] && (
                  <Link href={`/data/knowledge/${kbIds[0]}?tab=playground`} className="text-xs text-muted-foreground underline-offset-4 hover:text-foreground hover:underline">
                    See what retrieval found in the playground
                  </Link>
                )
              }
              onOpenDocument={onOpenDocument}
              onOpenTrace={onOpenTrace}
              runTraceHref={m.runId ? `/chat/${threadId}/runs/${m.runId}` : undefined}
              onCopy={(text) => onCopy(text)}
              onRegenerate={m.id === lastAssistant?.id && !streaming && mayResend(i) ? () => onSend({ content: '', regenerate: m.id }, m.id) : undefined}
              onRetry={m.id === lastAssistant?.id && !streaming && mayResend(i) && m.error ?() => onSend({ content: '', retry: m.id }, m.id) : undefined}
              onFeedback={(fb) => onFeedback(m.id, fb)}
              onWidgetAction={(widgetId, action) => onWidgetAction(m.id, widgetId, action)}
              onReply={streaming ? undefined : (text) => onSend({ content: text })}
              byline={severalAgents ? m.agentName : undefined}
              followUps={m.id === lastAssistant?.id ? m.followUps : undefined}
              onOpenMemory={onOpenMemory}
              budgetCard={
                m.budget && (
                  <BudgetCard
                    pause={m.budget}
                    canContinue={owner && !archived && !streaming}
                    canRaise={canRaise && !streaming}
                    onAnswer={(answer) => answerBudget.mutateAsync({ threadId, answer })}
                  />
                )
              }
            />
            {m.question && (
              <DocumentQuestionCard
                question={m.question}
                sending={streaming}
                onAnswer={readOnly || streaming || i !== messages.length - 1 ? undefined : (choiceId, label) => onSend({ content: label, answer: { questionId: m.question!.id, choiceId } })}
              />
            )}
            {afterReply && !(isLive && streaming) ? afterReply(m) : null}
            {endedInReply(m).map((e, n) => (
              // A skill can end twice in one reply (left by the agent, started again), so its place is part of the key.
              <SkillEnded key={`${e.skillId}/${e.version}/${n}`} ending={e} />
            ))}
            </React.Fragment>
          );
        })}
        {live?.failed && <SendFailedAlert message={live.failed.message} onRetry={live.failed.final ? undefined : () => onSend(live.failed!.input, live.cutFrom)} onDismiss={onDismissFailed} />}
    </ChatConversation>
    <SkillTracker run={newestRun(messages, streaming ? live?.assistant.id : undefined)} />
    </>
  );
}
