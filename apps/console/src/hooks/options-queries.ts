'use client';

import * as React from 'react';
import { keepPreviousData } from '@tanstack/react-query';

import { api } from '@/lib/api';
import { pageOptions } from '@/lib/api/options';
import { fetchAgents, fetchWorkflows } from './queries';
import { sdk } from '@/lib/api/ops-sdk';
import { keyWhere } from '@/lib/model-forms';
import { PICK_LIST } from '@/lib/pick-lists';
import type { CatalogModel, ProviderConnection, ProviderTypeInfo } from '@/lib/types/models';
import type { Team } from '@/lib/types/team';
import type { AgentFilters, ConnectionOptionsPage, Option, OptionsPage, OptionsParams, ToolOptionsPage, WorkflowFilters } from '@/lib/types/query';
import type { RefKind, ReferenceContext } from '@/lib/types/references';
import type { SkillLoading } from '@/lib/types/skills';
import { useTeamInfiniteQuery, useTeamQuery } from './team-query';

/** One picker's source: a cache key and the `/options` call behind it; `P` is a page that carries more than options. */
export interface OptionSource<P extends OptionsPage = OptionsPage> {
  key: string;
  fetch: (p: OptionsParams) => Promise<P>;
}

export const knowledgeBaseOptions: OptionSource = { key: 'kb-options', fetch: (p) => api.knowledge.kbs.options(p) };
/** A knowledge base's documents that search may answer from, searched and paged by its documents route; a page number is the cursor. */
export const kbDocumentOptions = (kbId: string): OptionSource => ({
  key: `kb-document-options:${kbId}`,
  fetch: async ({ search, cursor, limit = 25 }) => {
    const page = Number(cursor ?? 1);
    const res = await api.knowledge.kbs.documents(kbId, { page, pageSize: limit, search: search || undefined });
    return { data: res.data.map((d) => ({ id: d.id, label: d.title, hint: d.sourceName })), nextCursor: res.pagination.hasNext ? String(page + 1) : null };
  },
});
/** A source's documents that are in search, by title; a page number is the cursor. */
export const sourceDocumentOptions = (sourceId: string): OptionSource => ({
  key: `source-document-options:${sourceId}`,
  fetch: async ({ search, cursor, limit = 25 }) => {
    const page = Number(cursor ?? 1);
    const res = await api.knowledge.sources.items(sourceId, { page, pageSize: limit, search: search || undefined, filters: { status: ['indexed'] } });
    return { data: res.data.map((d) => ({ id: d.id, label: d.title })), nextCursor: res.pagination.hasNext ? String(page + 1) : null };
  },
});
export const toolOptions: OptionSource<ToolOptionsPage> = { key: 'tool-options', fetch: (p) => api.agents.toolOptions(p) };
/** An MCP link's picker: the team's tools and published workflows, no agents. */
export const linkToolOptions: OptionSource<ToolOptionsPage> = { key: 'link-tool-options', fetch: (p) => api.agents.toolOptions({ ...p, agents: false }) };
/** The team's files in Files; one not scanned clean is shown disabled with the reason. */
export const fileOptions: OptionSource = { key: 'file-options', fetch: (p) => api.files.options(p) };
/** The team's active people, by email: who a task is sent to. */
export const peopleOptions: OptionSource = { key: 'people-options', fetch: (p) => api.settings.members.options(p) };
/**
 * The people picker for a record that already names its person. That value is labelled with the name the record came
 * with (the service joins it), so it reads as a name when the value is a user id, or the person may not list the
 * team's people; any other value, and every search, goes to the people list.
 */
export const heldPersonOptions = (held: { value: string; name: string }): OptionSource => ({
  key: `people-options:${held.value}:${held.name}`,
  fetch: (p) =>
    p.ids?.length === 1 && p.ids[0] === held.value ? Promise.resolve({ data: [{ id: held.value, label: held.name }], nextCursor: null }) : peopleOptions.fetch(p),
});
/** Who a role can be given to in the team the console acts in: its people and the workspace's groups, one list. */
export const roleHolderOptions = (roleId: string): OptionSource => ({ key: `role-holder-options:${roleId}`, fetch: (p) => api.teams.roleHolderOptions!(roleId, p) });
/**
 * The team's agents under `filters`, searched and paged by the agents list route (`ids` names the ones a stored choice
 * holds); a page number is the cursor.
 */
