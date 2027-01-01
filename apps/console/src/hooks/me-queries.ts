'use client';

import { useMutation, useQueryClient } from '@tanstack/react-query';

import { api } from '@/lib/api';
import { AuthError, authProvider } from '@/lib/auth';
import type { NavGate } from '@/lib/nav';
import type { ListParams } from '@/lib/types/query';
import type { EffectivePermission, MemberRole, RoleCell, RoleInput } from '@/lib/types/settings';

import { type OptionSource } from './options-queries';
import { usePagedQuery } from './paged-query';
import { useSession } from './auth-queries';
import { useFlagStates } from './flag-queries';
import { useTeam } from './use-team';
import { useSessionQuery, useTeamQuery } from './team-query';

/** GET /v1/me, asked only with a session: a signed-out page is on its way to sign-in and would only be refused. */
const askMe = async () => {
  if (!(await authProvider.getSession())) throw new AuthError('Sign in again.', 'no_session', 401);
  return api.teams.me!();
};

/** The person's roles from platform-service (GET /v1/me); disabled off platform sign-in, where `teams.me` is absent. */
export const useMe = () => useSessionQuery({ queryKey: ['me'], queryFn: askMe, enabled: !!api.teams.me, staleTime: 60_000 });

/**
 * The role the person holds in the team the console acts in, to show on their account page (GET /v1/me). It decides
 * nothing: every screen asks `useCan` for the cell it needs. Undefined while loading and off platform sign-in.
 */
export function useTeamRole(): MemberRole | undefined {
  const { teamId } = useTeam();
  const me = useMe();
  return me.data?.teams.find((t) => t.id === teamId)?.role ?? me.data?.teams[0]?.role;
}

/**
 * What `can()` grants the person in each team and in every team, from the same GET /v1/me answer `useMe` reads (one
 * request, one cache entry); off platform sign-in, absent.
 */
export const useMyPermissions = () =>
  useSessionQuery({
    queryKey: ['me'],
    queryFn: askMe,
    enabled: !!api.teams.me,
    staleTime: 60_000,
    select: (me) => me.permissions,
  });

/**
 * Whether a cell counts for the caller. One scoped `shared` reaches only the records that name the person, so it counts
 * only for a caller that asks (`shared`); `all` and `own` always count, the service deciding whose row an `own` one is.
 */
export const cellCounts = (cell: { scope: string }, shared = false) => shared || cell.scope !== 'shared';

/** Whether the cells hold `area.action`. */
const holds = (cells: { area: string; action: string; scope: string }[] | undefined, area: string, action: string, shared = false) =>
  (cells ?? []).some((p) => p.area === area && p.action === action && cellCounts(p, shared));

/**
 * Whether the person may take `area.action` in the team the console acts in, as the service will decide it: the
 * team's own answer or one held in every team (a workspace admin). Off platform sign-in, where no grid is served, a
 * signed-in person may take every action. Undefined while loading, so nothing flashes on and off.
 */
/** Whether the person holds `area.action` across the whole workspace (a workspace admin), not only in a team. */
export function useCanInWorkspace(area: string, action: string): boolean | undefined {
  const perms = useMyPermissions();
  if (!api.teams.me) return false;
  if (!perms.data) return undefined;
  return holds(perms.data.workspace, area, action);
}

/** One page of the workspace's roles, one role with its grid, and a person's grants; disabled off platform sign-in. */
export const useRoles = (p: ListParams) => usePagedQuery({ queryKey: ['access', 'roles', p], queryFn: () => api.teams.roles!(p), enabled: !!api.teams.roles });
/**
 * Roles for a picker: searched on the server as typed, or named by id; a page number is the cursor. `except` leaves a
 * role out of what the picker offers (the role being deleted); `filters` are the server's own (`builtin`,
 * `canDecideReviews`), so each page already holds only what the field offers.
 */
export const rolesWhere = (key: string, except: string[] = [], filters?: Record<string, string[]>): OptionSource => ({
  key,
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const page = Number(cursor ?? 1);
    const res = await api.teams.roles!(ids?.length ? { page: 1, pageSize: Math.min(ids.length, 50), ids } : { page, pageSize: limit, search: search || undefined, filters });
    return {
      data: res.data.filter((r) => ids?.includes(r.id) || !except.includes(r.id)).map((r) => ({ id: r.id, label: r.name, hint: r.description })),
      nextCursor: !ids?.length && res.pagination.hasNext ? String(page + 1) : null,
    };
  },
});
export const useRole = (id: string) => useTeamQuery({ queryKey: ['access', 'role', id], queryFn: () => api.teams.role!(id), enabled: !!api.teams.role && !!id });
/** Saves every cell of a role, or puts a built-in role back to its default; both refresh the role and the role list. */
export function useEditRole(id: string) {
  const qc = useQueryClient();
  const settled = () => Promise.all([qc.invalidateQueries({ queryKey: ['access', 'role', id] }), qc.invalidateQueries({ queryKey: ['access', 'roles'] })]);
  const save = useMutation({ mutationFn: (cells: RoleCell[]) => api.teams.editRole!(id, cells), onSuccess: settled });
  const reset = useMutation({ mutationFn: () => api.teams.resetRole!(id), onSuccess: settled });
  return { save, reset };
}
/** Whether the signed-in person makes and changes the workspace's roles: access.manage, on platform sign-in. */
export function useManagesRoles(): boolean {
  return useCan('access', 'manage') === true && !!api.teams.createRole;
}

