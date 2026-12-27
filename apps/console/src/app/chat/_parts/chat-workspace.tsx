'use client';

import * as React from 'react';
import { useCurrentPerson } from '@/hooks/auth-queries';
import Link from 'next/link';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { Archive, ArchiveRestore, Bot, Brain, Database, Link2, MessageSquareDashed, MoreHorizontal, Pin, PinOff, SlidersHorizontal, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { HeaderActions } from '@/app/_shell/header-actions';
import { ChatBar } from '@/components/chat/chat-bar';
import { ChatLayout } from '@/components/chat/chat-layout';
import { MessagesSkeleton } from '@/components/chat/chat-loading';
import type { OpenDocument } from '@/components/chat/citation-popover';
import { ChatHome } from './chat-home';
import { Composer, KbChips, KbMenu, type KbOption } from '@/components/chat/composer';
import { ConnectorsPicker } from '@/components/chat/connectors-picker';
import { useApplyChatConnectors } from '@/hooks/chat-settings-queries';
import { ThreadSettingsButton, ThreadSettingsSheet } from '@/components/chat/thread-settings';
import { MemorySheet } from '@/components/memory/memory-sheet';
import { runningLine, ThreadMessages, visibleMessages } from '@/components/chat/thread-messages';
import { useThreadActions } from '@/components/chat/use-thread-actions';
import { DocumentPanel, useOpenDocument } from '@/components/knowledge/document-panel';
import { RetrievalTraceView } from '@/components/knowledge/retrieval-trace';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { DialogShell } from '@/components/shared/dialog-shell';
import { EmptyState } from '@/components/shared/empty-state';
import { FullTitle } from '@/components/shared/full-title';
import { QueryError } from '@/components/shared/query-states';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Input } from '@/components/ui/input';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { Skeleton } from '@/components/ui/skeleton';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import {
  type LiveTurn,
  useChatAgents,
  useDefaultAgent,
  useChatThread,
  useChatThreadPages,
  useCreateThread,
  useDeleteThread,
  useLiveTurn, useRejoinReply,
  abortAllReplies,
  useSendMessage,
  useStreamingThreadIds,
  useUpdateThread,
} from '@/hooks/chat-queries';
import { useFlagState } from '@/hooks/flag-queries';
import { useKnowledgeBaseNames } from '@/hooks/knowledge-queries';
import { useCan } from '@/hooks/me-queries';
import { useIsMobile } from '@/hooks/use-mobile';
import { useNarrower } from '@/hooks/use-narrower';
import { useSticky } from '@/hooks/use-sticky';
import { teamOfError } from '@/hooks/use-team';
import { SOMEONE_ELSES } from '@/lib/api';
import type { ChatAgent, ChatAttachment, ChatMessage, ChatThread, ChatThreadPatch, ChatThreadRow, MessageFeedback, SendInput, WidgetAction } from '@/lib/types/chat';
import type { RetrievalTrace } from '@/lib/types/knowledge-retrieval';

import { chatOwnsHeader } from './chat-list';