const agentsWhere = (key: string, filters: AgentFilters = {}): OptionSource => ({
  key,
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const page = Number(cursor ?? 1);
    const res = await fetchAgents({ page, pageSize: ids?.length ? Math.min(ids.length, 50) : limit, ids, search: ids?.length ? undefined : search, filters });
    return { data: res.data.map((a) => ({ id: a.id, label: a.name, hint: a.role || null })), nextCursor: !ids?.length && res.pagination.hasNext ? String(page + 1) : null };
  },
});
export const agentOptions = agentsWhere('agent-options');
/** A page of teams to pick: each choice carries its team, so a switch needs no second read. */
export interface TeamOptionsPage extends OptionsPage {
  data: (OptionsPage['data'][number] & { team: Team })[];
}

/**
 * The teams the person may switch to, by name, from GET /v1/teams (`ids` labels a stored choice); a page number is the
 * cursor. With `allowed`, any other team is shown disabled with `reason`, so a form offers only the teams it may act in.
 */
export const teamOptions = (allowed?: string[], reason = 'You can’t do this in that team.'): OptionSource<TeamOptionsPage> => ({
  key: allowed ? `team-options:${[...allowed].sort().join(',')}` : 'team-options',
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const page = Number(cursor ?? 1);
    const res = await api.teams.list({ page, pageSize: ids?.length ? ids.length : limit, ids: ids?.length ? ids : undefined, search: ids?.length ? undefined : search });
    return {
      data: res.data.map((t) => ({ id: t.id, label: t.name, hint: t.scope === 'all' ? 'All teams' : null, disabled: allowed && !allowed.includes(t.id) ? reason : null, team: t })),
      nextCursor: !ids?.length && res.pagination.hasNext ? String(page + 1) : null,
    };
  },
});
/** The agents the person may hand a chat to, as GET /v1/chat-targets/options lists them: the composer's `@` list. */
export const chatAgentOptions: OptionSource = { key: 'chat-agent-options', fetch: (p) => api.chat.agentOptions(p) };
/** The agents an embed can serve: published ones. */
export const publishedAgentOptions = agentsWhere('published-agent-options', { availability: ['published'] });
/** The team's workflows (both engines) under `filters`, searched and paged by the workflows list route; a page number is the cursor. */
const workflowsWhere = (key: string, filters: WorkflowFilters = {}): OptionSource => ({
  key,
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const page = Number(cursor ?? 1);
    const res = await fetchWorkflows({ page, pageSize: ids?.length ? Math.min(ids.length, 50) : limit, ids, search: ids?.length ? undefined : search, filters });
    return {
      data: res.data.map((w) => ({ id: w.id, label: w.name, hint: w.status === 'live' ? null : w.status })),
      nextCursor: !ids?.length && res.pagination.hasNext ? String(page + 1) : null,
    };
  },
});
/** Every workflow of the team. */
export const workflowOptions = workflowsWhere('workflow-options');
/**
 * The agents and workflows a risk project can stand for, searched and paged on the server (GET
 * /v1/risk/subject-options), one already a project shown disabled with its name. An option's id is `agent:<id>` or
 * `workflow:<id>` and its hint names the kind, because one list cannot draw group headings.
 */
