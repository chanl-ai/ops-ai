'use client';

import * as React from 'react';
import { createPortal } from 'react-dom';
import { Bot, FileText } from 'lucide-react';

import { Suggestion } from '@/components/ai-elements/suggestion';
import { Composer } from '@/components/chat/composer';
import { NewChatConnectorsPicker } from '@/components/chat/connectors-picker';
import { QueryError } from '@/components/shared/query-states';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { useChatAgents, useDefaultAgent } from '@/hooks/chat-queries';
import { useCan } from '@/hooks/me-queries';
import { useOverview } from '@/hooks/queries';
import { newChatDraft } from '@/lib/chat-drafts';
import { hintsFrom } from '@/lib/overview';
import type { ChatAttachment, SkillPick } from '@/lib/types/chat';
import type { DocumentAsk } from '@/lib/written/ask';

/** The four general ways to begin when nothing waits, each sent as the first message; the Ops Assistant answers them with cards. */
const STARTS = [
  { id: 'needs', label: 'What needs me today', detail: 'Your Human Tasks, oldest first', text: 'What needs me today?' },
  { id: 'case', label: 'Find a case', detail: 'By customer, subject or status', text: 'Find my open cases' },
  // Offered only to who may start one (workflows.run).
  { id: 'start', label: 'Start a workflow', detail: 'From its start form', text: 'Which workflows can I start?', startsRuns: true },
  { id: 'run', label: 'What happened to a run', detail: 'Its steps so far', text: 'What happened to my latest run?' },
];

/** The ways to begin with a document open beside the new chat. */
const DOCUMENT_STARTS = [
  { id: 'summary', label: 'Sum it up', detail: 'The main points, in the chat', text: 'Sum up this document in a few points.' },
  { id: 'shorter', label: 'Make it shorter', detail: 'Changes the document', text: 'Make this document shorter and clearer. Keep every fact.' },
  { id: 'gaps', label: 'Find what is missing', detail: 'Changes nothing', text: 'What is missing or unclear in this document? Do not change it yet.' },
];

/** First for a document with values not filled in: it starts the message and sends nothing. */
const FILL_START = { id: 'fill', label: 'Fill it in', detail: 'Tell me the details and I put them in place', text: 'Here are the details: ' };

function greeting(now = new Date()): string {
  const h = now.getHours();
  return h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
}

/**
 * Chat's home, where a person lands after signing in: the greeting, the composer and up to three hints from their own
 * work, or the four general starts when nothing waits (the sidebar stays as the person left it). A team with no
 * default agent starts on its Ops Assistant, which the first message creates; the picker in the bar chooses another agent.
 */
