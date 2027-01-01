'use client';

import * as React from 'react';
import type { ToolUIPart } from 'ai';
import { Square } from 'lucide-react';
import { useStickToBottomContext } from 'use-stick-to-bottom';

import { Conversation, ConversationContent, ConversationScrollButton } from '@/components/ai-elements/conversation';
import { Message, MessageAction, MessageActions, MessageContent, MessageResponse } from '@/components/ai-elements/message';
import { PromptInput, PromptInputButton, PromptInputFooter, PromptInputHeader, PromptInputSubmit, PromptInputTextarea, PromptInputTools } from '@/components/ai-elements/prompt-input';
import { Shimmer } from '@/components/ai-elements/shimmer';
import { Tool, ToolContent, ToolHeader, ToolInput, ToolOutput } from '@/components/ai-elements/tool';
import { chatQuiet } from '@/components/shared/chat-button';
import { failedCallWords } from '@/lib/failure-words';
import { cn } from '@/lib/utils';

import { BlockedImage, DefaultLink, MARKDOWN_TEXT, SAFE_REHYPE as REHYPE } from './safe-markdown';

// The chat surface's AI Elements blocks, wrapped once so pages and chat components never import components/ai-elements
// directly (docs/console/standards.md: compose registry blocks behind components/shared).

/**
 * The block follows the newest line only while its content grows and the view is at the end. This adds the rest: the end
 * stays in view when the list itself changes size (a document opens beside it, the message box grows), and a sent
 * message or something new to answer is gone to from anywhere. A person who scrolled up to read is otherwise left there.
 */
function FollowNewest({ replying, waitingOn }: { replying?: boolean; waitingOn?: string }) {
  const { scrollRef, scrollToBottom, state } = useStickToBottomContext();
  React.useEffect(() => {
    const list = scrollRef.current;
    if (!list) return;
    // Set at once, through the block's own setter: the scroll this makes is then not taken for the person's.
    const watch = new ResizeObserver(() => {
      if (state.isAtBottom) state.scrollTop = state.calculatedTargetScrollTop;
    });
    watch.observe(list);
    return () => watch.disconnect();
  }, [scrollRef, state]);
  const last = React.useRef({ replying, waitingOn });
  React.useEffect(() => {
    const before = last.current;
    last.current = { replying, waitingOn };
    if ((replying && !before.replying) || (waitingOn && waitingOn !== before.waitingOn)) void scrollToBottom();
  }, [replying, waitingOn, scrollToBottom]);
  return null;
}

/** The scrolling message list: goes to its newest line and stays there while a reply is written, with a button back to it. */
export function ChatConversation({
  children,
  className,
  replying,
  waitingOn,
}: {
  children: React.ReactNode;
  className?: string;
  /** A reply is being written; its start is the person's send. */
  replying?: boolean;
  /** The id of what waits for the person's answer. */
  waitingOn?: string;
}) {
  return (
    // An answer grows several lines a draw, which a smooth scroll trails: the newest lines would stay below the fold.
    <Conversation className="flex min-h-0 flex-1 flex-col" resize="instant">
      <ConversationContent className={cn('mx-auto w-full max-w-3xl gap-4 px-4 py-4', className)}>{children}</ConversationContent>
      {/* In a row of its own under the list, so it covers no words. */}
      <ConversationScrollButton aria-label="Jump to the newest reply" className={cn('static mx-auto my-1 size-7 shrink-0 translate-x-0', chatQuiet)} />
      <FollowNewest replying={replying} waitingOn={waitingOn} />
    </Conversation>
  );
}

/** One message: open text for the agent with its actions underneath, a bubble for the person with its actions beside it. */
export function ChatBubble({ from, children, actions, className }: { from: 'user' | 'assistant'; children: React.ReactNode; actions?: React.ReactNode; className?: string }) {
  const row = actions && <MessageActions className="opacity-100 transition-opacity md:opacity-0 md:group-hover:opacity-100 md:focus-within:opacity-100">{actions}</MessageActions>;
  return (
    <Message from={from} className={cn(from === 'assistant' ? 'max-w-full' : 'flex-row items-center gap-1', className)}>
      {from === 'user' && row}
      <MessageContent className={cn(from === 'user' && 'whitespace-pre-wrap group-[.is-user]:ml-0 group-[.is-user]:px-3 group-[.is-user]:py-2', from === 'assistant' && 'w-full')}>{children}</MessageContent>
      {from === 'assistant' && row}
    </Message>
  );
}