export const riskSubjectOptions: OptionSource = {
  key: 'risk-subject-options',
  fetch: ({ search, cursor, ids, limit = 25 }) =>
    sdk((ops) =>
      ops.raw.platform.risk_subject_options({
        query: { search: ids?.length ? undefined : search || undefined, cursor: ids?.length ? undefined : cursor ?? undefined, limit: Math.max(2, Math.min(limit, 50)), ids: ids?.length ? ids : undefined },
      }),
    ),
};
/** The team's active people a new risk project can be given to, by user id, searched by name or email. */
export const riskOwnerOptions: OptionSource = {
  key: 'risk-owner-options',
  fetch: ({ search, cursor, ids, limit = 25 }) =>
    sdk((ops) =>
      ops.raw.platform.risk_owner_options({
        query: { search: ids?.length ? undefined : search || undefined, cursor: ids?.length ? undefined : cursor ?? undefined, limit: Math.max(2, Math.min(limit, 50)), ids: ids?.length ? ids : undefined },
      }),
    ).then((page) => ({ data: page.data, nextCursor: page.nextCursor ?? null })),
};
/** Workflows a tool set's approval can name: tools-service refuses one that was never published. */
export const grantableWorkflowOptions = workflowsWhere('workflow-options:grantable', { status: ['live', 'paused'] });
/** Workflows a person may start by hand: those only other workflows start are left out. */
export const startableWorkflowOptions = workflowsWhere('workflow-options:startable', { startable: ['true'] });
/** Workflows a file can start: an email trigger, or a form with a file field; never one only other workflows start. */
export const fileWorkflowOptions = workflowsWhere('workflow-options:files', { startable: ['true'], takesFiles: ['true'] });
/**
 * The team's apps by the id the Apps page shows (plugin:<id>, a connection's id, builtin:<id>), from GET /v1/apps,
 * which searches by name and category and names cards with `ids`; a page number is the cursor.
 */
const appsWhere = (key: string, builtin: boolean): OptionSource => ({
  key,
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const page = Number(cursor ?? 1);
    const res = await sdk((ops) =>
      ops.raw.tools.apps_list({ query: { page, pageSize: ids?.length ? Math.min(ids.length, 50) : limit, ids: ids?.length ? ids : undefined, search: ids?.length ? undefined : search || undefined, include: builtin ? 'builtin' : undefined } }),
    );
    return { data: res.data.map((c) => ({ id: c.id, label: c.name, hint: c.category ?? null })), nextCursor: !ids?.length && res.pagination.hasNext ? String(page + 1) : null };
  },
});
/** The built-in apps stay pickable here (a mailbox reply is the write teams most often approve), off the Apps grid. */
export const appOptions = appsWhere('app-options', true);
/** The team's plugin apps and the apps a person added, without the built-in ones: where a step names an app's account. */
export const teamAppOptions = appsWhere('team-app-options', false);
/**
 * The apps a module may sign in through, by the id a module is bound to (the card's default account); an app with
 * none is left out of the page. `status` draws the badge a picker shows beside a name that is not healthy.
 */
export const connectionOptions: OptionSource<ConnectionOptionsPage> = {
  key: 'connection-options',
  fetch: async ({ search, cursor, limit = 25 }) => {
    const page = Number(cursor ?? 1);
    const res = await sdk((ops) => ops.raw.tools.apps_list({ query: { page, pageSize: limit, search: search || undefined, hasAccount: ['true'] } }));
    const data = res.data.flatMap((c) => (c.connectionId ? [{ id: c.connectionId, label: c.name, hint: c.category ?? null, status: c.status ?? 'draft' }] : []));
    return { data, nextCursor: res.pagination.hasNext ? String(page + 1) : null };
  },
};
/** The team's secrets by name a header may name (not those held by an account or auth config), searched on the name by the list route; a page number is the cursor. */
export const secretOptions: OptionSource = {
  key: 'secret-options',
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const page = Number(cursor ?? 1);
    const res = await sdk((ops) =>
      ops.raw.tools.secrets_list({ query: { page, pageSize: ids?.length ? Math.min(ids.length, 50) : limit, ids: ids?.length ? ids : undefined, search: ids?.length ? undefined : search || undefined, readOnly: ['false'] } }),
    );
    return { data: res.data.map((s) => ({ id: s.name, label: s.name })), nextCursor: !ids?.length && res.pagination.hasNext ? String(page + 1) : null };
  },
};
/** Live, published guardrails an agent may pin, searched on the server; `ids` labels the pins held. */
export const guardrailOptions: OptionSource = {
  key: 'guardrail-options',
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const res = await sdk((ops) => ops.raw.agents.guardrails_options({ query: { search: ids?.length ? undefined : search || undefined, cursor: ids?.length ? undefined : cursor ?? undefined, limit: ids?.length ? Math.min(ids.length, 50) : limit, ids: ids?.length ? ids : undefined } }));
    return { data: res.data.map((o) => ({ id: o.id, label: o.label, hint: o.hint ?? null, disabled: o.disabled ?? null })), nextCursor: res.nextCursor ?? null };
  },
};
/** Widgets, disabled with the reason when a button needs a tool outside `granted` (the draft's tools). */
export const widgetOptionsFor = (granted: string[]): OptionSource => ({ key: `widget-options:${[...granted].sort().join(',')}`, fetch: (p) => api.widgets.options(p, granted) });
/** Skills the agent may attach; `loading` keeps always-on or on-match ones. */
export const skillOptionsFor = (agentId: string, loading?: SkillLoading): OptionSource => ({ key: `skill-options:${agentId}:${loading ?? 'all'}`, fetch: (p) => api.skills.agents.options(agentId, p, loading) });

