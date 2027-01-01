'use client';

import * as React from 'react';
import { Database, Paperclip, Plus, Slash, X } from 'lucide-react';

import { AttachmentPreview } from '@/components/chat/attachment-preview';
import { missingInputs, type PickedSkill, SkillChip, SkillInputsDialog, SkillMenu, toPick } from '@/components/chat/skill-menu';
import { KbDot } from '@/components/knowledge/knowledge-meta';
import { CaretMenu, type MenuRow } from '@/components/shared/caret-menu';
import { ChatPrompt } from '@/components/shared/chat-blocks';
import { ChatButton, chatQuiet } from '@/components/shared/chat-button';
import { AddDocumentsDialog } from '@/components/shared/add-documents-dialog';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { Command, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList } from '@/components/ui/command';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { useFileDetails } from '@/hooks/file-queries';
import { chatAgentOptions, useOptionSearch } from '@/hooks/options-queries';
import { useKnowledgeBaseSearch } from '@/hooks/knowledge-queries';
import { readDraft, writeDraft } from '@/lib/chat-drafts';
import type { ChatAttachment, SkillPick } from '@/lib/types/chat';
import { cn } from '@/lib/utils';

const MAX = 8000;
/** Height the / and @ menus need above the composer; with less room they open below it. */
const MENU_ROOM = 340;

/** Room between `el` and the top of the area it scrolls in, which ends at that area's header. */
function roomAbove(el: HTMLElement): number {
  let p = el.parentElement;
  while (p && !/(auto|scroll)/.test(getComputedStyle(p).overflowY)) p = p.parentElement;
  return el.getBoundingClientRect().top - (p ? p.getBoundingClientRect().top : 0);
}

export interface KbOption {
  id: string;
  name: string;
  color: string;
}

/** The knowledge bases a conversation grounds its answers in, as removable chips under the list that adds one (KbMenu). */
export function KbChips({ kbs, value, onChange }: { /** Names the chips: the ones the page looked up by id. */ kbs: KbOption[]; value: string[]; onChange: (ids: string[]) => void }) {
  // The remove button leaves with its chip, so focus moves to the list's search first.
  const remove = (id: string, from: HTMLElement) => {
    from.closest('[role="dialog"]')?.querySelector<HTMLElement>('[cmdk-input]')?.focus();
    onChange(value.filter((v) => v !== id));
  };
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      {value
        .map((id) => kbs.find((k) => k.id === id) ?? { id, name: id, color: 'slate' })
        .map((k) => (
          <Badge key={k.id} variant="outline" className="h-7 gap-1.5 rounded-full bg-background pr-0 pl-2 font-normal">
            <KbDot color={k.color} className="size-2 shrink-0" />
            <span className="max-w-40 min-w-0 truncate" title={k.name}>
              {k.name}
            </span>
            <Button type="button" variant="ghost" size="icon" className="size-6 shrink-0 rounded-full" onClick={(e) => remove(k.id, e.currentTarget)} aria-label={`Remove ${k.name}`}>
              <X className="size-3" />
            </Button>
          </Badge>
        ))}
    </div>
  );
}

export function KbMenu({ within, agentName, value, onChange }: { within?: string[]; agentName?: string; value: string[]; onChange: (ids: string[]) => void }) {
  const [search, setSearch] = React.useState('');
  const found = useKnowledgeBaseSearch(search, true, within);
  const list = found.data ?? [];
  const toggle = (id: string) => onChange(value.includes(id) ? value.filter((v) => v !== id) : [...value, id]);
  return (
    <Command shouldFilter={false}>
      <CommandInput value={search} onValueChange={setSearch} placeholder="Search knowledge bases" data-testid="chat-knowledge-search" />
      <CommandList className="max-h-64">
        <CommandEmpty>{found.isFetching ? 'Searching…' : within?.length === 0 ? `${agentName ?? 'This agent'} has no knowledge bases. A builder adds them on its page.` : 'No knowledge bases match.'}</CommandEmpty>
        <CommandGroup>
          {list.map((k) => {
            const on = value.includes(k.id);
            return (
              <CommandItem key={k.id} value={k.name} onSelect={() => toggle(k.id)} aria-checked={on} role="menuitemcheckbox">
                <Checkbox checked={on} tabIndex={-1} aria-hidden />
                <KbDot color={k.color} />
                <span className="truncate">{k.name}</span>
              </CommandItem>
            );
          })}
        </CommandGroup>
      </CommandList>
    </Command>
  );
}

/** An agent the person can hand the chat to by typing @. */
export interface MentionOption {
  id: string;
  name: string;
  role: string;
}

