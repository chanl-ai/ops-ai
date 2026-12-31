'use client';

import * as React from 'react';
import { useCurrentPerson } from '@/hooks/auth-queries';
import Link from 'next/link';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { Archive, ArchiveRestore, Bot, Brain, Database, Link2, Maximize2, MessageSquareDashed, Pin, PinOff, SlidersHorizontal, Trash2 } from 'lucide-react';
import { toast } from 'sonner';

import { HeaderMenu } from '@/app/_shell/header-menu';
import { ChatBar, useBarSlots } from '@/components/chat/chat-bar';
import { ChatLayout } from '@/components/chat/chat-layout';
import { ChangeDetail, ChangeStrip } from '@/components/chat/change-card';
import { DeleteChatDialog, type ChatToDelete } from '@/components/chat/delete-chat-dialog';
import { type DocumentLine, DocumentsInChat } from '@/components/chat/document-card';
import { DocumentStrip } from '@/components/chat/document-strip';
import { MessagesSkeleton } from '@/components/chat/chat-loading';
import type { OpenDocument } from '@/components/chat/citation-popover';
import { ChatHome } from './chat-home';
import { Composer, KbChips, KbMenu, type KbOption } from '@/components/chat/composer';
import { ConnectorsPicker } from '@/components/chat/connectors-picker';
import { useApplyChatConnectors } from '@/hooks/chat-settings-queries';
import { ThreadSettingsSheet } from '@/components/chat/thread-settings';
import { MemorySheet } from '@/components/memory/memory-sheet';
import { runningLine, ThreadMessages, visibleMessages } from '@/components/chat/thread-messages';
import { useThreadActions } from '@/components/chat/use-thread-actions';
import { DocumentPane } from '@/components/documents/document-pane';
import { DocumentPanel, useOpenDocument } from '@/components/knowledge/document-panel';
import { RetrievalTraceView } from '@/components/knowledge/retrieval-trace';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { DialogShell } from '@/components/shared/dialog-shell';
import { EmptyState } from '@/components/shared/empty-state';
import { FullTitle } from '@/components/shared/full-title';
import { QueryError } from '@/components/shared/query-states';
import { SplitView } from '@/components/shared/setting/split-view';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { DropdownMenuItem, DropdownMenuLabel, DropdownMenuSeparator } from '@/components/ui/dropdown-menu';
import { SidebarTrigger } from '@/components/ui/sidebar';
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
  useFinishedReply,
  useLiveTurn,
  useRejoinReply,
  abortAllReplies,
  useSendMessage,
  useStreamingThreadIds,
  useUpdateThread,
} from '@/hooks/chat-queries';
import { useFlagState } from '@/hooks/flag-queries';
import { useKnowledgeBaseNames } from '@/hooks/knowledge-queries';
import { useCan } from '@/hooks/me-queries';
import { useSticky } from '@/hooks/use-sticky';
import { teamOfError } from '@/hooks/use-team';
import { useWide } from '@/hooks/use-wide';
import { isOffered, useReplyChanges, useWrittenItem } from '@/hooks/written-queries';
import { SOMEONE_ELSES } from '@/lib/api';
import { askFirst, heldByPage } from '@/lib/leave';
import type { ChatAgent, ChatAttachment, ChatMessage, ChatThread, ChatThreadPatch, ChatThreadRow, MessageFeedback, SendInput, WidgetAction } from '@/lib/types/chat';
import type { RetrievalTrace } from '@/lib/types/knowledge-retrieval';
import type { ReplyChange } from '@/lib/types/written';
import { takeAsk, type DocumentAsk } from '@/lib/written/ask';
import { documentToOpen, itemsIn, replyWrites, writtenIn } from '@/lib/written/in-chat';
import { cn } from '@/lib/utils';

import { chatOwnsHeader } from './chat-list';