export function ChatWorkspace({ threadId }: { threadId?: string }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  const chatBar = chatOwnsHeader(useFlagState('area_tabs'), usePathname());
  const shell = chatBar ? <HeaderActions compact /> : undefined;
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
  useRejoinReply(threadId);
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
          shell={shell}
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
          shell={shell}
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
  shell,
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
  shell?: React.ReactNode;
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
  // A phone's bar, or a column squeezed by the sidebar and the chat list, has room for the title alone, so the agent,
  // knowledge, settings, memory and Share move into the menu.
  const [bar, squeezed] = useNarrower(480);
  const compact = useIsMobile() || squeezed;
  const [settingsOpen, setSettingsOpen] = React.useState(false);
  const [knowledgeOpen, setKnowledgeOpen] = React.useState(false);
  // A chat archived elsewhere takes the panel away; restoring it must not bring the panel back.
  React.useEffect(() => {
    if (readOnly) setSettingsOpen(false);
  }, [readOnly]);
  // These panels have no trigger of their own, so focus would fall to the page: it goes to the bar's button, or to the
  // more menu where the layout has none.
  const actionsButton = React.useRef<HTMLButtonElement>(null);
  const settingsButton = React.useRef<HTMLButtonElement>(null);
  const memoryButton = React.useRef<HTMLButtonElement>(null);
  const focusActions = () => actionsButton.current?.focus();
  const lastAssistant = [...messages].reverse().find((m) => m.role === 'assistant');
  const pausedOnBudget = lastAssistant?.budget?.state === 'waiting';
  // Replies name their agent once the conversation has had more than one (a handover).
  const severalAgents = !!t?.startAgentId || new Set(messages.flatMap((m) => (m.role === 'assistant' && m.agentName ? [m.agentName] : []))).size > 1;
  const handTo = (to: { id: string; name: string }, back = false) => onPatch(threadId, { agentId: to.id }, back ? `Back to ${to.name}` : `${to.name} has the chat`);
  const share = () => onCopy(`${window.location.origin}/chat/${threadId}`, 'Link copied. People with access to this workspace can open it read-only.');
  const changeKnowledge = (ids: string[]) => onPatch(threadId, { kbIds: ids }, 'Knowledge updated for the next answer');
  const newerVersion = t && agent && agent.version !== t.agentVersion ? `v${agent.version} is live; new chats use it` : null;
  const kbNamesShown = t?.kbNames.join(', ');

  if (someoneElses)
    return (
      <>
        <ChatBar shell={shell}>
          <span className="truncate px-1 text-sm font-semibold">Someone else’s conversation</span>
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
        <ChatBar shell={shell}>
          <span className="truncate px-1 text-sm font-semibold">Chat not found</span>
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
      <ChatBar
        ref={bar}
        shell={shell}
        controls={
          t && (
            <div className="flex shrink-0 items-center gap-1">
              {!compact && (
                <>
                  {owner && !t.archived && <ThreadSettingsButton ref={settingsButton} onClick={() => setSettingsOpen(true)} />}
                  {owner && (
                    <Tooltip>
                      <TooltipTrigger asChild>
                        <Button ref={memoryButton} variant="ghost" size="sm" onClick={() => setMemoryOpen(true)} data-testid="memory-button">
                          <Brain className="size-4" /> <span className="sr-only @min-[1000px]/chat-bar:not-sr-only">Memory</span>
                        </Button>
                      </TooltipTrigger>
                      <TooltipContent>Memory</TooltipContent>
                    </Tooltip>
                  )}
                  <Tooltip>
                    <TooltipTrigger asChild>
                      <Button variant="outline" size="sm" onClick={share}>
                        <Link2 className="size-4" /> <span className="sr-only @min-[1000px]/chat-bar:not-sr-only">Share</span>
                      </Button>
                    </TooltipTrigger>
                    <TooltipContent>Share</TooltipContent>
                  </Tooltip>
                </>
              )}
              {(owner || compact) && (
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button ref={actionsButton} variant="ghost" size="icon" className="size-8" aria-label="Chat actions">
                      <MoreHorizontal className="size-4" />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end" className={compact ? 'w-64' : undefined}>
                    {compact && (
                      <>
                        <DropdownMenuItem asChild>
                          <Link href={`/build/agents/${t.agentId}`}>
                            <Bot className="size-4" /> <span className="truncate">{t.agentName} · v{t.agentVersion}</span>
                          </Link>
                        </DropdownMenuItem>
                        {newerVersion && <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">{newerVersion}</DropdownMenuLabel>}
                        {picksKnowledge &&
                          (readOnly ? (
                            kbNamesShown && <DropdownMenuLabel className="text-xs font-normal text-muted-foreground">Knowledge: {kbNamesShown}</DropdownMenuLabel>
                          ) : (
                            <DropdownMenuItem onClick={() => setKnowledgeOpen(true)}>
                              <Database className="size-4" /> <span className="truncate">{kbNamesShown ? `Knowledge: ${kbNamesShown}` : 'Add knowledge'}</span>
                            </DropdownMenuItem>
                          ))}
                        <DropdownMenuSeparator />
                        {owner && !t.archived && (
                          <DropdownMenuItem onClick={() => setSettingsOpen(true)}>
                            <SlidersHorizontal className="size-4" /> Thread settings
                          </DropdownMenuItem>
                        )}
                        {owner && (
                          <DropdownMenuItem onClick={() => setMemoryOpen(true)} data-testid="memory-button">
                            <Brain className="size-4" /> Memory
                          </DropdownMenuItem>
                        )}
                        <DropdownMenuItem onClick={share}>
                          <Link2 className="size-4" /> Share
                        </DropdownMenuItem>
                        {owner && <DropdownMenuSeparator />}
                      </>
                    )}
                    {owner && (
                      <>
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
                      </>
                    )}
                  </DropdownMenuContent>
                </DropdownMenu>
              )}
            </div>
          )
        }
      >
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
          // The title takes only the room the rest of the bar leaves, so it is cut before a knowledge base's name is.
          <div className="flex max-w-max min-w-12 flex-1 basis-32">
            <FullTitle
              text={t.title}
              className="max-w-md"
              textClass="min-h-7 px-1 text-sm font-semibold"
              onSelect={
                owner
                  ? () => {
                      setTitleDraft(t.title);
                      setEditingTitle(true);
                    }
                  : undefined
              }
            />
          </div>
        ) : query.isError ? (
          <span className="truncate px-1 text-sm font-semibold">Chat</span>
        ) : (
          <Skeleton className="h-5 w-48" />
        )}
        {t && !compact && !editingTitle && (
          <>
            <Tooltip>
              <TooltipTrigger asChild>
                <Link href={`/build/agents/${t.agentId}`} className="inline-flex min-h-6 max-w-56 min-w-6 items-center gap-1 text-xs text-muted-foreground hover:text-foreground hover:underline">
                  <Bot className="size-3.5 shrink-0" /> <span className="truncate">{t.agentName} · v{t.agentVersion}</span>
                </Link>
              </TooltipTrigger>
              <TooltipContent className="max-w-80 break-words">
                {t.agentName} · v{t.agentVersion}
                {newerVersion && <span className="block">{newerVersion}</span>}
              </TooltipContent>
            </Tooltip>
            {newerVersion && <span className="hidden shrink-0 text-[11px] text-muted-foreground @6xl/chat-bar:inline">({newerVersion})</span>}
            {picksKnowledge && <KbChips kbs={kbs} within={within} value={t.kbIds} onChange={changeKnowledge} disabled={readOnly} agentName={agent?.name} oneLine />}
          </>
        )}
      </ChatBar>
      {t && owner && <MemorySheet agentId={t.agentId} agentName={t.agentName} open={memoryOpen} onOpenChange={setMemoryOpen} onClosedFocus={() => (memoryButton.current ?? actionsButton.current)?.focus()} />}
      {t && owner && !t.archived && (
        <ThreadSettingsSheet key={t.id} threadId={t.id} open={settingsOpen} onOpenChange={setSettingsOpen} onClosedFocus={() => (settingsButton.current ?? actionsButton.current)?.focus()} />
      )}
      {t && (
        <DialogShell
          open={knowledgeOpen}
          onOpenChange={setKnowledgeOpen}
          onCloseAutoFocus={(e) => {
            e.preventDefault();
            focusActions();
          }}
          size="sm" title="Knowledge"
          description={within && agent ? `${agent.name} can answer from` : 'Answer from these knowledge bases'}
        >
          <KbMenu within={within} agentName={agent?.name} value={t.kbIds} onChange={changeKnowledge} />
          {/* After the search, so the dialog opens on it and not on a remove button. */}
          {t.kbIds.length > 0 && (
            <div className="mt-3">
              <KbChips kbs={kbs} value={t.kbIds} onChange={changeKnowledge} picker={false} />
            </div>
          )}
        </DialogShell>
      )}

      {query.isPending && !live ? (
        <MessagesSkeleton />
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
        <div className="mx-auto w-full max-w-3xl p-3 pb-2">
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
            compact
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