/** An icon action under a message, with a tooltip naming it. */
export function ChatAction({ label, onClick, active, children }: { label: string; onClick: () => void; active?: boolean; children: React.ReactNode }) {
  return (
    <MessageAction tooltip={label} label={label} onClick={onClick} aria-pressed={active} className={cn('size-7', active ? 'bg-accent text-foreground' : chatQuiet)}>
      {children}
    </MessageAction>
  );
}

/** What the agent is doing before any text arrives, e.g. "Searching Card disputes". */
export function ChatThinking({ label }: { label: string }) {
  return (
    <div role="status" className="py-1 text-xs">
      <Shimmer as="span">{label}</Shimmer>
    </div>
  );
}

// Citation markers ([1] or [^1]) become links to #cite-n, which the link renderer swaps for the caller's citation.
const CITE = /\s?\[\^?(\d+)\]/g;
// The markdown renderer may prefix an in-page link with user-content-.
const CITE_HREF = /^#(?:user-content-)?cite-(\d+)$/;

// The link renderer reads the caller's citation renderer from here, so it stays one component for the life of the page:
// a new one at each draw would throw away and rebuild every link in the answer.
const Citation = React.createContext<(n: number) => React.ReactNode>(() => null);

function ReplyLink(props: React.ComponentProps<typeof DefaultLink>) {
  const renderCitation = React.useContext(Citation);
  const cite = props.href?.match(CITE_HREF);
  return cite ? <>{renderCitation(Number(cite[1]))}</> : <DefaultLink {...props} />;
}

const REPLY_COMPONENTS = { a: ReplyLink, img: BlockedImage };

/**
 * The agent's reply as markdown, streamed. `renderCitation` draws each [n] marker; a marker cut off mid-stream stays
 * hidden until it completes. MessageResponse re-renders only when its text changes, and citations arrive after the
 * text, so `citations` (their count) remounts it when they do.
 */
