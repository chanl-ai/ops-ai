import { Skeleton } from '@/components/ui/skeleton';
import { cn } from '@/lib/utils';

/** A conversation's history before its messages arrive: a person's message, two replies and another message. */
export function MessagesSkeleton() {
  return (
    <div className="mx-auto w-full max-w-3xl flex-1 space-y-4 p-4" data-testid="messages-skeleton">
      <Skeleton className="ml-auto h-10 w-2/3 max-w-md" />
      <Skeleton className="h-24 w-full" />
      <Skeleton className="h-40 w-full" />
      <Skeleton className="ml-auto h-10 w-1/2 max-w-sm" />
    </div>
  );
}

/**
 * What a chat page draws while the session and the team load: the chat's own frame (header, history, the box a
 * message is typed in) instead of the table-shaped page skeleton every other route gets. The height is the chat
 * workspace's, so nothing moves when the page takes its place. It is also drawn before the shell, where
 * --header-height is unset: `siteHeader` says whether the page to come sits under one, and `inShell` is false, so the
 * frame keeps the gap the shell leaves above its page.
 */
export function ChatLoading({ thread, siteHeader = false, inShell = false }: { thread: boolean; siteHeader?: boolean; inShell?: boolean }) {
  return (
    <div
      className={cn('flex min-h-[480px] flex-col overflow-hidden', !inShell && 'md:mt-2', siteHeader ? 'h-[calc(100svh-1rem-var(--header-height,3.5rem))]' : 'h-[calc(100svh-1rem-var(--header-height,0px))]')}
      data-testid="chat-loading"
    >
      <div className="flex h-12 shrink-0 items-center gap-2 border-b px-3">
        <Skeleton className="h-5 w-24" />
        <Skeleton className="ml-auto h-8 w-40" />
      </div>
      {/* A new chat has no history to wait for, and its box sits mid-page; only an open conversation has history above a box at the bottom. */}
      {thread && <MessagesSkeleton />}
      <div className={thread ? 'mx-auto w-full max-w-3xl p-4' : 'mx-auto flex w-full max-w-2xl flex-1 flex-col justify-center px-4'}>
        <Skeleton className="h-23 w-full rounded-xl" />
      </div>
    </div>
  );
}