/** Makes a custom role; the list refreshes so it shows at once. */
export function useCreateRole() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (input: RoleInput) => api.teams.createRole!(input), onSuccess: () => qc.invalidateQueries({ queryKey: ['access', 'roles'] }) });
}

/** Renames or deletes a custom role (`moveTo`: the role its holders move to). */
export function useRoleChanges(id: string) {
  const qc = useQueryClient();
  const settled = () => Promise.all([qc.invalidateQueries({ queryKey: ['access', 'role', id] }), qc.invalidateQueries({ queryKey: ['access', 'roles'] })]);
  const rename = useMutation({ mutationFn: (input: { name: string; description?: string }) => api.teams.renameRole!(id, input), onSuccess: settled });
  const remove = useMutation({ mutationFn: (moveTo?: string) => api.teams.deleteRole!(id, moveTo), onSuccess: settled });
  return { rename, remove };
}

/** One page of who holds a role (with the total), read while the delete dialog is open. */
export const useRoleHolders = (id: string, enabled: boolean, p: ListParams = { page: 1, pageSize: 10 }) =>
  useTeamQuery({ queryKey: ['access', 'role', id, 'holders', p], queryFn: () => api.teams.roleHolders!(id, p), enabled: enabled && !!api.teams.roleHolders });

/** Gives the role to a person or a group in the team the console acts in; the role's count and holders refresh. */
export function useGiveRoleTo(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (holder: { kind: 'person' | 'group'; id: string }) => api.teams.giveRoleTo!(id, holder),
    onSuccess: () => Promise.all([qc.invalidateQueries({ queryKey: ['access', 'role', id] }), qc.invalidateQueries({ queryKey: ['access', 'roles'] })]),
  });
}

/** The custom roles given to a person, and giving or taking one; their access refreshes after either. */
export function useRoleGrants(personId: string, p: ListParams = { page: 1, pageSize: 20 }) {
  const qc = useQueryClient();
  const grants = useTeamQuery({ queryKey: ['access', 'person', personId, 'grants', p], queryFn: () => api.teams.roleGrants!(personId, p), enabled: !!api.teams.roleGrants && !!personId });
  const settled = () => Promise.all([qc.invalidateQueries({ queryKey: ['access', 'person', personId] }), qc.invalidateQueries({ queryKey: ['access', 'roles'] })]);
  const give = useMutation({ mutationFn: (input: { roleId: string }) => api.teams.giveRole!(personId, input), onSuccess: settled });
  const take = useMutation({ mutationFn: (grantId: string) => api.teams.takeRole!(personId, grantId), onSuccess: settled });
  return { grants, give, take, available: !!api.teams.giveRole };
}

export const usePersonPermissions = (id: string) =>
  useTeamQuery({ queryKey: ['access', 'person', id], queryFn: () => api.teams.personPermissions!(id), enabled: !!api.teams.personPermissions && !!id });

/** Why the signed-in person may not take `area.action` here, read only for a control that is locked. */
export function useWhy(area: string, action: string, enabled: boolean) {
  const { teamId } = useTeam();
  return useTeamQuery({ queryKey: ['access', 'why', teamId, area, action], queryFn: () => api.teams.why!(area, action), enabled: enabled && !!api.teams.why, staleTime: 60_000 });
}

/** Runs one access check; a mutation, as each check is written to the audit log. */
export const useCheckAccess = () =>
  useMutation({ mutationFn: (input: { personId: string; area: string; action: string; owner?: string; requestedBy?: string }) => api.teams.checkAccess!(input) });

/** Renames the workspace; the header reads the new name from the next /v1/me. */
export function useRenameWorkspace() {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (name: string) => api.teams.renameWorkspace!(name), onSuccess: () => qc.invalidateQueries({ queryKey: ['me'] }) });
}

export function useCan(area: string, action: string, everyTeam = false, shared = false): boolean | undefined {
  return useCanCheck()(area, action, everyTeam, shared);
}

/**
 * Whether the person holds `area.action` in the team the console acts in (or workspace-wide), as the service checks a
 * team's own settings: a cell held only in the Security team does not count, unlike `useCan`. Off platform sign-in a
 * signed-in person may take every action, as in `useCan`.
 */
export function useCanInTeam(area: string, action: string): boolean | undefined {
  const { teamId, team } = useTeam();
  const current = team?.id ?? teamId;
  const perms = useMyPermissions();
  const { session } = useSession();
  if (!api.teams.me) return session ? true : undefined;
  if (!perms.data) return undefined;
  return holds(perms.data.workspace, area, action) || holds(perms.data.teams.find((t) => t.teamId === current)?.heldInTeam, area, action);
}

