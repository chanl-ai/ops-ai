'use client';

import * as React from 'react';
import { Bot } from 'lucide-react';

import { Suggestion } from '@/components/ai-elements/suggestion';
import { ChatBar } from '@/components/chat/chat-bar';
import { Composer } from '@/components/chat/composer';
import { NewChatConnectorsPicker } from '@/components/chat/connectors-picker';
import { QueryError } from '@/components/shared/query-states';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { useChatAgents, useDefaultAgent } from '@/hooks/chat-queries';
import { useCan } from '@/hooks/me-queries';
import { useOverview } from '@/hooks/queries';
import { hintsFrom } from '@/lib/overview';
import type { ChatAttachment, SkillPick } from '@/lib/types/chat';
import { cn } from '@/lib/utils';

/** The four general ways to begin when nothing waits, each sent as the first message; the Ops Assistant answers them with cards. */
const STARTS = [
  { id: 'needs', label: 'What needs me today', detail: 'Your Human Tasks, oldest first', text: 'What needs me today?' },
  { id: 'case', label: 'Find a case', detail: 'By customer, subject or status', text: 'Find my open cases' },
  // Offered only to who may start one (workflows.run).
  { id: 'start', label: 'Start a workflow', detail: 'From its start form', text: 'Which workflows can I start?', startsRuns: true },
  { id: 'run', label: 'What happened to a run', detail: 'Its steps so far', text: 'What happened to my latest run?' },
];

function greeting(now = new Date()): string {
  const h = now.getHours();
  return h < 12 ? 'Good morning' : h < 18 ? 'Good afternoon' : 'Good evening';
}

/**
 * Chat's home, where a person lands after signing in: the greeting, the composer and up to three hints from their own
 * work, or the four general starts when nothing waits (the sidebar stays as the person left it). A team with no
 * default agent starts on its Ops Assistant, which the first message creates; the header's picker chooses another agent.
 */
export function ChatHome({
  agents,
  me,
  initialAgentId,
  shell,
  creating,
  onStart,
}: {
  agents: ReturnType<typeof useChatAgents>;
  me?: string;
  initialAgentId?: string;
  /** The header's search, What's new and notifications, when this page draws them. */
  shell?: React.ReactNode;
  creating: boolean;
  /** `agentId` undefined starts on the team's default, made on the first chat when the team has none. */
  /** `connectorsOff`: the apps the picker left out, which the new chat takes before its first message. */
  onStart: (agentId: string | undefined, kbIds: string[], text: string, attachments: ChatAttachment[], connectorsOff: string[], skill?: SkillPick) => void;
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
  React.useEffect(() => {
    setConnectorsOff([]);
  }, [agent?.id]);
  const begin = (text: string, attachments: ChatAttachment[] = [], skill?: SkillPick) => onStart(agent?.id, agent?.defaultKbIds ?? [], text, attachments, connectorsOff, skill);
  // The agent and its default knowledge bases come from the list, so sending waits for it: a message sent before it
  // arrived started on the team's default agent, whatever ?agent= asked for.
  const busy = creating || agents.isPending;

  return (
    <>
      <ChatBar
        shell={shell}
        controls={
          list.length > 0 ? (
            <div className="min-w-0">
              <Select value={agent?.id ?? ''} onValueChange={setPicked}>
                <SelectTrigger size="sm" className="w-auto max-w-56 min-w-0 [&_[data-slot=select-value]]:truncate" aria-label="Agent" data-testid="home-agent">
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
              </Select>
            </div>
          ) : undefined
        }
      >
        {/* Beside the header's actions a phone has no room for both the words and the agent's name. */}
        <span className={cn('truncate px-1 text-sm font-semibold', shell && 'max-sm:sr-only')}>New chat</span>
      </ChatBar>
      {agents.isError ? (
        <div className="p-6">
          <QueryError what="agents" onRetry={() => agents.refetch()} error={agents.error} retrying={agents.isFetching} />
        </div>
      ) : (
        <div className="flex min-h-0 flex-1 flex-col overflow-y-auto" data-testid="home-start">
          <div className="mx-auto flex w-full max-w-2xl flex-1 flex-col justify-center gap-6 px-4 py-8">
            <div className="flex flex-col gap-1 text-center">
              <h1 className="text-2xl font-semibold tracking-tight">{me ? `${greeting()}, ${me.split(' ')[0]}` : greeting()}</h1>
              <div className="text-sm text-muted-foreground" data-testid="home-lede">
                Ask {naming ? <Skeleton className="inline-block h-4 w-28 align-middle" /> : (agent?.name ?? 'Ops Assistant')} anything, start a workflow, or pick up a task.
              </div>
            </div>
            <Composer
              compact
              autoFocus
              draftKey="new"
              placeholder="Ask, find a case or customer, or start a workflow…"
              streaming={busy}
              onStop={() => undefined}
              onSend={(text, files, skill) => begin(text, files, skill)}
              skillsFor={agent ? { id: agent.id, name: agent.name } : undefined}
              footer={<NewChatConnectorsPicker agentId={agent?.id} off={connectorsOff} onChange={setConnectorsOff} disabled={busy} />}
            />
            {overview.isPending ? (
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