export function ChatResponse({ text, renderCitation, streaming, citations = 0 }: { text: string; renderCitation: (n: number) => React.ReactNode; streaming?: boolean; citations?: number }) {
  const src = (streaming ? text.replace(/\s*\[\^?\d*$/, '') : text).replace(CITE, (_, n: string) => ` [${n}](#cite-${n})`);
  return (
    <Citation.Provider value={renderCitation}>
      <MessageResponse key={citations} className={MARKDOWN_TEXT} components={REPLY_COMPONENTS} rehypePlugins={REHYPE} isAnimating={streaming}>
        {src}
      </MessageResponse>
    </Citation.Provider>
  );
}

export type ChatToolState = 'running' | 'success' | 'failed' | 'gated';

const TOOL_STATE: Record<ChatToolState, ToolUIPart['state']> = {
  running: 'input-available',
  success: 'output-available',
  failed: 'output-error',
  gated: 'approval-requested',
};

/** One tool call: its name and state on one line, open to show the input and the output. `summary` stays in view while
 * the card is closed, for a call whose work goes on after it returned. */
export function ChatToolCall({ name, state, input, output, error: said, detail, badge, summary }: { name: string; state: ChatToolState; input: unknown; output?: unknown; error?: string; detail?: React.ReactNode; badge?: React.ReactNode; summary?: React.ReactNode }) {
  // A failed call gives back the gateway's error, code and all: it is read as words and not shown as it is.
  const error = state === 'failed' ? (said ?? failedCallWords(output)) : said;
  // A finished call asks for nothing, so it is one small line, its state in words for a screen reader only.
  const quiet = state === 'success' && !badge && !summary;
  return (
    <Tool className={cn('mb-0', quiet ? 'rounded-none border-0' : 'bg-muted/30')} data-testid="chat-tool-call" data-state={state}>
      <ToolHeader
        title={name}
        type={`tool-${name}`}
        state={TOOL_STATE[state]}
        badge={quiet ? <span className="sr-only">Completed</span> : badge}
        className={quiet ? 'w-fit justify-start gap-1 rounded-sm p-0 text-left text-muted-foreground hover:text-foreground [&_span]:text-xs [&_span]:font-normal [&_svg]:size-3.5' : 'px-3 py-1.5'}
      />
      {summary && <div className="px-3 pb-2 text-xs text-muted-foreground">{summary}</div>}
      <ToolContent>
        {detail && <div className="px-3 pt-2 text-xs text-muted-foreground">{detail}</div>}
        <ToolInput input={input} className="px-3 py-2" />
        {state === 'running' && !summary ? <p className="px-3 pb-2 text-xs text-muted-foreground">Waiting for the tool to return…</p> : <ToolOutput output={(error ? undefined : output) as ToolUIPart['output']} errorText={error} className="px-3 py-2" />}
      </ToolContent>
    </Tool>
  );
}

/**
 * Stop goes when the reply ends, and the browser then drops the focus it had. This puts the focus in the message box, and
 * only when Stop was the last thing the person focused or pressed: whoever has moved on since, also to a field outside
 * the frame this page may live in, stays where they are. After a tap on Stop nothing moves: a phone would open its keyboard.
 */
function useFocusAfterStop(streaming: boolean) {
  const box = React.useRef<HTMLTextAreaElement>(null);
  const stop = React.useRef<HTMLButtonElement>(null);
  React.useEffect(() => {
    if (!streaming) return;
    let stopWasLast = false;
    let byTap = false;
    const events = ['pointerdown', 'keydown', 'focusin'];
    const note = (e: Event) => {
      // A tap, by finger or pen, gives Stop the focus too, so it counts until the next key or mouse press.
      if (e.type !== 'focusin') byTap = e instanceof PointerEvent && e.pointerType !== 'mouse';
      stopWasLast = !byTap && e.target instanceof Node && !!stop.current?.contains(e.target);
    };
    for (const name of events) document.addEventListener(name, note);
    return () => {
      for (const name of events) document.removeEventListener(name, note);
      if (stopWasLast && document.hasFocus() && document.activeElement === document.body) box.current?.focus({ preventScroll: true });
    };
  }, [streaming]);
  return { box, stop };
}

/**
 * The message box on AI Elements' PromptInput: Enter sends, Shift+Enter breaks a line. While a reply runs Enter does
 * nothing and only the Stop button stops it. Attachments go through the Files API in `tools`, never through the block's
 * own file handling.
 */
export function ChatPrompt({
  value,
  onChange,
  onSubmit,
  canSubmit,
  streaming,
  stopping,
  onStop,
  placeholder,
  autoFocus,
  tools,
  status,
  header,
  runningLine,
  compact,
}: {
  value: string;
  onChange: (text: string) => void;
  onSubmit: () => void;
  canSubmit: boolean;
  streaming: boolean;
  /** Stop was pressed and the stopped frame has not arrived: the button says so and takes no second press. */
  stopping?: boolean;
  onStop: () => void;
  placeholder: string;
  autoFocus?: boolean;
  /** Left of the send button: attach, knowledge and the like. */
  tools?: React.ReactNode;
  /** Right of the tools, e.g. a length warning. */
  status?: React.ReactNode;
  /** Inside the box above the text, e.g. the skill picked for this message. */
  header?: React.ReactNode;
  /** While a reply runs, what it is doing, beside the Stop button ("Replying · step 2 of 3"). */
  runningLine?: string;
  /** An empty box one line high, for a page where the conversation above it needs the height. It still grows. */
  compact?: boolean;
}) {
  const { box, stop } = useFocusAfterStop(streaming);
  return (
    <PromptInput
      onSubmit={() => {
        if (!streaming && canSubmit) onSubmit();
      }}
    >
      {header && <PromptInputHeader className="px-3 pt-3">{header}</PromptInputHeader>}
      <PromptInputTextarea ref={box} value={value} onChange={(e) => onChange(e.currentTarget.value)} placeholder={placeholder} autoFocus={autoFocus} aria-label="Message" className={cn('max-h-48', compact ? 'min-h-10 py-2.5' : 'min-h-14')} />
      {/* A container: a tool shows its words only where the box is wide enough to keep the row on one line. */}
      <PromptInputFooter className="@container">
        <PromptInputTools className="shrink-0">{tools}</PromptInputTools>
        <span className="ml-auto flex min-w-0 items-center gap-2">
          {streaming && runningLine && (
            <span className="min-w-0 truncate text-xs text-muted-foreground" role="status" title={runningLine} data-testid="running-line">
              {runningLine}
            </span>
          )}
          {status}
          {streaming ? (
            <PromptInputButton ref={stop} variant="default" size="sm" onClick={onStop} aria-label={stopping ? 'Stopping…' : 'Stop'} disabled={stopping} className="h-7 shrink-0 gap-1.5 px-2.5 text-xs">
              <Square className="size-3.5" aria-hidden /> {stopping ? 'Stopping…' : 'Stop'}
            </PromptInputButton>
          ) : (
            <PromptInputSubmit disabled={!canSubmit} aria-label="Send" className="size-7 shrink-0" />
          )}
        </span>
      </PromptInputFooter>
    </PromptInput>
  );
}