/**
 * A short fixed list (a setting's choices) as a source, so its picker is the shared one and searches it the way every
 * `/options` route does. Anything a service holds comes from its route instead.
 */
export const fixedOptions = (key: string, all: Option[]): OptionSource => ({ key: `fixed:${key}`, fetch: async (p) => pageOptions(all, p) });

/**
 * What an agent's brief or a skill's text can mention, one kind at a time: GET /v1/references with `kind`, searched and
 * paged on the server (`cursor`). An option's id is the mention's `kind:id`.
 */
export const referenceOptionsFor = (context: ReferenceContext, kind: RefKind): OptionSource => ({
  key: `reference-options:${'forAgent' in context ? `agent:${context.forAgent}` : `skill:${context.forSkill}`}:${kind}`,
  fetch: async ({ search, cursor, limit = 25 }) => {
    const found = await api.references.search(context, { search: search ?? '', kind, cursor, limit });
    const group = found.groups.find((g) => g.kind === kind);
    return { data: (group?.items ?? []).map((i) => ({ id: `${i.kind}:${i.id}`, label: i.label, hint: i.hint, disabled: i.disabled })), nextCursor: group?.nextCursor ?? null };
  },
});

/** The first page of several sources at once, one group each, for a list that shows every kind under its heading. */
export interface GroupedOptionSource {
  key: string;
  fetch: (search: string, limit: number) => Promise<{ group: string; label: string; page: OptionsPage }[]>;
}

/** Every kind a brief or a skill can mention, the first `limit` of each, in one GET /v1/references. */
export const referenceGroupsFor = (context: ReferenceContext): GroupedOptionSource => ({
  key: `reference-groups:${'forAgent' in context ? `agent:${context.forAgent}` : `skill:${context.forSkill}`}`,
  fetch: async (search, limit) => {
    const found = await api.references.search(context, { search, limit });
    return found.groups.map((g) => ({ group: g.kind, label: g.label, page: { data: g.items.map((i) => ({ id: `${i.kind}:${i.id}`, label: i.label, hint: i.hint, disabled: i.disabled })), nextCursor: g.nextCursor } }));
  },
});

/** The first page of each group for a search, run on the server once typing pauses; a group with more continues
 * through its own `OptionSource` and `useOptionSearch`. */
export function useGroupedOptionSearch(source: GroupedOptionSource, search: string, enabled: boolean, limit = 5) {
  const debounced = useDebounced(search);
  return useTeamQuery({
    queryKey: [source.key, 'search', debounced, limit],
    queryFn: () => source.fetch(debounced, limit),
    placeholderData: keepPreviousData,
    staleTime: 30_000,
    retry: false,
    enabled,
  });
}

function useDebounced(search: string): string {
  const [debounced, setDebounced] = React.useState(search);
  React.useEffect(() => {
    const t = setTimeout(() => setDebounced(search), 200);
    return () => clearTimeout(t);
  }, [search]);
  return debounced;
}