// "@" at the start or after a space, then the name typed so far, at the end of the text.
const MENTION = /(^|\s)@([\w-]*)$/;
// "/" at the start or after a space, then the skill searched for so far, at the end of the text.
const SLASH = /(^|\s)\/([^\s/]*)$/;

export function Composer({
  onSend,
  streaming,
  stopping,
  onStop,
  disabledReason,
  placeholder,
  footer,
  autoFocus,
  canAttach = true,
  mentionExcept,
  onMention,
  draftKey,
  skillsFor,
  runningLine,
  compact,
  starter,
}: {
  /** Puts these words in the empty box and the caret after them; a new object asks again. */
  starter?: { text: string } | null;
  /** Returns `whenDone` when the message has not gone yet (a page beside is asking): the box clears only once it has. */
  onSend: (text: string, attachments: ChatAttachment[], skill?: SkillPick) => void | { whenDone: Promise<void> };
  streaming: boolean;
  /** Stop was pressed; the reply has not ended yet. */
  stopping?: boolean;
  onStop: () => void;
  /** What the running reply is doing, beside Stop (see `runningLine` in thread-messages). */
  runningLine?: string;
  /** The chat pages' shorter empty box (ChatPrompt). */
  compact?: boolean;
  /** When set, the composer is read-only and says why. */
  disabledReason?: React.ReactNode;
  placeholder: string;
  footer?: React.ReactNode;
  autoFocus?: boolean;
  /** False where attachments have no route, as in the embedded chat. */
  canAttach?: boolean;
  /**
   * With it, @ searches the agents the person may chat with on the server (hooks/options-queries.ts); choosing one
   * calls it and removes the @name from the text.
   */
  onMention?: (agent: MentionOption) => void;
  /** The agent that has the chat, left out of the @ list. */
  mentionExcept?: string;
  /** Keeps the unsent text under this key for the tab (the chat's id, or "new" on Chat's home). */
  draftKey?: string;
  /** The agent whose skills / offers; without it / is plain text. */
  skillsFor?: { id: string; name: string };
}) {
  const [text, setTextState] = React.useState('');
  React.useEffect(() => {
    setTextState(readDraft(draftKey));
  }, [draftKey]);
  const setText = (next: string) => {
    setTextState(next);
    writeDraft(draftKey, next);
  };
  // Files for the next message, uploaded or picked from Files in the Attach dialog.
  const [files, setFiles] = React.useState<ChatAttachment[]>([]);
  // The attached file open in the side sheet, if any.
  const [previewing, setPreviewing] = React.useState<ChatAttachment | null>(null);
  const [attaching, setAttaching] = React.useState(false);
  const [adding, setAdding] = React.useState(false);
  const fileDetails = useFileDetails();
  const attach = async (ids: string[]) => {
    setAdding(true);
    try {
      const found = await fileDetails(ids.filter((id) => !files.some((f) => f.fileId === id)));
      setFiles([...files, ...found.map((f) => ({ fileId: f.id, name: f.name, size: f.size }))]);
      setAttaching(false);
    } finally {
      setAdding(false);
    }
  };
  // The skill picked for the next message, shown as a chip; `filling` while the dialog asks for its missing inputs.
  const [skill, setSkill] = React.useState<PickedSkill | null>(null);
  const [filling, setFilling] = React.useState(false);
  React.useEffect(() => {
    setSkill(null);
    setFilling(false);
  }, [draftKey, skillsFor?.id]);
  const tooLong = text.length > MAX;
  const canSend = !disabledReason && !streaming && (!!text.trim() || !!skill) && !tooLong && !filling;
  const slash = skillsFor && !filling ? SLASH.exec(text) : null;
  const pickSkill = (p: PickedSkill) => {
    setText(text.replace(SLASH, '$1').trimEnd());
    setSkill(p);
  };
  const typed = onMention && !slash ? MENTION.exec(text) : null;
  const found = useOptionSearch(chatAgentOptions, typed?.[2] ?? '', !!typed);
  const matches = React.useMemo<MenuRow<MentionOption>[]>(
    () =>
      (found.data?.pages ?? [])
        .flatMap((p) => p.data)
        .filter((o) => o.id !== mentionExcept)
        .map((o) => ({ key: o.id, label: o.label, trailing: o.hint, pick: { id: o.id, name: o.label, role: o.hint ?? '' } })),
    [found.data, mentionExcept],
  );
  const [active, setActive] = React.useState('');
  React.useEffect(() => {
    if (!matches.some((r) => r.key === active)) setActive(matches[0]?.key ?? '');
  }, [matches, active]);
  const loadMore = React.useCallback(() => {
    if (found.hasNextPage && !found.isFetchingNextPage) void found.fetchNextPage();
  }, [found]);
  // The menus open above the composer, unless it sits near the top (Chat's home), where they would run under the header.
  const box = React.useRef<HTMLDivElement>(null);
  // A chip's remove button leaves with the chip, so focus goes to the message box first.
  const focusText = () => box.current?.querySelector('textarea')?.focus();
  // What was picked in the narrow box's menu: the focus goes to the text instead of back to the menu's button.
  const picked = React.useRef<'files' | 'skill' | null>(null);
  const startSkill = () => setText(text && !/\s$/.test(text) ? `${text} /` : `${text}/`);
  // Words the page starts the message with: put in an empty box, with the caret after them, and nothing sent.
  React.useEffect(() => {
    const field = box.current?.querySelector('textarea');
    if (!starter || !field) return;
    const next = field.value.trim() ? field.value : starter.text;
    setText(next);
    field.focus();
    requestAnimationFrame(() => field.setSelectionRange(next.length, next.length));
  }, [starter]);
  const [below, setBelow] = React.useState(false);
  const menuOpen = !!slash || !!typed;
  React.useLayoutEffect(() => {
    if (menuOpen && box.current) setBelow(roomAbove(box.current) < MENU_ROOM);
  }, [menuOpen]);
  const menuPlace = below ? 'top-full mt-2' : 'bottom-full mb-2';
  const mention = (a: MentionOption) => {
    setText(text.replace(MENTION, '$1').trimEnd());
    onMention!(a);
  };
  // The caret stays in the text while the @ list is open, so the text's arrow keys, Enter and Escape drive the list,
  // caught before the prompt's own Enter sends the message.
  const mentionKeys = (e: React.KeyboardEvent) => {
    if (!typed || !(e.target instanceof HTMLTextAreaElement)) return;
    const i = matches.findIndex((r) => r.key === active);
    const go = (key: string | undefined) => (e.preventDefault(), e.stopPropagation(), key !== undefined && setActive(key));
    if (e.key === 'ArrowDown' && matches.length) go(matches[(i + 1) % matches.length].key);
    else if (e.key === 'ArrowUp' && matches.length) go(matches[(i - 1 + matches.length) % matches.length].key);
    else if (e.key === 'Enter' && !e.shiftKey && i >= 0) (go(undefined), mention(matches[i].pick));
    else if (e.key === 'Escape') (go(undefined), setText(text.replace(MENTION, '$1')));
  };

  const sendWith = (picked: PickedSkill | null) => {
    const attachments = files;
    // A skill sent with no words of its own asks for what the skill does.
    const held = onSend(text.trim() || (picked ? `Use ${picked.label}.` : ''), attachments, picked ? toPick(picked) : undefined);
    const clear = () => {
      setText('');
      setSkill(null);
      setFilling(false);
      setFiles([]);
    };
    if (held) void held.whenDone.then(clear);
    else clear();
  };
  // Required inputs still empty hold the send back and ask for just those.
  const send = () => {
    if (!canSend) return;
    if (skill && missingInputs(skill).length) setFilling(true);
    else sendWith(skill);
  };

  if (disabledReason)
    return <div className="rounded-lg border border-dashed bg-muted/30 px-4 py-3 text-sm text-muted-foreground">{disabledReason}</div>;

  return (
    <div ref={box} className="relative" onKeyDownCapture={mentionKeys} onKeyDown={(e) => {
        if (e.key === 'Escape' && slash) setText(text.replace(SLASH, '$1'));
        // Backspace in an empty box takes the skill off, as it would a token typed before the text.
        if (e.key === 'Backspace' && skill && !text && e.target instanceof HTMLTextAreaElement) setSkill(null);
      }}
    >
      {slash && skillsFor && <SkillMenu agentId={skillsFor.id} agentName={skillsFor.name} query={slash[2]} onPick={pickSkill} className={menuPlace} />}
      {filling && skill && (
        <SkillInputsDialog picked={skill} onCancel={() => setFilling(false)} onDone={(inputs) => sendWith({ ...skill, inputs: { ...skill.inputs, ...inputs } })} />
      )}
      {typed && (
        <CaretMenu<MentionOption>
          rect={() => box.current?.getBoundingClientRect() ?? null}
          label="Hand this chat to"
          status={found.isPending ? 'loading' : found.isError ? 'error' : 'ready'}
          sections={matches.length ? [{ label: 'Hand this chat to', rows: matches }] : []}
          active={active}
          onActive={setActive}
          onPick={(r) => mention(r.pick)}
          onDismiss={() => setText(text.replace(MENTION, '$1'))}
          empty={`No agent called “${typed[2]}” you can chat with.`}
          error="Couldn’t load the agents. What you typed is kept; try again in a moment."
          id="chat-mention-list"
          onEnd={loadMore}
          loadingMore={found.isFetchingNextPage}
        />
      )}
    {previewing && <AttachmentPreview fileId={previewing.fileId} name={previewing.name} open onOpenChange={(o) => !o && setPreviewing(null)} />}
    {canAttach && (
      <AddDocumentsDialog
        open={attaching}
        onOpenChange={setAttaching}
        onClosedFocus={focusText}
        title="Attach files"
        description="Upload new files, or pick ones already in Files. The agent reads them with this message."
        purpose="chat_attachment"
        noun="file"
        isPending={adding}
        onSubmit={attach}
      />
    )}
    <ChatPrompt
      compact={compact}
      header={
        (skill || files.length > 0) && (
          <>
            {skill && <SkillChip label={skill.label} onRemove={() => (focusText(), setSkill(null))} />}
            {files.map((f) => (
              <span key={f.fileId} className="inline-flex h-6 max-w-60 items-center gap-1 rounded-md border bg-muted/40 pr-1 pl-1.5 text-xs" data-testid="chat-attached-file">
                <Paperclip className="size-3 shrink-0 text-muted-foreground" />
                <button type="button" className="min-w-0 truncate rounded-sm hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" onClick={() => setPreviewing(f)} title={f.name} aria-label={`Open ${f.name}`} data-testid="chat-attached-file-open">
                  {f.name}
                </button>
                <Button type="button" variant="ghost" size="icon" className="size-4 rounded-full" onClick={() => (focusText(), setFiles(files.filter((x) => x.fileId !== f.fileId)))} aria-label={`Remove ${f.name}`}>
                  <X className="size-3" />
                </Button>
              </span>
            ))}
          </>
        )
      }
      value={text}
      onChange={setText}
      onSubmit={send}
      canSubmit={canSend}
      streaming={streaming}
      stopping={stopping}
      runningLine={runningLine}
      onStop={onStop}
      placeholder={placeholder}
      autoFocus={autoFocus}
      tools={
        <>
          {canAttach && skillsFor && (
            <DropdownMenu modal={false}>
              <DropdownMenuTrigger asChild>
                <ChatButton type="button" variant="ghost" className={cn('@lg:hidden', chatQuiet)} aria-label="Add files or a skill" data-testid="chat-more">
                  <Plus aria-hidden />
                </ChatButton>
              </DropdownMenuTrigger>
              {/* A click bubbles out of the portal to the box, which would focus its text (see connectors-picker.tsx). */}
              <DropdownMenuContent
                align="start"
                onClick={(e) => e.stopPropagation()}
                onCloseAutoFocus={(e) => {
                  if (!picked.current) return;
                  e.preventDefault();
                  focusText();
                  if (picked.current === 'files') setAttaching(true);
                  picked.current = null;
                }}
              >
                <DropdownMenuItem onSelect={() => (picked.current = 'files')} data-testid="chat-more-attach">
                  <Paperclip aria-hidden /> Attach files
                </DropdownMenuItem>
                <DropdownMenuItem onSelect={() => ((picked.current = 'skill'), startSkill())} data-testid="chat-more-skills">
                  <Slash aria-hidden /> Skills
                </DropdownMenuItem>
              </DropdownMenuContent>
            </DropdownMenu>
          )}
          {canAttach && (
            <ChatButton type="button" variant="ghost" className={cn(skillsFor && 'hidden @lg:inline-flex', chatQuiet)} onClick={() => setAttaching(true)} aria-label="Attach files" data-testid="chat-attach">
              <Paperclip aria-hidden /> Attach
            </ChatButton>
          )}
          {skillsFor && (
            <ChatButton type="button" variant="ghost" className={cn(canAttach && 'hidden @lg:inline-flex', chatQuiet)} onClick={startSkill} data-testid="chat-skills" aria-label="Pick a skill">
              <Slash aria-hidden /> Skills
            </ChatButton>
          )}
          {footer}
        </>
      }
      status={
        <>
          {tooLong && (
            <span className="text-xs tabular-nums text-destructive-text">
              {text.length.toLocaleString('en-CA')} / {MAX.toLocaleString('en-CA')}
            </span>
          )}
        </>
      }
    />
    </div>
  );
}