export function ChatWorkspace({ threadId }: { threadId?: string }) {
  const router = useRouter();
  const searchParams = useSearchParams();
  // With no site header the bar holds what that header would.
  const app = chatOwnsHeader(useFlagState('area_tabs'), usePathname());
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
  const [deleting, setDeleting] = React.useState<ChatToDelete | null>(null);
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
          app={app}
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
        <NewChat
          agents={agents}
          me={me}
          initialAgentId={searchParams.get('agent') ?? undefined}
          app={app}
          creating={create.isPending}
          onStart={({ openDocument, title }, wide, agentId, kbIds, text, attachments, connectorsOff, skill, ask) => {
            // On a phone the document covers the chat, so the reply is shown first.
            const beside = openDocument && wide ? `?document=${encodeURIComponent(openDocument)}` : '';
            // The first message ends on the new chat's address, so the document beside saves or asks before a chat exists.
            return askFirst(`/chat/new${beside}`, async (asked) => {
              try {
                // Named after its document: first messages about the same customer all begin alike in the chat list.
                const t = await create.mutateAsync({ agentId, kbIds, title });
                // The connectors chosen on the home go onto the chat before its first message, so that message uses them.
                if (connectorsOff.length) await applyConnectors.mutateAsync({ threadId: t.id, off: connectorsOff });
                chat.send(t.id, { content: text, attachments, skill, openDocument, selection: ask?.selection });
                const href = `/chat/${t.id}${beside}`;
                if (asked || !heldByPage(href)) router.push(href);
              } catch (e) {
                toast.error('Couldn’t start the chat', { description: (e as Error).message });
              }
            });
          }}
        />
      )}

      <DocumentPanel {...doc.panel} />
      <DetailSheet open={!!trace} onOpenChange={(o) => !o && setTrace(null)} title="How this answer was found" description={trace ? `“${trace.question}”` : undefined} widthClass="sm:max-w-3xl" testId="chat-trace-sheet">
        {trace && <RetrievalTraceView trace={trace} />}
      </DetailSheet>

      <DeleteChatDialog chat={deleting} openId={threadId} onClose={() => setDeleting(null)} />
    </ChatLayout>
  );
}

type HomeProps = React.ComponentProps<typeof ChatHome>;

/** The new chat, beside the document it is about when the address names one (the Library's Open chat). */
function NewChat({ app, onStart, ...home }: Omit<HomeProps, 'onStart' | 'about' | 'agentSlot'> & { app: boolean; onStart: (about: { openDocument?: string; title?: string }, wide: boolean, ...start: Parameters<HomeProps['onStart']>) => ReturnType<HomeProps['onStart']> }) {
  const router = useRouter();
  const openId = useSearchParams().get('document') ?? undefined;
  const wide = useWide();
  const item = useWrittenItem(openId ?? '', 0, !!openId);
  const [ask, setAsk] = React.useState<DocumentAsk | null>(null);
  React.useEffect(() => {
    const left = takeAsk('new');
    if (left) setAsk(left);
  }, []);
  // A narrow window has no room beside the chat, so the document is opened over it and closed back to it.
  const [opened, setOpened] = React.useState(false);
  const over = !!openId && !wide && opened;
  const { slots, refs } = useBarSlots();
  const [agentSlot, setAgentSlot] = React.useState<HTMLElement | null>(null);
  const start = <ChatHome {...home} agentSlot={agentSlot} ask={ask} about={openId ? { id: openId, title: item.data?.title, toFill: item.data?.toFill?.items.some((i) => i.kind === 'fact') } : undefined} onOpenDocument={openId && !wide ? () => setOpened(true) : undefined} onStart={(...a) => onStart({ openDocument: openId, title: item.data?.title }, wide, ...a)} />;
  const pane = openId && (wide || over) ? (
    <DocumentPane
      key={openId}
      id={openId}
      items={[{ id: openId, title: item.data?.title, revision: 0, writing: false }]}
      bar={slots}
      narrow={!wide}
      onClose={() => (wide ? router.replace('/chat') : setOpened(false))}
      onAsk={(a) => {
        setAsk(a);
        // The document covers the chat, so the chat is shown before the ask starts it.
        setOpened(false);
      }}
      busy={home.creating}
    />
  ) : undefined;
  return (
    <>
      <ChatBar
        sidebar={app && !over}
        document={{ open: !!pane, refs }}
        controls={<div ref={setAgentSlot} className={cn('max-w-56 min-w-0', over ? 'hidden' : 'flex')} />}
        menu={
          <HeaderMenu app={app}>
            {openId && (
              <DropdownMenuItem asChild>
                <Link href={`/work/library/${encodeURIComponent(openId)}`} data-testid="document-pane-library">
                  <Maximize2 className="size-4" /> Open page
                </Link>
              </DropdownMenuItem>
            )}
          </HeaderMenu>
        }
      >
        <span className="truncate px-1 text-sm font-semibold">New chat</span>
      </ChatBar>
      <SplitView
        id="chat-document"
        fill
        defaultLeft={38}
        leftMin="28"
        rightMin="35"
        left={
          <>
            {/* Hidden and not removed, so what was typed in the box is still there. */}
            <div className={cn('min-h-0 min-w-0 flex-1 flex-col', over ? 'hidden' : 'flex')}>{start}</div>
            {over && pane}
          </>
        }
        right={wide ? pane : undefined}
      />
    </>
  );
}

/** The documents a reply already opened, so coming back to the chat does not open one the person closed. */
const openedByItself = new Set<string>();

