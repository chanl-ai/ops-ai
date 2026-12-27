'use client';

import * as React from 'react';
import { usePathname, useRouter, useSearchParams } from 'next/navigation';
import { Clock, CloudOff, Loader2, Users } from 'lucide-react';
import { onlineManager, useQueryClient } from '@tanstack/react-query';

import { Alert, AlertDescription } from '@/components/ui/alert';

import { AppSidebar } from '@/components/app-sidebar';
import { ChatLoading } from '@/components/chat/chat-loading';
import { chatOwnsHeader, inChatWorkspace } from '@/app/chat/_parts/chat-list';
import { readSidebarOpen } from '@/components/shell/sidebar-open';
import { resetChosenSignOut, signOutWasChosen } from '@/components/shell/session-end';
import { SettingsSidebar } from '@/components/settings/settings-sidebar';
import { AuthFormWrapper, AuthHeading } from '@/components/auth/auth-form-wrapper';
import { ClientGate } from '@/components/client-gate';
import { LoadingButton } from '@/components/shared/loading-button';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { SiteHeader } from '@/components/site-header';
import { DialogShell } from '@/components/shared/dialog-shell';
import { useKeyboardScrollRegions } from '@/components/shared/edge-fade';
import { SidebarInset, SidebarProvider } from '@/components/ui/sidebar';
import { useSession, useSignInPolicy, useSignOut } from '@/hooks/auth-queries';
import { useTeam, useTeamReady } from '@/hooks/use-team';
import { setCurrentTeamId } from '@/lib/api';
import { isUnreachable } from '@/lib/api/unreachable';
import { useServicesDown } from '@/hooks/services-down';
import { useFlagState } from '@/hooks/flag-queries';
import { authProvider } from '@/lib/auth';
import { isAuthPath } from '@/lib/auth/next-path';
import { inSettings, LIVE_TREE } from '@/lib/settings-tree';

import { HeaderActions } from './header-actions';

/** The sign-in window's pages open in a small window of their own: while the session loads they show a spinner. */
const inSignInWindow = (pathname: string) => pathname.startsWith('/connections/');
const WindowLoading = () => (
  <div className="flex min-h-svh items-center justify-center bg-background" data-testid="sign-in-window-loading">
    <Loader2 className="size-6 animate-spin text-muted-foreground" aria-label="Loading" />
  </div>
);

const PageLoading = () => (
  <div className="px-6 py-6 lg:px-8">
    <PageSkeleton statCards={4} tableRows={6} />
  </div>
);

/**
 * Sign-in screens render bare; every other route needs a session. Signed out goes to /login with `next`, an expired
 * session gets a sign-in-again screen, and a workspace that requires two-step verification sends an unenrolled
 * session to /mfa/setup before any page loads.
 */
function Loading({ inShell = false }: { inShell?: boolean }) {
  const pathname = usePathname();
  const areaTabs = useFlagState('area_tabs');
  if (inSignInWindow(pathname)) return <WindowLoading />;
  return inChatWorkspace(pathname) ? <ChatLoading thread={pathname !== '/chat'} siteHeader={!chatOwnsHeader(areaTabs, pathname)} inShell={inShell} /> : <PageLoading />;
}