export function ChatHome({
  agents,
  me,
  initialAgentId,
  agentSlot,
  creating,
  about,
  ask,
  onOpenDocument,
  onStart,
}: {
  agents: ReturnType<typeof useChatAgents>;
  me?: string;
  initialAgentId?: string;
  /** The place in the page's bar for the agent picker. */
  agentSlot: HTMLElement | null;
  creating: boolean;
  /** The document the new chat is about; its title is absent until it is read. */
  about?: { id: string; title?: string; /** It has values not filled in. */ toFill?: boolean };
  /** What the person asked in that document: it starts the chat as soon as its agent is known. */
  ask?: DocumentAsk | null;
  /** Given where the document is not beside the chat, to open it. */
  onOpenDocument?: () => void;
  /** `agentId` undefined starts on the team's default, made on the first chat when the team has none. */
  /** `connectorsOff`: the apps the picker left out, which the new chat takes before its first message. */
  /** Returns `whenDone` when the message has not gone yet: the box keeps its words until it does. */
  onStart: (agentId: string | undefined, kbIds: string[], text: string, attachments: ChatAttachment[], connectorsOff: string[], skill?: SkillPick, ask?: DocumentAsk) => void | { whenDone: Promise<void> };
}) {
  const list = agents.data ?? [];
  const defaultAgent = useDefaultAgent();
  const defaultId = defaultAgent.data?.agentId;
  const [picked, setPicked] = React.useState<string | undefined>(initialAgentId);
  const agent = list.find((a) => a.id === (picked ?? defaultId));
  // The name is the agent's once the list (and, with no ?agent=, the team's default) is read; until then it is drawn as
  // a placeholder, not the Ops Assistant fallback, which named the wrong agent for the first second.
  const naming = agents.isPending || (!picked && defaultAgent.isPending);
  const overview = useOverview();
  const hints = hintsFrom(overview.data);
  const canRun = useCan('workflows', 'run') === true;
  const starts = STARTS.filter((s) => !('startsRuns' in s) || canRun);
  // The picker's choice is for the agent shown; choosing another agent starts its own list with every connector on.
  const [connectorsOff, setConnectorsOff] = React.useState<string[]>([]);
  const [starter, setStarter] = React.useState<{ text: string } | null>(null);
  React.useEffect(() => {
    setConnectorsOff([]);
  }, [agent?.id]);
  // What is typed or started here belongs to the document it was for, and is not shown with another.
  const draftKey = newChatDraft(about?.id);
  React.useEffect(() => {
    setStarter(null);
  }, [draftKey]);
  const begin = (text: string, attachments: ChatAttachment[] = [], skill?: SkillPick) => onStart(agent?.id, agent?.defaultKbIds ?? [], text, attachments, connectorsOff, skill);
  // The agent and its default knowledge bases come from the list, so sending waits for it: a message sent before it
  // arrived started on the team's default agent, whatever ?agent= asked for.
  const busy = creating || agents.isPending;
  const started = React.useRef<DocumentAsk | null>(null);
  React.useEffect(() => {
    if (!ask || started.current === ask || busy || naming) return;
    started.current = ask;
    onStart(agent?.id, agent?.defaultKbIds ?? [], ask.content, [], connectorsOff, undefined, ask);
  });

  return (
    <>
      {agentSlot &&
        list.length > 0 &&
        createPortal(
          <Select value={agent?.id ?? ''} onValueChange={setPicked}>
            <SelectTrigger size="sm" className="w-auto max-w-full min-w-0 [&_[data-slot=select-value]]:truncate" aria-label="Agent" data-testid="home-agent">
              <Bot className="size-4 text-muted-foreground" />
              {/* The name alone: the Default mark belongs to the list, and in a narrow header it cut the name short. */}
              <SelectValue placeholder="Ops Assistant">{agent?.name}</SelectValue>
            </SelectTrigger>
            <SelectContent align="end">
              {list.map((a) => (
                <SelectItem key={a.id} value={a.id}>
                  {a.name}
                  {a.id === defaultId && <span className="text-muted-foreground"> · Default</span>}
                </SelectItem>
              ))}
            </SelectContent>
          </Select>,
          agentSlot,
        )}
      {agents.isError ? (
        <div className="p-6">
          <QueryError what="agents" onRetry={() => agents.refetch()} error={agents.error} retrying={agents.isFetching} />
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto" data-testid="home-start">
          <div className="mx-auto flex w-full max-w-2xl flex-1 flex-col justify-center gap-6 px-4 py-8">
            <div className="flex flex-col gap-1 text-center">
              <h1 className="text-2xl font-semibold tracking-tight">{about ? 'Work on this document' : me ? `${greeting()}, ${me.split(' ')[0]}` : greeting()}</h1>
              <div className="text-sm text-muted-foreground" data-testid="home-lede">
                Ask {naming ? <Skeleton className="inline-block h-4 w-28 align-middle" /> : (agent?.name ?? 'Ops Assistant')}{' '}
                {about ? `about ${about.title ? `“${about.title}”` : 'it'}, or say what to change.` : 'anything, start a workflow, or pick up a task.'}
              </div>
            </div>
            {onOpenDocument && (
              <Button variant="outline" className="self-center" onClick={onOpenDocument} data-testid="home-document-open">
                <FileText className="size-4" aria-hidden /> Open document
              </Button>
            )}
            <Composer
              compact
              autoFocus
              draftKey={draftKey}
              starter={starter}
              placeholder={about ? 'Ask for a change, or a question about it…' : 'Ask, find a case or customer, or start a workflow…'}
              streaming={busy}
              onStop={() => undefined}
              onSend={(text, files, skill) => begin(text, files, skill)}
              skillsFor={agent ? { id: agent.id, name: agent.name } : undefined}
              footer={<NewChatConnectorsPicker agentId={agent?.id} off={connectorsOff} onChange={setConnectorsOff} disabled={busy} />}
            />
            {about ? (
              <div className="flex flex-col gap-2" data-testid="home-document-starts">
                {(about.toFill ? [FILL_START, ...DOCUMENT_STARTS.slice(1)] : DOCUMENT_STARTS).map((s) => (
                  <Suggestion key={s.id} suggestion={s.text} onClick={() => (s === FILL_START ? setStarter({ text: s.text }) : begin(s.text))} disabled={busy} className="h-auto justify-start rounded-lg px-3 py-2 text-left" data-testid={`home-document-${s.id}`}>
                    <span className="flex min-w-0 flex-col">
                      <span className="font-medium">{s.label}</span>
                      <span className="text-xs font-normal text-muted-foreground">{s.detail}</span>
                    </span>
                  </Suggestion>
                ))}
              </div>
            ) : overview.isPending ? (
              <div className="flex flex-col gap-2" data-testid="home-hints-loading">
                <Skeleton className="h-14 w-full rounded-lg" />
                <Skeleton className="h-14 w-full rounded-lg" />
              </div>
            ) : hints.length ? (
              <div className="flex flex-col gap-2" data-testid="home-hints">
                {hints.map((h) => (
                  <Suggestion key={h.id} suggestion={h.text} onClick={() => begin(h.text)} disabled={busy} className="h-auto justify-start rounded-lg px-3 py-2 text-left" data-testid={`home-hint-${h.id}`}>
                    <span className="flex min-w-0 flex-col">
                      <span className="truncate font-medium">{h.label}</span>
                      <span className="text-xs font-normal text-muted-foreground">{h.detail}</span>
                    </span>
                  </Suggestion>
                ))}
              </div>
            ) : (
              <div className="grid grid-cols-1 gap-2 sm:grid-cols-2" data-testid="home-starts">
                {starts.map((s) => (
                  <Suggestion key={s.id} suggestion={s.text} onClick={() => begin(s.text)} disabled={busy} className="h-auto justify-start rounded-lg px-3 py-2 text-left" data-testid={`home-start-${s.id}`}>
                    <span className="flex min-w-0 flex-col">
                      <span className="font-medium">{s.label}</span>
                      <span className="text-xs font-normal text-muted-foreground">{s.detail}</span>
                    </span>
                  </Suggestion>
                ))}
              </div>
            )}
          </div>
        </div>
      )}
    </>
  );
}
