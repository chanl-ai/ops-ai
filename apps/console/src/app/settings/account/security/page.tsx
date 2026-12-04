'use client';

import { FlagGate } from '@/components/shared/flag-gate';
import { SAMPLE_SETTINGS } from '@/lib/settings-tree';
import * as React from 'react';
import { Copy, LogOut, ShieldCheck } from 'lucide-react';
import { toast } from 'sonner';

import { SsoLinksSection } from '@/components/account/sso-links-section';
import { ConnectedAssistantsTable, MfaDevicesTable, SessionsTable } from '@/components/account/account-tables';
import { PageLayout } from '@/components/page-layout';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { DialogShell } from '@/components/shared/dialog-shell';
import { FormField } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { QueryError } from '@/components/shared/query-states';
import { SampleData } from '@/components/shared/sample-data';
import { SettingsSection } from '@/components/shared/settings-section';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Skeleton } from '@/components/ui/skeleton';
import { useAccountProfile, useAccountSessions, useChangePassword, useMfaDevices, useRegenerateRecoveryCodes, useRemoveMfaDevice, useRevokeOtherSessions, useRevokeSession } from '@/hooks/account-queries';
import { StepUpCancelled, useStepUpGate } from '@/components/auth/reauth-dialog';
import { useReauthenticate, useSession, useSsoLinks, useStartSsoLink, useUnlinkSso } from '@/hooks/auth-queries';
import { useConnectedAssistants, useDisconnectAssistant } from '@/hooks/oauth-queries';
import type { SsoLink } from '@/lib/auth';
import type { AccountSession, MfaDevice } from '@/lib/types/account';
import type { ConnectedAssistant } from '@/lib/types/oauth';

const MIN = 12;
const ALL = { page: 1, pageSize: 50 };

