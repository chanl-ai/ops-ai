'use client';

import * as React from 'react';
import { useCurrentPerson } from '@/hooks/auth-queries';
import Link from 'next/link';
import { useRouter, useSearchParams } from 'next/navigation';
import { Archive, ArchiveRestore, Bot, Brain, Link2, MessageSquareDashed, MoreHorizontal, Pin, PinOff, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { ChatLayout } from '@/components/chat/chat-layout';
import type { OpenDocument } from '@/components/chat/citation-popover';
import { ChatBar, ChatBarTools } from './chat-bar';
import { ChatHome } from './chat-home';
import { useChatBarFolded } from '@/components/shell/chat-bar-folded';
import { Composer, KbChips, type KbOption } from '@/components/chat/composer';
import { ConnectorsPicker } from '@/components/chat/connectors-picker';
import { useApplyChatConnectors } from '@/hooks/chat-settings-queries';
import { ThreadSettingsButton } from '@/components/chat/thread-settings';
import { MemorySheet } from '@/components/memory/memory-sheet';
import { runningLine, ThreadMessages, visibleMessages } from '@/components/chat/thread-messages';
import { useThreadActions } from '@/components/chat/use-thread-actions';
import { DocumentPanel, useOpenDocument } from '@/components/knowledge/document-panel';
import { RetrievalTraceView } from '@/components/knowledge/retrieval-trace';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { EmptyState } from '@/components/shared/empty-state';
import { QueryError } from '@/components/shared/query-states';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import {
  type LiveTurn,
  useChatAgents,
  useDefaultAgent,
  useChatThread,
  useChatThreadPages,
  useCreateThread,
  useDeleteThread,
  useLiveTurn,
  abortAllReplies,
  useSendMessage,
  useStreamingThreadIds,
  useUpdateThread,
} from '@/hooks/chat-queries';
import { useKnowledgeBaseNames } from '@/hooks/knowledge-queries';
import { useCan } from '@/hooks/me-queries';
import { useSticky } from '@/hooks/use-sticky';
import { teamOfError } from '@/hooks/use-team';
import { SOMEONE_ELSES } from '@/lib/api';
import type { ChatAgent, ChatAttachment, ChatMessage, ChatThread, ChatThreadPatch, ChatThreadRow, MessageFeedback, SendInput, WidgetAction } from '@/lib/types/chat';
import type { RetrievalTrace } from '@/lib/types/knowledge-retrieval';

export function ChatWorkspace({ threadId }: { threadId?: string }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const me = useCurrentPerson().name || undefined;
  const thread = useChatThread(threadId);
  const agents = useChatAgents();
  // Names and colours come by id: the open thread's knowledge bases and the agent's own list, never a page of everything.
  const openAgent = agents.data?.find((a) => a.id === thread.data?.agentId);
  const lookedUp = useKnowledgeBaseNames([...(thread.data?.kbIds ?? []), ...(openAgent?.kbs ?? []).map((k) => k.id)]);
  const kbs: KbOption[] = lookedUp.data ?? [];
  // An agent that names its knowledge bases is offered those and no others, an empty list offers none; the server does the narrowing.
  const within = openAgent?.kbs?.map((k) => k.id);
  const live = useLiveTurn(threadId);
  const chat = useSendMessage();
  // Replies keep streaming while the person moves between conversations, and stop when they leave chat altogether.
  React.useEffect(
    () => () => {
      setTimeout(() => {
        if (!window.location.pathname.startsWith('/chat')) abortAllReplies();
      }, 0);
    },
    [],
  );
  const create = useCreateThread();
  const applyConnectors = useApplyChatConnectors();
  const update = useUpdateThread();
  const remove = useDeleteThread();
  const [deleting, setDeleting] = React.useState<Pick<ChatThreadRow, 'id' | 'title'> | null>(null);
  const deletingShown = useSticky(deleting);
  const doc = useOpenDocument();
  // The page a citation named, so the document opens on it; another item opened from the sheet starts at its top.
  const [trace, setTrace] = React.useState<RetrievalTrace | null>(null);
  const [editingTitle, setEditingTitle] = React.useState(false);
  const [titleDraft, setTitleDraft] = React.useState('');

  const patchThread = (id: string, patch: ChatThreadPatch, done?: string, undo?: ChatThreadPatch) =>
    update.mutate(
      { id, patch },
      {
        onSuccess: () => done && toast.success(done, undo ? { action: { label: 'Undo', onClick: () => update.mutate({ id, patch: undo }) } } : undefined),
        onError: (e) => toast.error('Couldn’t update the chat', { description: e.message }),
      },
    );
  const archive = (t: Pick<ChatThreadRow, 'id' | 'title' | 'archived'>) =>
    patchThread(t.id, { archived: !t.archived, ...(t.archived ? {} : { pinned: false }) }, t.archived ? `Restored ${t.title}` : `Archived ${t.title}`, { archived: t.archived });

  const actions = useThreadActions(threadId, thread);
  const copy = actions.copy;

  return (
    <ChatLayout>
      {actions.stepUpDialog}
      {threadId ? (
        <ThreadView
          threadId={threadId}
          query={thread}
          live={live}
          me={me}
          kbs={kbs}
          within={within}
          agent={agents.data?.find((a) => a.id === thread.data?.agentId)}
          agents={agents.data ?? []}
          editingTitle={editingTitle}
          titleDraft={titleDraft}
          setTitleDraft={setTitleDraft}
          setEditingTitle={setEditingTitle}
          onPatch={patchThread}
          onArchive={archive}
          onDelete={setDeleting}
          onCopy={copy}
          onOpenDocument={doc.open}
          onOpenTrace={setTrace}
          onSend={(input, cutFrom) => chat.send(threadId, input, cutFrom)}
          onStop={() => chat.stop(threadId)}
          onDismissFailed={() => chat.dismiss(threadId)}
          onFeedback={actions.onFeedback}
          onWidgetAction={actions.onWidgetAction}
        />
      ) : (
        <ChatHome
          agents={agents}
          me={me}
          initialAgentId={searchParams.get('agent') ?? undefined}
          header={<span className="px-1 text-sm font-semibold">New chat</span>}
          creating={create.isPending}
          onStart={async (agentId, kbIds, text, attachments, connectorsOff, skill) => {
            try {
              const t = await create.mutateAsync({ agentId, kbIds });
              // The connectors chosen on the home go onto the chat before its first message, so that message uses them.
              if (connectorsOff.length) await applyConnectors.mutateAsync({ threadId: t.id, off: connectorsOff });
              chat.send(t.id, { content: text, attachments, skill });
              router.push(`/chat/${t.id}`);
            } catch (e) {
              toast.error('Couldn’t start the chat', { description: (e as Error).message });
            }
          }}
        />
      )}

      <DocumentPanel {...doc.panel} />
      <DetailSheet open={!!trace} onOpenChange={(o) => !o && setTrace(null)} title="How this answer was found" description={trace ? `“${trace.question}”` : undefined} widthClass="sm:max-w-3xl" testId="chat-trace-sheet">
        {trace && <RetrievalTraceView trace={trace} />}
      </DetailSheet>

      <DeleteDialog
        open={!!deleting}
        onOpenChange={(o) => !o && setDeleting(null)}
        entityType="chat"
        entityName={deletingShown?.title}
        description="The conversation and its messages are deleted. Decisions made from its widgets stay on their reviews and in the audit trail."
        isLoading={remove.isPending}
        onConfirm={async () => {
          const t = deleting!;
          try {
            await remove.mutateAsync(t.id);
            toast.success(`Deleted ${t.title}`);
            setDeleting(null);
            if (t.id === threadId) router.push('/chat');
          } catch (e) {
            toast.error(`Couldn’t delete ${t.title}`, { description: (e as Error).message });
          }
        }}
      />
    </ChatLayout>
  );
}


function ThreadView({
  threadId,
  query,
  live,
  me,
  kbs,
  within,
  agent,
  agents,
  editingTitle,
  titleDraft,
  setTitleDraft,
  setEditingTitle,
  onPatch,
  onArchive,
  onDelete,
  onCopy,
  onOpenDocument,
  onOpenTrace,
  onSend,
  onStop,
  onDismissFailed,
  onFeedback,
  onWidgetAction,
}: {
  threadId: string;
  query: ReturnType<typeof useChatThread>;
  live?: LiveTurn;
  me?: string;
  kbs: KbOption[];
  within?: string[];
  agent?: ChatAgent;
  /** Agents the person can hand the chat to with @. */
  agents: ChatAgent[];
  editingTitle: boolean;
  titleDraft: string;
  setTitleDraft: (s: string) => void;
  setEditingTitle: (b: boolean) => void;
  onPatch: (id: string, patch: ChatThreadPatch, done?: string) => void;
  onArchive: (t: ChatThread) => void;
  onDelete: (t: ChatThread) => void;
  onCopy: (text: string, what?: string) => void;
  onOpenDocument: OpenDocument;
  onOpenTrace: (trace: RetrievalTrace) => void;
  onSend: (input: SendInput, cutFrom?: string) => void;
  onStop: () => void;
  onDismissFailed: () => void;
  onFeedback: (messageId: string, fb: MessageFeedback | null) => void;
  onWidgetAction: (messageId: string, widgetId: string, action: WidgetAction) => Promise<void>;
}) {
  const folded = useChatBarFolded();
  const t = query.data && query.data.id === threadId ? query.data : undefined;
  const messages = visibleMessages(t, live);
  const streaming = !!live?.streaming;

  const notFound = query.isError && (query.error as { status?: number }).status === 404;
  const someoneElses = query.isError && (query.error as { code?: string }).code === SOMEONE_ELSES;
  const owner = !!t && !!me && t.owner === me;
  const readOnly = !t || !owner || t.archived;
  // Picking knowledge searches the bases list, which a reader without knowledge.view in the team (a chat user) is refused.
  const picksKnowledge = useCan('knowledge', 'view') === true;
  // What I remember is the person's own memories with this agent, so only the chat's owner is offered it.
  const [memoryOpen, setMemoryOpen] = React.useState(false);
  const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant');
  const pausedOnBudget = lastAssistant?.budget?.state === 'waiting';
  // Replies name their agent once the conversation has had more than one (a handover).
  const severalAgents = !!t?.startAgentId || new Set(messages.flatMap((m) => (m.role === 'assistant' && m.agentName ? [m.agentName] : []))).size > 1;
  const handTo = (to: { id: string; name: string }, back = false) => onPatch(threadId, { agentId: to.id }, back ? `Back to ${to.name}` : `${to.name} has the chat`);

  if (someoneElses)
    return (
      <>
        <ChatBar>
          <span className="px-1 text-sm font-semibold">Someone else’s conversation</span>
          <div className="ml-auto">
            <ChatBarTools />
          </div>
        </ChatBar>
        <div className="flex flex-1 items-center justify-center p-6">
          <EmptyState
            icon={MessageSquareDashed}
            title="This conversation is someone else’s"
            description="Only the person who started it reads it. Pick one of your chats or start a new one."
            action={{ label: 'New chat', href: '/chat' }}
            secondaryAction={{ label: 'All conversations', href: '/chat/conversations' }}
            testId="chat-someone-elses"
          />
        </div>
      </>
    );

  if (notFound)
    return (
      <>
        <ChatBar>
          <span className="px-1 text-sm font-semibold">Chat not found</span>
          <div className="ml-auto">
            <ChatBarTools />
          </div>
        </ChatBar>
        <div className="flex flex-1 items-center justify-center p-6">
          <EmptyState
            icon={MessageSquareDashed}
            title="This chat does not exist"
            description="It may have been deleted, or it belongs to someone who has not shared it. Pick another chat or start a new one."
            action={{ label: 'New chat', href: '/chat' }}
            secondaryAction={{ label: 'All conversations', href: '/chat/conversations' }}
          />
        </div>
      </>
    );

  return (
    <>
      {/* Two lines on a phone: the title beside the actions, then the agent and its knowledge. Folded into the app header (tablet width up) it is one line. */}
      <ChatBar className={folded ? '' : 'items-start'}>
        <div className={folded ? 'flex min-w-0 flex-1 items-center gap-2' : 'min-w-0 flex-1'}>
          {t && editingTitle ? (
            <Input
              autoFocus
              value={titleDraft}
              onChange={(e) => setTitleDraft(e.target.value)}
              onBlur={() => {
                if (titleDraft.trim() && titleDraft.trim() !== t.title) onPatch(t.id, { title: titleDraft.trim() });
                setEditingTitle(false);
              }}
              onKeyDown={(e) => {
                if (e.key === 'Enter') (e.target as HTMLInputElement).blur();
                if (e.key === 'Escape') setEditingTitle(false);
              }}
              className="h-8 max-w-md"
              aria-label="Chat title"
            />
          ) : t ? (
            <button
              type="button"
              disabled={!owner}
              title={owner ? 'Rename' : undefined}
              className={`truncate rounded px-1 text-left text-sm font-semibold enabled:hover:bg-accent ${folded ? 'min-w-0 shrink' : 'max-w-full'}`}
              onClick={() => {
                setTitleDraft(t.title);
                setEditingTitle(true);
              }}
            >
              {t.title}
            </button>
          ) : (
            <Skeleton className="h-5 w-48" />
          )}
          {t && (
            <div className={`flex min-w-0 items-center gap-2 px-1 ${folded ? 'shrink-0' : 'mt-1'}`}>
              <Link href={`/build/agents/${t.agentId}`} className="inline-flex max-w-[60%] shrink-0 items-center gap-1 text-xs text-muted-foreground hover:text-foreground hover:underline">
                <Bot className="size-3.5 shrink-0" /> <span className="truncate">{t.agentName} · v{t.agentVersion}</span>
              </Link>
              {agent && agent.version !== t.agentVersion && <span className="hidden shrink-0 text-[11px] text-muted-foreground sm:inline">(v{agent.version} is live; new chats use it)</span>}
              {picksKnowledge && <KbChips kbs={kbs} within={within} value={t.kbIds} onChange={(ids) => onPatch(t.id, { kbIds: ids }, 'Knowledge updated for the next answer')} disabled={readOnly} agentName={agent?.name} oneLine />}
            </div>
          )}
        </div>
        {!t && <ChatBarTools />}
        {t && (
          <div className="flex shrink-0 items-center gap-1">
            <ChatBarTools />
            {owner && !t.archived && <ThreadSettingsButton threadId={t.id} />}
            {owner && (
              <Button variant="ghost" size="sm" onClick={() => setMemoryOpen(true)} data-testid="memory-button">
                <Brain className="size-4" /> <span className="sr-only sm:not-sr-only">Memory</span>
              </Button>
            )}
            {owner && <MemorySheet agentId={t.agentId} agentName={t.agentName} open={memoryOpen} onOpenChange={setMemoryOpen} />}
            <Button variant="outline" size="sm" onClick={() => onCopy(`${window.location.origin}/chat/${t.id}`, 'Link copied. People with access to this workspace can open it read-only.')}>
              <Link2 className="size-4" /> <span className="sr-only sm:not-sr-only">Share</span>
            </Button>
            {owner && (
              <DropdownMenu>
                <DropdownMenuTrigger asChild>
                  <Button variant="ghost" size="icon" className="size-8" aria-label="Chat actions">
                    <MoreHorizontal className="size-4" />
                  </Button>
                </DropdownMenuTrigger>
                <DropdownMenuContent align="end">
                  {!t.archived && (
                    <DropdownMenuItem onClick={() => onPatch(t.id, { pinned: !t.pinned }, t.pinned ? 'Unpinned' : 'Pinned')}>
                      {t.pinned ? <PinOff className="size-4" /> : <Pin className="size-4" />} {t.pinned ? 'Unpin' : 'Pin'}
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuItem onClick={() => onArchive(t)}>
                    {t.archived ? <ArchiveRestore className="size-4" /> : <Archive className="size-4" />} {t.archived ? 'Restore' : 'Archive'}
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                  <DropdownMenuItem variant="destructive" onClick={() => onDelete(t)}>
                    <Trash2 className="size-4" /> Delete
                  </DropdownMenuItem>
                </DropdownMenuContent>
              </DropdownMenu>
            )}
          </div>
        )}
      </ChatBar>

      {query.isPending && !live ? (
        <div className="mx-auto w-full max-w-3xl flex-1 space-y-4 p-4">
          <Skeleton className="ml-auto h-10 w-2/3 max-w-md" />
          <Skeleton className="h-24 w-full" />
          <Skeleton className="h-40 w-full" />
          <Skeleton className="ml-auto h-10 w-1/2 max-w-sm" />
        </div>
      ) : query.isError && (!t || teamOfError(query.error)) ? (
        <div className="p-6">
          <QueryError what="this chat" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} />
        </div>
      ) : (
        <ThreadMessages
          threadId={threadId}
          messages={messages}
          live={live}
          kbIds={t?.kbIds ?? []}
          kbNames={t?.kbNames ?? []}
          readOnly={readOnly}
          owner={owner}
          archived={!!t?.archived}
          severalAgents={severalAgents}
          onOpenMemory={owner ? () => setMemoryOpen(true) : undefined}
          onSend={onSend}
          onDismissFailed={onDismissFailed}
          onOpenDocument={onOpenDocument}
          onOpenTrace={onOpenTrace}
          onCopy={onCopy}
          onFeedback={onFeedback}
          onWidgetAction={onWidgetAction}
        />
      )}

      {t && (
        <div className="mx-auto w-full max-w-3xl p-3">
          {t.startAgentId && (
            <Alert className="mb-2" data-testid="handover-notice">
              <Bot className="size-4" />
              <AlertTitle>You are talking to {t.agentName}</AlertTitle>
              <AlertDescription className="flex flex-wrap items-center justify-between gap-2">
                <span>This chat started with {t.startAgentName}. Replies now come from {t.agentName}.</span>
                {owner && !t.archived && (
                  <Button size="sm" variant="outline" disabled={streaming} onClick={() => handTo({ id: t.startAgentId!, name: t.startAgentName ?? 'the first agent' }, true)}>
                    Back to {t.startAgentName}
                  </Button>
                )}
              </AlertDescription>
            </Alert>
          )}
          <Composer
            draftKey={t.id}
            placeholder={`Message ${t.agentName}… Type / for a skill or @ to hand the chat to another agent.`}
            mentionExcept={t.agentId}
            onMention={(a) => handTo(a)}
            streaming={streaming}
            stopping={live?.stopping}
            runningLine={runningLine(live)}
            onStop={onStop}
            onSend={(text, files, skill) => onSend({ content: text, attachments: files.length ? files : undefined, skill })}
            skillsFor={{ id: t.agentId, name: t.agentName }}
            // The chat's connectors, narrowed for this chat only; offered to its owner while it takes messages.
            footer={owner && !t.archived ? <ConnectorsPicker threadId={t.id} disabled={streaming} /> : undefined}
            disabledReason={
              pausedOnBudget ? (
                'This conversation is paused on its budget. Continue it above to send more.'
              ) : !owner ? (
                `This is ${t.owner}’s chat. You can read it but not continue it.`
              ) : t.archived ? (
                <span className="flex flex-wrap items-center justify-between gap-2">
                  This chat is archived. Restore it to continue.
                  <Button size="sm" variant="outline" onClick={() => onArchive(t)}>
                    <ArchiveRestore className="size-4" /> Restore
                  </Button>
                </span>
              ) : undefined
            }
          />
          <p className="mt-1.5 hidden text-center text-[11px] text-muted-foreground sm:block">Answers can be wrong; check the cited documents. Actions the agent drafts wait for approval.</p>
        </div>
      )}
    </>
  );
}