/**
 * Whether the person may open a nav page with these needs (lib/nav.ts): true for a page that needs nothing, undefined
 * while permissions load. The sidebar, the title switcher and search all read it, so none offers a page that refuses.
 */
export function useNavAllows(): (needs?: NavGate) => boolean | undefined {
  const can = useCanCheck();
  const flag = useFlagStates();
  return (needs) => {
    if (!needs) return true;
    if ('flag' in needs) {
      const state = flag(needs.flag);
      return state === 'loading' ? undefined : state === 'on';
    }
    return can(needs.area, needs.action, needs.everyTeam);
  };
}

/**
 * Every permission that counts where the console acts, as the services' `can()` decides: those held in every team, those
 * held in the acting team, and the Security team's own, which are held there whatever team the console acts in. The one
 * list `useCanCheck` and the policies' "Changed by" read; each leaves out the `shared` ones. Undefined while
 * permissions load.
 */
export function useGrants(): EffectivePermission[] | undefined {
  // The team the console acts in: the stored id when it is one of the person's teams, else their first, as useTeam does.
  const { teamId, team } = useTeam();
  const current = team?.id ?? teamId;
  const { data } = useMyPermissions();
  return data && [...(data.workspace ?? []), ...data.teams.flatMap((t) => (t.teamId === current ? t.permissions : t.permissions.filter((p) => p.securityTeamOnly)))];
}

/**
 * useCan as a function, for a list whose checks are known only as data (the sidebar's rows). `everyTeam` asks for the
 * cell held in every team at once (a `*` role), the account admin's check.
 */
export function useCanCheck(): (area: string, action: string, everyTeam?: boolean, shared?: boolean) => boolean | undefined {
  const grants = useGrants();
  const perms = useMyPermissions();
  const { session } = useSession();
  return (area, action, everyTeam = false, shared = false) => {
    // Off platform sign-in no grid is served: a signed-in person may take every action (the mock has no roles to tell them apart).
    if (!api.teams.me) return session ? true : undefined;
    if (!perms.data || !grants) return undefined;
    return holds(everyTeam ? perms.data.workspace : grants, area, action, shared);
  };
}

/**
 * The person's teams in which they hold `area.action`: `'all'` when a workspace role grants it in every team,
 * undefined while permissions load. A list that spans teams shows only these, and a team picker offers only these.
 */
export function useTeamsAllowing(area: string, action: string): string[] | 'all' | undefined {
  const { team, teamId } = useTeam();
  const perms = useMyPermissions();
  const here = useCanCheck()(area, action);
  // Without per-team permissions only the current team's answer is known.
  if (!api.teams.me) return here === undefined ? undefined : here ? [team?.id ?? teamId] : [];
  if (!perms.data) return undefined;
  if (holds(perms.data.workspace, area, action)) return 'all';
  return perms.data.teams.filter((t) => holds(t.permissions, area, action)).map((t) => t.teamId);
}

/** Who may take `area.action` in the current team, asked only while `enabled` (a "View only" notice is showing). */
/** Who holds `area.action` in `forTeam` (a record's team), else the current team. */
export function useHolders(area: string, action: string, enabled: boolean, forTeam?: string) {
  const { team, teamId } = useTeam();
  // platform-service refuses the holders route to a person without access.view (a Chat user); a notice then names nobody.
  const mayRead = useCan('access', 'view') === true;
  return useTeamQuery({
    queryKey: ['holders', forTeam ?? team?.id ?? teamId, area, action],
    queryFn: () => api.teams.holders!(area, action, forTeam),
    enabled: enabled && mayRead && !!api.teams.holders,
    staleTime: 60_000,
  });
}

/**
 * Whether the person may change the team's `area` records (agents by default): `can(area, edit)`, the cell the
 * services check, so the console and the service never disagree. False while loading.
 */
export function useCanBuild(area = 'agents'): boolean {
  return useCan(area, 'edit') === true;
}

/**
 * The workspace's name and the signed-in person for the header and sidebar: platform-service's own answer (GET
 * /v1/me) under platform sign-in, and the mock's sample workspace only when the console runs on the mock. The
 * environment is known only on the mock. `workspace` is unset when the workspace has no name, so nothing stands in for
 * it. Undefined while loading.
 */
export function useWorkspaceIdentity(): { workspace?: string; environment?: string; user: { name: string; email: string } } | undefined {
  const me = useMe();
  const lookups = useTeamQuery({ queryKey: ['lookups'], queryFn: api.lookups.get, staleTime: 5 * 60_000, enabled: !api.teams.me });
  if (api.teams.me) return me.data ? { workspace: me.data.tenantName ?? undefined, user: { name: me.data.user.name, email: me.data.user.email } } : undefined;
  return lookups.data ? { workspace: lookups.data.workspace.name, environment: lookups.data.workspace.environment, user: lookups.data.currentUser } : undefined;
}