/** Account → Security: password (password accounts only), two-step methods and recovery codes, and where you are signed in. */
function AccountSecurityPage() {
  const profile = useAccountProfile();
  const devices = useMfaDevices();
  const sessions = useAccountSessions(ALL);
  const reauth = useReauthenticate();
  const changePassword = useChangePassword();
  const regenerate = useRegenerateRecoveryCodes();
  const removeDevice = useRemoveMfaDevice();
  const revoke = useRevokeSession();
  const revokeOthers = useRevokeOtherSessions();
  const assistants = useConnectedAssistants();
  const disconnect = useDisconnectAssistant();
  const ssoLinks = useSsoLinks();
  const startLink = useStartSsoLink();
  const unlink = useUnlinkSso();
  const stepUp = useStepUpGate();
  const [unlinking, setUnlinking] = React.useState<SsoLink | null>(null);
  const [linkingId, setLinkingId] = React.useState<string | null>(null);
  const [linkError, setLinkError] = React.useState<string>();
  const [assistantBusy, setAssistantBusy] = React.useState<string | null>(null);
  const { session } = useSession();
  // Enrolled password accounts confirm the change with their authenticator code too, as at sign-in.
  const needsCode = session?.authMethod === 'password' && !!session.mfaEnrolled;
  const [pw, setPw] = React.useState({ current: '', code: '', next: '', confirm: '' });
  const [pwError, setPwError] = React.useState<string>();
  const [codes, setCodes] = React.useState<string[] | null>(null);
  const [confirmAll, setConfirmAll] = React.useState(false);
  const [busyId, setBusyId] = React.useState<string | null>(null);
  const p = profile.data;
  const others = (sessions.data?.data ?? []).filter((s) => !s.current).length;

  const submitPassword = async () => {
    setPwError(undefined);
    if (pw.next.length < MIN) return setPwError(`Use at least ${MIN} characters.`);
    if (pw.next !== pw.confirm) return setPwError('The new passwords do not match.');
    if (needsCode && !/^\d{6}$/.test(pw.code.trim())) return setPwError('Enter the 6-digit code from your authenticator app.');
    try {
      await reauth.mutateAsync({ method: 'password', password: pw.current, code: needsCode ? pw.code.trim() : undefined });
      await changePassword.mutateAsync(pw.next);
      setPw({ current: '', code: '', next: '', confirm: '' });
      toast.success('Password changed', { description: 'Use it next time you sign in. Other sessions stay signed in; sign them out below if you need to.' });
    } catch (e) {
      setPwError((e as Error).message);
    }
  };
  const onLink = (l: SsoLink) => {
    setLinkError(undefined);
    setLinkingId(l.providerId);
    // The provider asks for credentials again and must answer with this person's own email; it sends the browser back
    // to /sso/callback?link=1, which finishes the link and returns here.
    stepUp
      .withStepUp('Linking your company sign-in', (token) => startLink.mutateAsync({ returnTo: '/settings/account/security', stepUp: token ?? '' }), { upfront: true, reason: `Linking ${l.label} adds a way to sign in to your account.` })
      .then((r) => window.location.assign(r.redirectUrl))
      .catch((e: Error) => {
        setLinkingId(null);
        if (!(e instanceof StepUpCancelled)) setLinkError(e.message);
      });
  };
  const onRevoke = (s: AccountSession) => {
    setBusyId(s.id);
    revoke.mutate(s.id, { onSuccess: () => toast.success(`Signed out ${s.device}`), onError: (e) => toast.error('Couldn’t sign it out', { description: e.message }), onSettled: () => setBusyId(null) });
  };
  const onDisconnect = (a: ConnectedAssistant) => {
    setAssistantBusy(a.id);
    disconnect.mutate(a.id, { onSuccess: () => toast.success(`Disconnected ${a.clientName}`), onError: (e) => toast.error('Couldn’t disconnect it', { description: e.message }), onSettled: () => setAssistantBusy(null) });
  };
  const onRemove = (d: MfaDevice) => removeDevice.mutate(d.id, { onSuccess: () => toast.success(`Removed ${d.label}`), onError: (e) => toast.error('Couldn’t remove it', { description: e.message }) });

  const loading = profile.isPending || devices.isPending || sessions.isPending;
  const failed = (profile.isError && !p) || (devices.isError && !devices.data) || (sessions.isError && !sessions.data);

  return (
    <PageLayout icon={ShieldCheck} title="My security" description="How you sign in, two-step verification and where you are signed in">
      {loading ? (
        <div className="flex flex-col gap-4" aria-busy="true">
          <Skeleton className="h-48 w-full" />
          <Skeleton className="h-40 w-full" />
          <Skeleton className="h-56 w-full" />
        </div>
      ) : failed ? (
        <QueryError what="your security settings" onRetry={() => (profile.refetch(), devices.refetch(), sessions.refetch())} error={profile.error ?? devices.error ?? sessions.error} retrying={profile.isFetching || devices.isFetching || sessions.isFetching} />
      ) : (
        <div className="flex flex-col gap-4" data-testid="account-security">
          <SampleData>
          {p?.authMethod === 'password' ? (
            <SettingsSection title="Password" description="You confirm your current password (and authenticator code) first. The new one works from your next sign-in.">
              <div className="flex max-w-sm flex-col gap-3" data-testid="change-password">
                {pwError && <p className="rounded-md border border-destructive/30 bg-destructive/5 px-3 py-2 text-sm text-destructive-text">{pwError}</p>}
                <FormField id="pw-current" label="Current password">
                  <Input id="pw-current" type="password" autoComplete="current-password" value={pw.current} onChange={(e) => setPw({ ...pw, current: e.target.value })} className="bg-background" />
                </FormField>
                {needsCode && (
                  <FormField id="pw-code" label="Authenticator code">
                    <Input id="pw-code" inputMode="numeric" autoComplete="one-time-code" maxLength={6} value={pw.code} onChange={(e) => setPw({ ...pw, code: e.target.value })} className="bg-background" placeholder="e.g. 123456" />
                  </FormField>
                )}
                <FormField id="pw-next" label="New password" hint={`At least ${MIN} characters.`}>
                  <Input id="pw-next" type="password" autoComplete="new-password" value={pw.next} onChange={(e) => setPw({ ...pw, next: e.target.value })} className="bg-background" />
                </FormField>
                <FormField id="pw-confirm" label="Confirm new password">
                  <Input id="pw-confirm" type="password" autoComplete="new-password" value={pw.confirm} onChange={(e) => setPw({ ...pw, confirm: e.target.value })} className="bg-background" />
                </FormField>
                <LoadingButton size="sm" className="self-start" isLoading={reauth.isPending || changePassword.isPending} disabled={!pw.current || !pw.next} onClick={submitPassword} data-testid="save-password">
                  Change password
                </LoadingButton>
              </div>
            </SettingsSection>
          ) : (
            <SettingsSection title="Password" description={`You sign in with ${p?.ssoProvider ?? 'single sign-on'}; your password is managed there.`}>
              <span />
            </SettingsSection>
          )}
          <SettingsSection title="Two-step verification" description="An authenticator app code at sign-in, and recovery codes for when the phone is lost.">
            <MfaDevicesTable
              devices={devices.data ?? []}
              busy={regenerate.isPending || removeDevice.isPending}
              onRemove={onRemove}
              onRegenerate={() => regenerate.mutate(undefined, { onSuccess: (r) => setCodes(r.codes), onError: (e) => toast.error('Couldn’t regenerate the codes', { description: e.message }) })}
            />
          </SettingsSection>
          <SettingsSection title="Where you are signed in" description="Sign out a device you do not recognise, or every device except this one.">
            <div className="flex flex-col gap-3">
              <SessionsTable sessions={sessions.data?.data ?? []} onRevoke={onRevoke} busyId={busyId} />
              <Button variant="outline" size="sm" className="self-start" disabled={!others} onClick={() => setConfirmAll(true)} data-testid="sign-out-everywhere">
                <LogOut className="size-4" /> Sign out everywhere else
              </Button>
            </div>
          </SettingsSection>
          </SampleData>
          <SsoLinksSection links={ssoLinks.data} loading={ssoLinks.isPending} error={ssoLinks.error} retrying={ssoLinks.isFetching} onRetry={() => ssoLinks.refetch()} onLink={onLink} onUnlink={setUnlinking} linkingId={linkingId} linkError={linkError} />
          <SettingsSection title="Connected assistants" description="Claude, Cursor, VS Code or ChatGPT, signed in as you at a team’s MCP address. Disconnect one and it stops working.">
            {/* A first answer that failed shows the error with Retry at once, not a skeleton while the retries run. */}
            {!assistants.data && (assistants.isError || assistants.failureCount > 0) ? (
              <QueryError what="your connected assistants" onRetry={() => assistants.refetch()} error={assistants.error ?? assistants.failureReason} retrying={assistants.isFetching} />
            ) : assistants.isPending ? (
              <Skeleton className="h-32 w-full" />
            ) : (
              <ConnectedAssistantsTable assistants={assistants.data ?? []} onDisconnect={onDisconnect} busyId={assistantBusy} />
            )}
          </SettingsSection>
        </div>
      )}

      {stepUp.dialog}
      <DeleteDialog
        open={!!unlinking}
        onOpenChange={(o) => !o && setUnlinking(null)}
        entityType="company sign-in"
        verb="Unlink"
        entityName={unlinking?.label}
        description={`You can no longer sign in with ${unlinking?.label ?? 'it'} until you link it again. Any session it opened ends now, which may be this one.`}
        confirmText="Unlink"
        isLoading={unlink.isPending}
        onConfirm={async () => {
          try {
            await unlink.mutateAsync(unlinking!.providerId);
            toast.success(`Unlinked ${unlinking!.label}`);
            setUnlinking(null);
          } catch (e) {
            toast.error('Couldn’t unlink it', { description: (e as Error).message });
          }
        }}
      />
      <DialogShell
        open={!!codes}
        onOpenChange={(o) => !o && setCodes(null)}
        size="md"
        title="New recovery codes"
        description="Each works once. Keep them somewhere safe; they are not shown again. The old codes no longer work."
        footer={
          <div className="flex w-full justify-end gap-2">
            <Button variant="outline" onClick={() => codes && navigator.clipboard?.writeText(codes.join('\n')).then(() => toast.success('Copied the codes'))}>
              <Copy className="size-4" /> Copy
            </Button>
            <Button onClick={() => setCodes(null)}>Done</Button>
          </div>
        }
      >
        <ul className="grid grid-cols-1 gap-2 font-mono text-sm sm:grid-cols-2" data-testid="recovery-codes">
          {(codes ?? []).map((c) => (
            <li key={c} className="rounded-md border bg-muted/40 px-3 py-1.5 text-center">
              {c}
            </li>
          ))}
        </ul>
      </DialogShell>
      <DialogShell
        open={confirmAll}
        onOpenChange={setConfirmAll}
        size="sm"
        title="Sign out everywhere else?"
        description={`${others} other ${others === 1 ? 'session' : 'sessions'} end now. This device stays signed in.`}
        footer={
          <div className="flex w-full justify-end gap-2">
            <Button variant="outline" onClick={() => setConfirmAll(false)}>
              Cancel
            </Button>
            <LoadingButton
              variant="destructive"
              isLoading={revokeOthers.isPending}
              onClick={() => revokeOthers.mutate(undefined, { onSuccess: (r) => (toast.success(`Signed out ${r.revoked} sessions`), setConfirmAll(false)), onError: (e) => toast.error('Couldn’t sign them out', { description: e.message }) })}
              data-testid="confirm-sign-out-everywhere"
            >
              Sign out {others}
            </LoadingButton>
          </div>
        }
      >
        <span />
      </DialogShell>
    </PageLayout>
  );
}

// Still drawn from sample data, so offered only while the install turns the sample_settings flag on.
export default function AccountSecurityPageRoute() {
  return (
    <FlagGate flag={SAMPLE_SETTINGS}>
      <AccountSecurityPage />
    </FlagGate>
  );
}