/** Pages of a source's options for a search, one page at a time as the list scrolls; the search runs on the server. */
export function useOptionSearch<P extends OptionsPage>(source: OptionSource<P>, search: string, enabled: boolean, limit = 25) {
  const debounced = useDebounced(search);
  return useTeamInfiniteQuery({
    queryKey: [source.key, 'search', debounced, limit],
    queryFn: ({ pageParam }) => source.fetch({ search: debounced, cursor: pageParam, limit }),
    meta: PICK_LIST,
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.nextCursor,
    placeholderData: keepPreviousData,
    enabled,
  });
}

/** Labels for stored ids, asked of the service by id rather than found in a list the browser loaded. */
export function useOptionLabels(source: OptionSource, ids: string[]) {
  const sorted = [...ids].sort();
  return useTeamQuery({
    queryKey: [source.key, 'labels', sorted],
    queryFn: () => source.fetch({ ids: sorted, limit: Math.max(sorted.length, 1) }),
    meta: PICK_LIST,
    enabled: sorted.length > 0,
    staleTime: 60_000,
  });
}

/** A page of connection choices; each carries its connection, so the model picker needs no second read. */
export interface ProviderConnectionOptionsPage extends OptionsPage {
  data: (OptionsPage['data'][number] & { connection: ProviderConnection })[];
}

/** The account's connections by name, searched on the server; `ids` names the ones a stored choice holds. */
export const providerConnectionOptions: OptionSource<ProviderConnectionOptionsPage> = {
  key: 'provider-connection-options',
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const page = Number(cursor ?? 1);
    const res = await api.providerConnections.list(ids?.length ? { page: 1, pageSize: Math.min(ids.length, 50), ids } : { page, pageSize: limit, search: search || undefined });
    return { data: res.data.map((c) => ({ id: c.id, label: c.name, hint: c.type, connection: c })), nextCursor: !ids?.length && res.pagination.hasNext ? String(page + 1) : null };
  },
};

/** A model choice carries what the catalog says of it, so the alias form prefills its price and shows what it can do. */
export interface ModelOptionsPage extends OptionsPage {
  data: (OptionsPage['data'][number] & { model: CatalogModel | null })[];
}

/**
 * The models of one connection: the catalog's, and for a type the catalog does not hold the ids its key lists. Each
 * list comes whole from models-service, so the search narrows it here and no model is hidden by paging.
 */
export const modelOptions = (connection: ProviderConnection): OptionSource<ModelOptionsPage> => ({
  key: `model-options:${connection.id}`,
  fetch: async ({ search, ids }) => {
    const catalog = await api.providerConnections.catalog(connection.id);
    const all: ModelOptionsPage['data'] = catalog.length
      ? catalog.map((m) => ({ id: m.id, label: m.id, hint: m.name === m.id ? null : m.name, model: m }))
      : connection.keyRef
        ? (await api.providerKeys.models(connection.keyRef, keyWhere(connection.type, connection))).map((m) => ({ id: m.id, label: m.id, hint: m.model && m.model !== m.id ? m.model : null, model: null }))
        : [];
    const q = search?.toLowerCase();
    return { data: all.filter((m) => (ids?.length ? ids.includes(m.id) : !q || m.label.toLowerCase().includes(q))), nextCursor: null };
  },
});

/** A provider type choice carries the registry entry, so the connect form needs no second read. */
export interface ProviderTypeOptionsPage extends OptionsPage {
  data: (OptionsPage['data'][number] & { type: ProviderTypeInfo })[];
}

/** The provider types a connection can be made of, by name; the registry lists them whole, so the search narrows that list here. */
export const providerTypeOptions: OptionSource<ProviderTypeOptionsPage> = {
  key: 'provider-type-options',
  fetch: async ({ search }) => {
    const q = search?.toLowerCase();
    const all = await api.providerConnections.types();
    return { data: all.filter((t) => !q || t.label.toLowerCase().includes(q)).map((t) => ({ id: t.id, label: t.label, hint: t.catalogued ? 'Built in' : 'Any endpoint', type: t })), nextCursor: null };
  },
};

