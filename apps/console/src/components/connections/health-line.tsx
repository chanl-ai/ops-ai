import { CircleCheck, CircleX } from 'lucide-react';

import { Badge } from '@/components/ui/badge';
import { relativeTime } from '@/lib/format';
import { cn } from '@/lib/utils';

export interface HealthView {
  status: string;
  httpStatus?: number | null;
  code?: string | null;
  message?: string | null;
  latencyMs?: number | null;
  at: string;
  account?: string;
}

/** What a failed test's code means, in the words a person reads; a code not listed says only that the test failed. */
const CODE_WORDS: Record<string, string> = {
  AUTH_FAILED: 'Sign-in refused',
  AUTH_EXPIRED: 'Sign-in expired',
  NOT_SIGNED_IN: 'Needs sign-in',
  CONNECTION_REVOKED: 'Sign-in ended',
  SECRET_MISSING: 'A key is missing',
  SECRET_UNAVAILABLE: 'A key could not be read',
  EGRESS_DENIED: 'Address not allowed',
  CONNECTION_HOST_MISMATCH: 'Address not allowed',
  TLS_FAILED: 'Certificate refused',
  CONNECT_FAILED: 'Could not reach it',
  CONNECT_TIMEOUT: 'Could not reach it in time',
  POOL_TIMEOUT: 'Too busy to try',
  UPSTREAM_TIMEOUT: 'No answer in time',
  UPSTREAM_ERROR: 'The answer broke off',
  ANSWER_UNREADABLE: 'The answer did not read',
  RATE_LIMITED: 'Too many calls',
  CONNECTION_NOT_SET: 'No account set up',
  CONNECTION_MISSING: 'Account no longer exists',
  CONNECTION_OUT_OF_SCOPE: 'Another team’s account',
  CONNECTION_NOT_LINKED: 'Not connected yet',
  SIGN_IN_NOT_FOUND: 'Needs sign-in',
};

export const codeWords = (code: string): string => CODE_WORDS[code] ?? 'The test failed';

/**
 * One test's result as the connection page and the connect dialog both show it: Working or Failed, the system's status
 * or why there was no answer, how long it took, and when.
 */
export function HealthLine({ health, testId = 'health', who = true }: { health: HealthView; testId?: string; who?: boolean }) {
  const ok = health.status === 'ok';
  return (
    <div className="flex min-w-0 flex-col gap-1" data-testid={testId} data-status={health.status}>
      <div className="flex flex-wrap items-center gap-2">
        <Badge
          variant="outline"
          className={cn(ok ? 'border-success/40 bg-success/10 text-success-text' : 'border-destructive/40 bg-destructive/10 text-destructive-text')}
        >
          {ok ? <CircleCheck /> : <CircleX />}
          {ok ? 'Working' : 'Failed'}
        </Badge>
        <span className="text-sm">
          {health.httpStatus ? `${health.httpStatus}` : health.code ? codeWords(health.code) : 'No answer'}
          {health.latencyMs != null && ` in ${health.latencyMs} ms`}
        </span>
      </div>
      {health.message && <p className="text-sm break-words text-muted-foreground">{health.message}</p>}
      <p className="text-xs text-muted-foreground">
        {relativeTime(health.at)}
        {who && health.account && `, ${health.account === 'team' ? 'with the team login' : 'with your own login'}`}
      </p>
    </div>
  );
}