function ThreadView({
  app,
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
  /** The page has no site header, so the bar holds the sidebar's trigger, search and notifications. */
  app: boolean;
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

  // The open document is in the address, so a link opens it; beside the chat from 1024 px, over it below that.
  const openId = useSearchParams().get('document');
  const wide = useWide();
  const showDocument = React.useCallback((id: string | null, step = true) => {
    const q = new URLSearchParams(window.location.search);
    if (id) q.set('document', id);
    else q.delete('document');
    const to = `${window.location.pathname}${q.size ? `?${q}` : ''}`;
    // A person's own click adds a step, so a phone's Back returns to the chat.
    if (id && step) window.history.pushState(null, '', to);
    else window.history.replaceState(null, '', to);
  }, []);
  // Words typed under an open "which one?" are its answer too.
  const asked = messages.at(-1)?.question;
  const send = (input: SendInput, cutFrom?: string) => {
    // A message about a chosen part, or one sent again, is not an answer: the service takes neither with one.
    const typed = isOffered('answer') && asked && !asked.answer && !input.answer && !cutFrom && !input.selection && !input.regenerate && !input.retry && !input.edit && input.content.trim();
    const sent = typed ? { ...input, answer: { questionId: asked.id, text: typed } } : input;
    onSend(openId ? { openDocument: openId, ...sent } : sent, cutFrom);
  };
  const items = itemsIn(messages, t?.documentIds, openId);
  const toOpen = documentToOpen(t?.documentIds, messages);
  const changes = useReplyChanges(replyWrites(messages)).data;
  // The card a document was opened from has the focus back once the document is closed.
  const opener = React.useRef<HTMLElement | null>(null);
  const closing = React.useRef(false);
  React.useEffect(() => {
    if (openId) return;
    if (closing.current) opener.current?.focus();
    closing.current = false;
  }, [openId]);
  const documents = { openId, open: (id: string, from?: HTMLElement | null) => ((opener.current = from ?? null), showDocument(id)),titleOf: (id: string) => items.find((i) => i.id === id)?.title, nameNow: (id: string) => changes?.find((c) => c.documentId === id)?.title, deleted: (id: string) => !!changes?.some((c) => c.documentId === id && c.unavailable === 'deleted'), change: (turnId: string, id: string) => changes?.find((c) => c.turnId === turnId && c.documentId === id), detail: (change: ReplyChange, line: DocumentLine) => <ChangeDetail change={change} line={line} /> };
  // The first item a new reply writes opens by itself, once: closing it, or picking another tab, is the person's answer
  // for the rest of that reply. Nothing moves when the open one is among those it writes, or while the person types in one.
  const finishedId = useFinishedReply(threadId);
  const reply = live?.assistant ?? messages.find((m) => m.id === finishedId);
  const fresh = reply && writtenIn(reply).find((w) => w.id && w.kind !== 'sheet')?.id;
  const freshKey = reply && fresh ? reply.id : undefined;
  React.useEffect(() => {
    if (!fresh || !freshKey || openedByItself.has(freshKey)) return;
    // Marked on a narrow window too, so widening it later does not open an old document.
    openedByItself.add(freshKey);
    if (wide && !document.activeElement?.closest('[data-testid="document"], [data-deck]')) showDocument(fresh, false);
  }, [fresh, freshKey, wide, showDocument]);

  const notFound = query.isError && (query.error as { status?: number }).status === 404;
  const someoneElses = query.isError && (query.error as { code?: string }).code === SOMEONE_ELSES;
  const owner = !!t && !!me && t.owner === me;
  const readOnly = !t || !owner || t.archived;
  // Picking knowledge searches the bases list, which a reader without knowledge.view in the team (a chat user) is refused.
  const picksKnowledge = useCan('knowledge', 'view') === true;
  // What I remember is the person's own memories with this agent, so only the chat's owner is offered it.
  const [memoryOpen, setMemoryOpen] = React.useState(false);
  const { slots, refs } = useBarSlots();
  const [settingsOpen, setSettingsOpen] = React.useState(false);
  const [knowledgeOpen, setKnowledgeOpen] = React.useState(false);
  // A chat archived elsewhere takes the panel away; restoring it must not bring the panel back.
  React.useEffect(() => {
    if (readOnly) setSettingsOpen(false);
  }, [readOnly]);
  // These panels are opened from the menu, so closing one gives the focus back to its button.
  const actionsButton = React.useRef<HTMLButtonElement>(null);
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

  // What was asked on the Library's page is sent once the chat is read, after a reply that is still going.
  const mayWrite = !readOnly && !pausedOnBudget;
  const [left, setLeft] = React.useState<DocumentAsk | null>(null);
  React.useEffect(() => {
    const ask = takeAsk(threadId);
    if (ask) setLeft(ask);
  }, [threadId]);
  React.useEffect(() => {
    if (!left || !t || streaming) return;
    setLeft(null);
    if (mayWrite) onSend(left);
    else toast.error('This chat takes no messages now', { description: 'Start a new chat about the document instead.' });
  }, [left, t, streaming, mayWrite, onSend]);

  if (someoneElses)
    return (
      <>
        <ChatBar sidebar={app} menu={<HeaderMenu app={app} />}>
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
        <ChatBar sidebar={app} menu={<HeaderMenu app={app} />}>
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

  const lastReply = openId ? messages.findLast((m) => m.turnId && documents.change(m.turnId, openId)) : undefined;
  const lastChange = lastReply && documents.change(lastReply.turnId!, openId!);
  const pane = openId && (
    <DocumentPane key={threadId} id={openId} items={streaming ? items : items.map((i) => ({ ...i, writing: false }))} bar={slots} narrow={!wide} onPick={(id) => showDocument(id, false)} onClose={() => ((closing.current = true), showDocument(null))}
      changed={lastChange?.unavailable ? undefined : lastChange?.line}
      foot={!wide && lastChange && !lastChange.made && !lastChange.unavailable ? <ChangeStrip key={`${lastChange.turnId}-${lastChange.documentId}`} change={lastChange} /> : undefined}
      busy={streaming}
      onAsk={
        mayWrite
          ? (ask) => {
              send(ask);
              // On a phone the document covers the chat, so the reply is shown first.
              if (!wide) showDocument(null);
            }
          : undefined
      }
    />
  );
  const over = !wide && !!pane;
  const chatBar = (
    <ChatBar
      sidebar={app && !over}
      document={{ open: !!pane, refs }}
      menu={
        <HeaderMenu app={app} button={actionsButton}>
          {t && (
            <>
              {openId && (
                <>
                  <DropdownMenuItem asChild>
                    <Link href={`/work/library/${encodeURIComponent(openId)}`} data-testid="document-pane-library">
                      <Maximize2 className="size-4" /> Open page
                    </Link>
                  </DropdownMenuItem>
                  <DropdownMenuSeparator />
                </>
              )}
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
              {owner && (
                <>
                  <DropdownMenuSeparator />
                  {!t.archived && (
                    <DropdownMenuItem onClick={() => onPatch(t.id, { pinned: !t.pinned }, t.pinned ? 'Unpinned' : 'Pinned')}>
                      {t.pinned ? <PinOff className="size-4" /> : <Pin className="size-4" />} {t.pinned ? 'Unpin' : 'Pin'}
                    </DropdownMenuItem>
                  )}
                  <DropdownMenuItem onClick={() => onArchive(t)}>
                    {t.archived ? <ArchiveRestore className="size-4" /> : <Archive className="size-4" />} {t.archived ? 'Restore' : 'Archive'}
                  </DropdownMenuItem>
                  <DropdownMenuItem variant="destructive" onClick={() => onDelete(t)}>
                    <Trash2 className="size-4" /> Delete
                  </DropdownMenuItem>
                </>
              )}
            </>
          )}
        </HeaderMenu>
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
          placeholder="Name this chat"
          data-testid="chat-title-edit"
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
    </ChatBar>
  );
  const conversation = (
    <div className={cn('min-h-0 min-w-0 flex-1 flex-col', over ? 'hidden' : 'flex')}>
      {t && owner && <MemorySheet agentId={t.agentId} agentName={t.agentName} open={memoryOpen} onOpenChange={setMemoryOpen} onClosedFocus={focusActions} />}
      {t && owner && !t.archived && (
        <ThreadSettingsSheet key={t.id} threadId={t.id} open={settingsOpen} onOpenChange={setSettingsOpen} onClosedFocus={focusActions} />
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
              <KbChips kbs={kbs} value={t.kbIds} onChange={changeKnowledge} />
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
          onSend={send}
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
          {!wide && !openId && toOpen && (
            <DocumentStrip item={items.find((i) => i.id === toOpen) ?? { id: toOpen, revision: 0, writing: false }} onOpen={() => showDocument(toOpen)} />
          )}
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
            onSend={(text, files, skill) => send({ content: text, attachments: files.length ? files : undefined, skill })}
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
          <p className="mt-1.5 hidden text-center text-xs text-muted-foreground sm:block">Answers can be wrong; check the cited documents. Actions the agent drafts wait for approval.</p>
        </div>
      )}
    </div>
  );
  return (
    <DocumentsInChat.Provider value={documents}>
      {chatBar}
      <SplitView
        id="chat-document"
        fill
        defaultLeft={38}
        leftMin="28"
        rightMin="35"
        left={
          <>
            {conversation}
            {over && pane}
          </>
        }
        right={wide && pane ? pane : undefined}
      />
    </DocumentsInChat.Provider>
  );
}