export function AppShell({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  // The embed mock draws a bank intranet page and the iframe chat bare, as the embed app will; only on a
  // development server (src/proxy.ts answers 404 for /dev otherwise), and dropped with the mock.
  if (isAuthPath(pathname)) return <React.Suspense>{children}</React.Suspense>;
  return (
    <React.Suspense fallback={<Loading />}>
      <Guarded>{children}</Guarded>
    </React.Suspense>
  );
}

function Guarded({ children }: { children: React.ReactNode }) {
  const pathname = usePathname();
  const params = useSearchParams();
  const router = useRouter();
  const chatBar = chatOwnsHeader(useFlagState('area_tabs'), pathname);
  const { session, status } = useSession();
  const policy = useSignInPolicy();
  // `mock` selects a designed state for one load; carried into `next` it would sign the person out again on return.
  const kept = new URLSearchParams(params.toString());
  kept.delete('mock');
  const here = `${pathname}${kept.toString() ? `?${kept.toString()}` : ''}`;
  // Only password sessions enrol here, and only through an adapter that can enrol; SSO and Google people get MFA from their IdP.
  const needsMfa = authProvider.enrolsMfa && status === 'signed_in' && session?.authMethod === 'password' && !!policy.data?.mfaRequired && !session.mfaEnrolled;
  // The person's teams are the first thing every page needs. A 401 there, after the token was renewed once, means the
  // session is over; a 5xx or no answer at all means the services are down, which one shell state says for every page.
  const { error: teamsError, pick, noTeams, isPending: teamsPending } = useTeam();
  const teamsStatus = (teamsError as { status?: number } | null)?.status;
  const unreachable = isUnreachable(teamsError);
  // Pages render, and team queries run (hooks/team-query.ts), only once the current team is one the person holds. A team
  // remembered in this tab from an earlier sign-in, or the console default, gives way to their own team or their first.
  const teamReady = useTeamReady();
  // A sidebar the person folded stays folded on the next load. Only their own toggles are kept (app-sidebar.tsx), not a
  // page's temporary fold, which also writes the sidebar's cookie.
  const [sidebarWasOpen] = React.useState(() => readSidebarOpen());
  // The session ended while the person was in: its lifetime passed (`expired`), or a refresh was refused and no one chose
  // Sign out. The page stays, under a sign-in dialog that keeps what they were typing.
  const wasIn = React.useRef<{ name?: string } | null>(null);
  const [scroller, setScroller] = React.useState<HTMLDivElement | null>(null);
  useKeyboardScrollRegions(scroller);
  if (status === 'signed_in' && teamReady) wasIn.current = { name: session?.user.name };
  React.useEffect(() => {
    if (status === 'signed_in') resetChosenSignOut();
  }, [status]);
  const ended = status === 'expired' || (status === 'signed_out' && !!wasIn.current && !signOutWasChosen());
  const expired = ended;
  React.useEffect(() => {
    if (status !== 'signed_in' || teamReady || !pick) return;
    setCurrentTeamId(pick);
  }, [status, teamReady, pick]);
  React.useEffect(() => {
    // An ended session keeps the page under its sign-in dialog, so its sign-out and 401s do not send the person away.
    if (!ended && (status === 'signed_out' || teamsStatus === 401)) router.replace(`/login?next=${encodeURIComponent(here)}`);
    if (needsMfa) router.replace(`/mfa/setup?next=${encodeURIComponent(here)}`);
  }, [status, needsMfa, teamsStatus, ended]); // eslint-disable-line react-hooks/exhaustive-deps

  // Before the person was ever in (no teams read yet) there is no page to keep: the full-page card says the session ended.
  if (expired && !wasIn.current) return <SessionExpired name={session?.user.name} next={here} />;
  if (status === 'signed_in' && unreachable) return <ServicesUnavailable />;
  if ((status !== 'signed_in' && !expired) || needsMfa) return <Loading />;
  // An ended session reads no teams; the page it had stays mounted under the dialog.
  if (!expired && !teamsPending && !teamsError && noTeams) return <NoTeam />;
  if (!expired && !teamReady) return <Loading />;
  // The sign-in window's pages draw only their card: they open in a small window of their own, or a phone's tab.
  if (inSignInWindow(pathname))
    return (
      <main className="min-h-svh bg-background">
        <ClientGate fallback={<Loading />}>{children}</ClientGate>
      </main>
    );
  return (
    <SidebarProvider defaultOpen={sidebarWasOpen} style={{ '--header-height': chatBar ? '0px' : 'calc(var(--spacing) * 14)', '--sidebar-width': '14rem' } as React.CSSProperties}>
      {/* The first Tab stop: it skips the sidebar's links to the page itself. */}
      <a
        href="#main-content"
        data-testid="skip-link"
        className="sr-only focus:not-sr-only focus:fixed focus:top-2 focus:left-2 focus:z-50 focus:rounded-md focus:bg-background focus:px-3 focus:py-2 focus:text-sm focus:shadow-md focus:ring-2 focus:ring-ring"
        onClick={(e) => {
          e.preventDefault();
          const main = document.getElementById('main-content');
          main?.focus();
          main?.scrollIntoView();
        }}
      >
        Skip to the page
      </a>
      {/* Inside settings the app sidebar is replaced by the settings sidebar. */}
      {inSettings(pathname) ? <SettingsSidebar variant="inset" tree={LIVE_TREE} /> : <AppSidebar variant="inset" />}
      <SidebarInset id="main-content" tabIndex={-1} className="h-[calc(100svh-1rem)] min-w-0 overflow-hidden outline-none">
        {!chatBar && <SiteHeader actions={<HeaderActions />} />}
        {/* The page scrolls here; it and every box inside that scrolls take a keyboard stop when nothing in them can. */}
        <div ref={setScroller} className="@container/main flex min-h-0 flex-1 flex-col overflow-x-hidden overflow-y-auto">
          <ServicesDownBanner />
          <ClientGate fallback={<Loading inShell />}>{children}</ClientGate>
        </div>
      </SidebarInset>
      {expired && <SessionEndedDialog name={session?.user.name ?? wasIn.current?.name} next={here} />}
    </SidebarProvider>
  );
}

/** Shown in place of the console when the session lifetime has passed; nothing behind it renders. */
/** Above any page whose reads the services are not answering: the page keeps what it has and asks again by itself. */
function ServicesDownBanner() {
  if (!useServicesDown()) return null;
  return (
    <Alert className="mx-6 mt-4 w-auto lg:mx-8" data-testid="services-down">
      <CloudOff />
      <AlertDescription>Ops AI can’t reach its services right now. Your work is safe, and this page asks again by itself.</AlertDescription>
    </Alert>
  );
}

/** Every page's data is out of reach: said once, with a retry that asks again for everything on screen. */
export function ServicesUnavailable() {
  const qc = useQueryClient();
  const [retrying, setRetrying] = React.useState(false);
  return (
    <div className="flex min-h-svh flex-col items-center justify-center bg-muted p-6 md:p-10">
      <div className="w-full max-w-sm">
        <AuthFormWrapper showPanel={false}>
          <div className="flex flex-col gap-6" data-testid="services-unavailable">
            <AuthHeading icon={<CloudOff className="size-6" />} title="Ops AI can’t reach its services right now" description="Your work is safe. This page asks again by itself every few seconds; if it keeps happening, tell your administrator." />
            <LoadingButton
              className="w-full"
              isLoading={retrying}
              onClick={async () => {
                setRetrying(true);
                await qc.refetchQueries({ type: 'active' }).finally(() => setRetrying(false));
              }}
              data-testid="services-retry"
            >
              Try again
            </LoadingButton>
          </div>
        </AuthFormWrapper>
      </div>
    </div>
  );
}

/** Signed in, but in no team yet: every page's data belongs to a team, so nothing behind this can load. */
function NoTeam() {
  return (
    <div className="flex min-h-svh flex-col items-center justify-center bg-muted p-6 md:p-10">
      <div className="w-full max-w-sm">
        <AuthFormWrapper showPanel={false}>
          <div className="flex flex-col gap-6" data-testid="no-team">
            <AuthHeading icon={<Users className="size-6" />} title="You aren’t in a team yet" description="Everything in Ops AI belongs to a team. Ask a workspace admin to add you to one, then sign in again." />
          </div>
        </AuthFormWrapper>
      </div>
    </div>
  );
}

/**
 * Over the page when the session lifetime passes: the page stays behind it, dimmed, and nothing new loads (queries
 * pause) until the person signs in again. Sign in again keeps the session's storage, so the chat's unsent draft comes
 * back on the same page; only Sign out in the person menu forgets it.
 */
function SessionEndedDialog({ name, next }: { name?: string; next: string }) {
  const router = useRouter();
  React.useEffect(() => {
    onlineManager.setOnline(false);
    return () => onlineManager.setOnline(true);
  }, []);
  return (
    <DialogShell
      open
      onOpenChange={() => undefined}
      size="sm"
      showCloseButton={false}
      onEscapeKeyDown={(e) => e.preventDefault()}
      onInteractOutside={(e) => e.preventDefault()}
      data-testid="session-ended-dialog"
      title={
        <span className="flex items-center gap-2">
          <Clock className="size-5 text-muted-foreground" /> Your session has ended
        </span>
      }
      footer={
        <LoadingButton isLoading={false} onClick={() => router.replace(`/login?next=${encodeURIComponent(next)}`)} data-testid="session-sign-in-again">
          Sign in again
        </LoadingButton>
      }
    >
      <p className="text-sm text-muted-foreground">{`${name ? `${name}, you` : 'You'} were signed out after the workspace’s session limit. Sign in again to pick up where you left off; anything you were typing is kept.`}</p>
    </DialogShell>
  );
}

function SessionExpired({ name, next }: { name?: string; next: string }) {
  const router = useRouter();
  const signOut = useSignOut();
  return (
    <div className="flex min-h-svh flex-col items-center justify-center bg-muted p-6 md:p-10">
      <div className="w-full max-w-sm">
        <AuthFormWrapper showPanel={false}>
          <div className="flex flex-col gap-6" data-testid="session-expired">
            <AuthHeading icon={<Clock className="size-6" />} title="Your session has ended" description={`${name ? `${name}, you` : 'You'} were signed out after the workspace’s session limit. Sign in again to pick up where you left off.`} />
            <LoadingButton
              className="w-full"
              isLoading={signOut.isPending}
              onClick={async () => {
                await signOut.mutateAsync();
                router.replace(`/login?next=${encodeURIComponent(next)}`);
              }}
            >
              Sign in again
            </LoadingButton>
          </div>
        </AuthFormWrapper>
      </div>
    </div>
  );
}
