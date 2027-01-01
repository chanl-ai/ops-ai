import type { AuditEntry, AuditFilters, AuditTargetType, AuditView, AuditViewCounts } from '@/lib/types/governance';
import type { InvitePreview } from '@/lib/types/invites';
import type { ListParams, ListResult } from '@/lib/types/query';
import type { SignInOptions } from '@/lib/types/sign-in';

import { ApiError, type OpsApi } from './contract';
import { createTransport } from './http';
import { fetchWithIdentity } from './request-identity';
import { optionsQs } from './options';
import { addSort } from './sort-query';

/** One audit row as platform-service returns it (GET /v1/audit): names, summary and action word joined by the service. */
interface PlatformAuditRow {
  id: string;
  at: string;
  teamId: string | null;
  team: string | null;
  actor: string;
  actorName: string | null;
  actorEmail: string | null;
  kind: AuditEntry['action'];
  summary: string;
  reason: string | null;
  targetKind: string;
  targetId: string;
  targetName: string | null;
  requestId: string;
}

type PlatformInvite = Omit<InvitePreview, 'invitedBy' | 'sso' | 'mfaRequired' | 'passwordless'> & { invitedBy: string | null };

// People read reviewer for the stored approver (roles-and-permissions, open question 1). `chat_user` is the membership a
// first SSO sign-in gives a person new to the workspace.
const ROLE_LABEL: Record<string, string> = { admin: 'Admin', builder: 'Builder', approver: 'Reviewer', viewer: 'Viewer', chat_user: 'Chat user' };
const TARGETS = new Set<string>(['member', 'api_key', 'session', 'team', 'role', 'agent', 'workflow', 'tool', 'file', 'knowledge_base', 'source', 'skill', 'guardrail', 'widget', 'case_type', 'task_type', 'deployment', 'tool_module', 'tool_access', 'egress_host']);
// The service's word for a target where the page's differs.
const SERVICE_TARGET: Record<string, string> = { source: 'knowledge_source' };
const pageTarget = (kind: string) => Object.keys(SERVICE_TARGET).find((k) => SERVICE_TARGET[k] === kind) ?? kind;

/** The page's Action and Target filters, as the service's `kind` and `targetKind`; the list and the export share them. */
function withFilters(q: URLSearchParams, p: ListParams<AuditFilters>) {
  const kind = p.filters?.action?.[0];
  const target = p.filters?.targetType?.[0];
  if (kind) q.set('kind', kind);
  if (target) q.set('targetKind', SERVICE_TARGET[target] ?? target);
}

const entry = (r: PlatformAuditRow): AuditEntry => ({
  id: r.id,
  at: r.at,
  actor: { kind: 'person', name: r.actorName ?? r.actor, detail: r.actorEmail ?? '' },
  action: r.kind,
  target: { type: (TARGETS.has(pageTarget(r.targetKind)) ? pageTarget(r.targetKind) : 'member') as AuditTargetType, name: r.targetName ?? r.targetId },
  teamId: r.teamId ?? '',
  team: r.team ?? '',
  summary: r.summary,
  reason: r.reason ?? undefined,
  diff: [],
  requestId: r.requestId,
});

/**
 * Members, invitations and the audit log on platform-service, for a console signed in through it. Shapes are the
 * service's; this only renames fields. Accepting an invitation goes through the sign-in adapter, which keeps the
 * session platform-service answers it with.
 */
export function createPlatformAccessHttp(
  baseUrl: string,
  acceptInvite: (token: string, name: string, password?: string) => Promise<{ user: { email: string; name: string } }>,
  signInOptions: (email: string) => Promise<SignInOptions>,
): { members: OpsApi['settings']['members']; invites: OpsApi['invites']; audit: OpsApi['governance']['audit'] } {
  const { get, send, qs } = createTransport(`${baseUrl}/v1`);
  return {
    members: {
      list: (p) => get(`/settings/members?${qs(p)}`),
      invite: (i) => send('POST', '/settings/members/invite', { emails: i.emails, role: i.role, renew: i.renew }),
      setRole: (ids, role) => send('POST', '/settings/members/role', { ids, role }),
      remove: (ids) => send('POST', '/settings/members/delete', { ids }),
      reinvite: (ids) => send('POST', '/settings/members/reinvite', ids ? { ids } : {}),
      unlink: (ids) => send('POST', '/settings/members/unlink', { ids }),
      options: (p) => get(`/settings/members/options?${optionsQs(p)}`),
    },
    invites: {
      get: async (token) => {
        const i = await get<PlatformInvite>(`/invites/${encodeURIComponent(token)}`);
        // The invitee sets a password only where their workspace signs in by password; an SSO workspace signs them in
        // through its provider afterwards, and the link alone signs them in now.
        const options = await signInOptions(i.email).catch(() => ({ password: true, sso: null }));
        const sso = !options.password && !!options.sso;
        return { ...i, role: ROLE_LABEL[i.role] ?? i.role, invitedBy: i.invitedBy ?? 'an admin', sso, ssoProviderLabel: options.sso?.label, mfaRequired: false, passwordless: sso };
      },
      accept: async (token, input) => {
        const session = await acceptInvite(token, input.name, input.password);
        const invite = await get<PlatformInvite>(`/invites/${encodeURIComponent(token)}`);
        return { email: session.user.email, name: session.user.name, team: invite.team, authMethod: 'session', next: '/' };
      },
    },
    audit: {
      list: async (p: ListParams<AuditFilters> & { view: AuditView }) => {
        const q = addSort(new URLSearchParams({ page: String(p.page), pageSize: String(p.pageSize), view: p.view }), p);
        withFilters(q, p);
        const page = await get<ListResult<PlatformAuditRow> & { viewCounts: AuditViewCounts }>(`/audit?${q}`);
        return { ...page, data: page.data.map(entry) };
      },
      // The route needs the person's token, which a plain link cannot carry, so the bytes are fetched with it and
      // handed to the page as a blob link.
      exportCsv: async (p) => {
        const q = new URLSearchParams({ format: 'csv', view: p.view });
        withFilters(q, p);
        const res = await fetchWithIdentity(`${baseUrl}/v1/audit/export?${q}`);
        if (!res.ok) {
          const body = await res.json().catch(() => null);
          throw new ApiError(body?.error?.message ?? `The export was refused (${res.status}).`, res.status, body?.error?.team, body?.error?.code);
        }
        const name = /filename="([^"]+)"/.exec(res.headers.get('Content-Disposition') ?? '')?.[1] ?? 'audit-log.csv';
        return { url: URL.createObjectURL(await res.blob()), name };
      },
    },
  };
}
