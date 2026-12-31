'use client';

import * as React from 'react';
import { keepPreviousData, useIsMutating, useMutation, useQueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api } from '@/lib/api';
import { sdk } from '@/lib/api/ops-sdk';
import type {
  BulkDocumentsInput, DocumentFilters,
  ItemFilters,
  KbFilters,
  KnowledgeBaseInput,
  KnowledgeBasePatch,
  PreviewReader,
  QueryInput,
  RunFilters,
  SourceFilters,
  ScopesInput,
  SettingsTried,
  SourceInput,
  SourcePatch,
  SyncOptions,
  WrittenItemInput,
} from '@/lib/types/knowledge';
import { createBaseWithFiles } from '@/lib/new-base';
import { PICK_LIST } from '@/lib/pick-lists';
import { refreshAfterDelete } from '@/lib/refresh-after-delete';
import { isRiskBaseName } from '@/lib/risk-base-name';
import type { ListParams } from '@/lib/types/query';
import { useCan } from './me-queries';
import { useServerList } from './server-list';
import { useTeamQuery } from './team-query';
import { useDebounced } from './use-debounced';

/** Every knowledge key starts with 'knowledge', so one invalidation refreshes lists, records and counts. */
export const kk = {
  kbs: (p: unknown) => ['knowledge', 'kbs', p] as const,
  kb: (id: string) => ['knowledge', 'kb', id] as const,
  documents: (id: string, p: unknown) => ['knowledge', 'kb', id, 'documents', p] as const,
  sources: (p: unknown) => ['knowledge', 'sources', p] as const,
  source: (id: string) => ['knowledge', 'source', id] as const,
  items: (id: string, p: unknown) => ['knowledge', 'source', id, 'items', p] as const,
  runs: (id: string, p: unknown) => ['knowledge', 'source', id, 'runs', p] as const,
  run: (id: string) => ['knowledge', 'run', id] as const,
  tombstones: (id: string) => ['knowledge', 'source', id, 'tombstones'] as const,
  aiEstimate: (id: string) => ['knowledge', 'source', id, 'ai-estimate'] as const,
  item: (id: string) => ['knowledge', 'item', id] as const,
  itemCard: (id: string) => ['knowledge', 'item', id, 'card'] as const,
  itemText: (id: string, page?: number, removed?: boolean) => ['knowledge', 'item', id, 'text', page ?? 1, !!removed] as const,
  settingsPreview: (id: string, itemId: string, tried: SettingsTried, page: number, aiCleaning: boolean) => ['knowledge', 'source', id, 'settings-preview', itemId, tried, page, aiCleaning] as const,
  lookups: ['knowledge', 'lookups'] as const,
  sourceKinds: ['knowledge', 'source-kinds'] as const,
};

/** While an index refresh or sync runs, poll so progress moves without a reload. */
const POLL_MS = 1500;
const pollWhile = (running: boolean) => (running ? POLL_MS : false);
/** Reads a followed list once more when what it followed ends: its last poll can come before the last rows are saved. */
function useLastRead<T extends { refetch: () => unknown }>(following: boolean, query: T): T {
  const { refetch } = query;
  const was = React.useRef(following);
  React.useEffect(() => {
    if (was.current && !following) void refetch();
    was.current = following;
  }, [following, refetch]);
  return query;
}

/** The mutation key of every call that starts a sync and answers only once it has run. */
const SYNC_ASKED = ['knowledge', 'sync-asked'];
/**
 * Whether such a call, made from any screen, is still unanswered: for `sourceId`, or for anything when left out. The
 * run exists before the answer does, so what shows it has to read again meanwhile.
 */
export const useSyncAsked = (sourceId?: string) =>
  useIsMutating({ mutationKey: SYNC_ASKED, predicate: (m) => !sourceId || (m.state.variables as { id?: string } | undefined)?.id === sourceId }) > 0;

export const useKnowledgeBases = (p: ListParams<KbFilters>) =>
  usePagedQuery({ queryKey: kk.kbs(p), queryFn: () => api.knowledge.kbs.list(p), refetchInterval: (q) => pollWhile(!!q.state.data?.data.some((k) => k.indexing)) });
export const useKnowledgeBase = (id: string, enabled = true) => {
  const asked = useSyncAsked();
  return useTeamQuery({ queryKey: kk.kb(id), queryFn: () => api.knowledge.kbs.get(id), enabled: enabled && !!id, refetchInterval: (q) => pollWhile(asked || !!q.state.data?.indexing || !!q.state.data?.attached.some((a) => a.running)) });
};
export const useAddPage = (id: string) => useWrite((i: { title: string; text: string }) => api.knowledge.kbs.addPage(id, i));
/** The base as it is stored now, read before a save (not cached: the answer must be current). */
export const useReadKb = (id: string) => useMutation({ mutationFn: () => api.knowledge.kbs.get(id) });
/** The base's documents a search for `title` finds, asked once before a page is saved (not cached: the answer must be current). */
export const useFindDocumentsTitled = (id: string) => useMutation({ mutationFn: (title: string) => api.knowledge.kbs.documents(id, { page: 1, pageSize: 50, search: title }) });
/** `names` holds the folder path of each file that came with its folder, by file id. */
export const useAddDocuments = (id: string) =>
  useWrite(({ fileIds, names, replace }: { fileIds: string[]; names?: Record<string, string>; replace?: boolean }) => api.knowledge.kbs.addDocuments(id, fileIds, names, replace), ['files']);
export const useKbDocuments = (id: string, p: ListParams<DocumentFilters>, polling = false) =>
  useLastRead(polling, usePagedQuery({ queryKey: kk.documents(id, p), queryFn: () => api.knowledge.kbs.documents(id, p), refetchInterval: pollWhile(polling) }));
export const useSourcesList = (p: ListParams<SourceFilters>) =>
  usePagedQuery({ queryKey: kk.sources(p), queryFn: () => api.knowledge.sources.list(p), refetchInterval: (q) => pollWhile(!!q.state.data?.data.some((s) => s.running)) });
export const useSource = (id: string, enabled = true) => {
  const asked = useSyncAsked(id);
  return useTeamQuery({ queryKey: kk.source(id), queryFn: () => api.knowledge.sources.get(id), enabled: enabled && !!id, refetchInterval: (q) => pollWhile(asked || !!q.state.data?.running) });
};
export const useSourceItems = (id: string, p: ListParams<ItemFilters>, polling = false) =>
  useLastRead(polling, usePagedQuery({
    queryKey: kk.items(id, p),
    queryFn: () => api.knowledge.sources.items(id, p),
    refetchInterval: (q) => pollWhile(polling || !!q.state.data?.data.some((i) => i.status === 'processing' || i.status === 'pending')),
  }));
export const useSourceRuns = (id: string, p: ListParams<RunFilters>) => {
  const asked = useSyncAsked(id);
  return usePagedQuery({ queryKey: kk.runs(id, p), queryFn: () => api.knowledge.sources.runs(id, p), refetchInterval: (q) => pollWhile(asked || !!q.state.data?.data.some((r) => r.status === 'queued' || r.status === 'running')) });
};
export const useSyncRun = (id: string | null) =>
  useTeamQuery({ queryKey: kk.run(id ?? ''), queryFn: () => api.knowledge.sources.run(id!), enabled: !!id, refetchInterval: (q) => pollWhile(q.state.data?.status === 'queued' || q.state.data?.status === 'running') });
const PIECES_PAGE = 50;
/**
 * A document's pieces matching `search`, a page at a time from GET /v1/items/{id}/chunks: a long document is never
 * loaded whole to search it. With `atPiece` and no search, the list opens on the page holding that piece; the route
 * lists pieces in order, so piece n is on page ceil(n / page size).
 */
export const useItemPieces = (id: string | undefined, search: string, enabled: boolean, atPiece?: number) =>
  useServerList(
    ['item-pieces', id],
    (ask) => sdk((ops) => ops.raw.kb.items_list_chunks({ path: { item_id: id ?? '' }, query: ask })),
    { search, enabled: enabled && !!id, pageSize: PIECES_PAGE, firstPage: atPiece && !search.trim() ? Math.ceil(atPiece / PIECES_PAGE) : 1 },
  );
export const useItem = (id: string | null) =>
  useTeamQuery({ queryKey: kk.item(id ?? ''), queryFn: () => api.knowledge.items.get(id!), enabled: !!id, refetchInterval: (q) => pollWhile(q.state.data?.status === 'processing') });
/** The document's card: what it is, its author and date, a summary and the claims it makes. */
export const useItemCard = (id: string) =>
  useTeamQuery({ queryKey: kk.itemCard(id), queryFn: () => sdk((ops) => ops.raw.kb.items_get_card({ path: { item_id: id } })), enabled: !!id });
/** What was read from an item's file, by section with page places, for the document view; asked again while the file is still being read. */
/** One page of what was read from the item's file; the page before stays shown while the next loads. */
export const useItemText = (id: string, page = 1, enabled = true, removed = false) =>
  useTeamQuery({
    queryKey: kk.itemText(id, page, removed),
    queryFn: () => sdk((ops) => ops.raw.kb.items_get_text({ path: { item_id: id }, query: { page, removed: removed || undefined } })),
    placeholderData: keepPreviousData,
    enabled: !!id && enabled,
    refetchInterval: (q) => pollWhile(q.state.data?.status === 'reading'),
  });
/**
 * One of the source's documents under the settings `tried`, beside how it is now. Turning its pages keeps the page before
 * on screen. With `aiCleaning` the service asks the model, so the answer is kept and never asked for again by itself.
 */
export const useSettingsPreview = (id: string, itemId: string, tried: SettingsTried, page: number, aiCleaning: boolean) =>
  useTeamQuery({
    queryKey: kk.settingsPreview(id, itemId, tried, page, aiCleaning),
    queryFn: () => sdk((ops) => ops.raw.kb.sources_preview_split({ path: { source_id: id }, body: { itemId, page, aiCleaning, ...tried } })),
    staleTime: aiCleaning ? Infinity : undefined,
    placeholderData: (before, asked) => (asked?.queryKey[4] === itemId ? before : undefined),
    enabled: !!itemId,
    retry: false,
  });
export const useSourceKinds = (enabled = true) => useTeamQuery({ queryKey: kk.sourceKinds, queryFn: api.knowledge.sourceKinds, enabled, meta: PICK_LIST, staleTime: 60_000 });
/** What a website or app source with `config` would take in, before it exists; asked only while the settings are valid. */
/** What a plugin source's picker offers for `input` (a search, or what a picked parent holds). */
export const useSourceScopes = (input: ScopesInput, enabled: boolean) =>
  useTeamQuery({ queryKey: ['knowledge', 'source-scopes', input], queryFn: () => api.knowledge.sources.scopes(input), enabled, retry: false, staleTime: 60_000 });
export const useSourcePreview = (config: Record<string, unknown>, enabled: boolean, reader?: PreviewReader) =>
  useTeamQuery({ queryKey: ['knowledge', 'source-preview', config, reader], queryFn: () => api.knowledge.sources.preview(config, reader), enabled, retry: false, staleTime: 60_000 });
/** The caller's team's agents citing knowledge base `kbId`, from agents-service's knowledge usage. */
/** `enabled` false for someone who may not read agents (a member), so the page asks nothing it would be refused. */
export const useAgentsCiting = (kbId: string, enabled = true) =>
  useTeamQuery({
    queryKey: ['agents', 'knowledge-usage', kbId],
    queryFn: () => sdk((ops) => ops.raw.agents.agents_knowledge_usage({ query: { ids: [kbId] } })),
    staleTime: 60_000,
    enabled,
    select: (rows) => rows.find((r) => r.kbId === kbId)?.agents ?? [],
  });
/** One kernel turn of an agent, as the Playground's answer: what the agent would say, nothing kept. */
export const useAgentTurn = () => useMutation({ mutationFn: ({ agentId, message }: { agentId: string; message: string }) => api.agents.test(agentId, message) });
export const useKnowledgeLookups = (enabled = true) => useTeamQuery({ queryKey: kk.lookups, queryFn: api.knowledge.lookups, meta: PICK_LIST, staleTime: 60_000, enabled });

/** Knowledge base names are agent collections, so writes also refresh the shared lookups and agent pages. */
function useWrite<A, R>(fn: (a: A) => Promise<R>, alsoRoots: string[] = [], mutationKey?: string[]) {
  const qc = useQueryClient();
  return useMutation({
    mutationKey,
    mutationFn: fn,
    onSuccess: () => Promise.all(['knowledge', ...alsoRoots].map((r) => qc.invalidateQueries({ queryKey: [r] }))),
  });
}

/** A delete of one record: `gone` is the key its own queries start with, which are not asked for again. */
function useDelete(fn: (id: string) => Promise<unknown>, gone: (id: string) => readonly unknown[], alsoRoots: string[] = []) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: (_, id) => refreshAfterDelete(qc, ['knowledge', ...alsoRoots], gone(id)) });
}

// Files chosen in the create dialog are added once the base exists, so they index at once with its settings.
/** A new base and its files; a base whose files are refused is still returned, with why (`createBaseWithFiles`). */
export const useCreateKb = () =>
  useWrite(
    ({ input, fileIds = [], names }: { input: KnowledgeBaseInput; fileIds?: string[]; names?: Record<string, string> }) => createBaseWithFiles(api.knowledge.kbs, input, fileIds, names),
    ['lookups', 'files'],
  );
/** Adds files to a base named at the time of the call: the bases list retries the files a new base was refused. */
export const useAddFilesTo = () =>
  useWrite(({ id, fileIds, names }: { id: string; fileIds: string[]; names?: Record<string, string> }) => api.knowledge.kbs.addDocuments(id, fileIds, names), ['files']);
export const useUpdateKb = (id: string) => useWrite((p: KnowledgeBasePatch) => api.knowledge.kbs.update(id, p), ['lookups']);
export const useDeleteKb = () => useDelete((id) => api.knowledge.kbs.remove(id), kk.kb, ['lookups']);
export const useRefreshKb = () => useWrite((id: string) => sdk((ops) => ops.knowledge.refresh(id)), [], SYNC_ASKED);
export const useRetryKbFailed = () => useWrite((id: string) => sdk((ops) => ops.knowledge.refresh(id, { failedOnly: true })), [], SYNC_ASKED);
export const useAttachSources = (id: string) => useWrite((ids: string[]) => api.knowledge.kbs.attachSources(id, ids));
export const useDetachSource = (id: string) => useWrite((sourceId: string) => api.knowledge.kbs.detachSource(id, sourceId));
export const useKbQuery = (id: string) => useMutation({ mutationFn: (i: QueryInput) => api.knowledge.kbs.query(id, i) });
/** Search across several knowledge bases, as chat and workflow knowledge steps do. */

export const useCreateSource = () =>
  useWrite(({ input, sync, kbIds }: { input: SourceInput; sync?: boolean; kbIds?: string[] }) => api.knowledge.sources.create(input, { sync, kbIds }));
export const useUpdateSource = (id: string) => useWrite((p: SourcePatch) => api.knowledge.sources.update(id, p));
export const useDeleteSource = () => useDelete((id) => api.knowledge.sources.remove(id), kk.source);
export const usePutSourceItem = () => useWrite(({ id, input }: { id: string; input: WrittenItemInput }) => api.knowledge.sources.putItem(id, input));
/** The source's items a search for `title` finds, asked once before a page is saved into it (not cached). */
export const useFindItemsTitled = (id: string) => useMutation({ mutationFn: (title: string) => api.knowledge.sources.items(id, { page: 1, pageSize: 50, search: title }) });
export const useAddSourceFiles = () => useWrite(({ id, fileIds, names, replace }: { id: string; fileIds: string[]; names?: Record<string, string>; replace?: boolean }) => api.knowledge.sources.addFiles(id, fileIds, names, replace), ['files']);
export const useSyncSource = () => useWrite(({ id, opts }: { id: string; opts?: SyncOptions }) => api.knowledge.sources.sync(id, opts), [], SYNC_ASKED);
export const useAiEstimate = (id: string, enabled = true) => useTeamQuery({ queryKey: kk.aiEstimate(id), queryFn: () => api.knowledge.sources.aiEstimate(id), enabled });
/** Approves a new source's AI steps right after Add source creates it; refused unless the caller owns the knowledge. */
export const useApproveAiSteps = () => useWrite((id: string) => api.knowledge.sources.decideAiSteps(id, 'approve'));
export const useDecideAiSteps = (id: string) => useWrite((decision: 'approve' | 'revoke') => api.knowledge.sources.decideAiSteps(id, decision));
export const useCancelRun = () => useWrite((runId: string) => api.knowledge.sources.cancelRun(runId));
export const useTombstones = (id: string) => useTeamQuery({ queryKey: kk.tombstones(id), queryFn: () => api.knowledge.sources.tombstones(id) });
export const useLiftTombstones = (id: string) => useWrite((ids: string[]) => api.knowledge.sources.liftTombstones(id, ids));
/** Leaves one text out of the source or puts one back, over the texts it leaves out now, not the ones last shown. */
export const useLeaveOutText = (id: string) =>
  useWrite(async ({ add, remove }: { add?: string; remove?: string }) => {
    const { cleaning } = await api.knowledge.sources.get(id);
    const kept = cleaning.leaveOut.filter((t) => t !== remove);
    return api.knowledge.sources.update(id, { cleaning: { ...cleaning, leaveOut: add ? [...kept, add] : kept } });
  });
export const usePauseSource = () => useWrite(({ id, paused }: { id: string; paused: boolean }) => api.knowledge.sources.setPaused(id, paused));

export const useVerifyItem = () => useWrite(({ id, verified, until }: { id: string; verified: boolean; until?: string }) => api.knowledge.items.verify(id, verified, until));
export const useMarkOutdated = () => useWrite(({ id, note }: { id: string; note: string }) => api.knowledge.items.markOutdated(id, note));
export const useRetireItem = () => useWrite((id: string) => api.knowledge.items.retire(id));
export const useRestoreItem = () => useWrite((id: string) => api.knowledge.items.restore(id));
export const useBulkDocuments = () => useWrite((i: BulkDocumentsInput) => api.knowledge.items.bulk(i));
export const useExportDocuments = (id: string) => useMutation({ mutationFn: (p: ListParams<DocumentFilters>) => api.knowledge.kbs.exportDocuments(id, p) });
export const useFlagItem = () => useWrite(({ id, kind, note }: { id: string; kind: 'outdated' | 'check'; note: string }) => api.knowledge.items.flag(id, { kind, note }));
export const useSettleFlag = () => useWrite(({ id, status }: { id: string; status: 'resolved' | 'dismissed' }) => api.knowledge.items.settleFlag(id, status));
export const useDeleteItem = () => useDelete((id) => api.knowledge.items.remove(id), kk.item);
export const useSetItemOwner = () => useWrite(({ id, owner }: { id: string; owner: string }) => api.knowledge.items.setOwner(id, owner));

/** What a screen needs of a knowledge base to name and colour it. */
export interface KbName {
  id: string;
  name: string;
  color: string;
}

/**
 * Names and colours for the knowledge bases a screen holds ids of, asked of GET /v1/knowledge-bases by `ids` (pages of
 * 50, following `hasNext`). With no ids nothing is asked: without `ids` the route returns its default page. A reader without
 * knowledge.view in the team (a chat user) is refused the route, so nothing is asked for them either.
 */
export const useKnowledgeBaseNames = (ids: string[]) => {
  const wanted = [...new Set(ids)].sort();
  const reads = useCan('knowledge', 'view') === true;
  return useTeamQuery({
    queryKey: ['knowledge', 'kb-names', wanted],
    enabled: wanted.length > 0 && reads,
    staleTime: 30_000,
    queryFn: async () => {
      const found: KbName[] = [];
      for (let page = 1; ; page++) {
        const res = await sdk((ops) => ops.raw.kb.knowledge_bases_list({ query: { ids: wanted, page, pageSize: 50 } }));
        found.push(...res.data.map((k) => ({ id: k.id, name: k.name, color: k.color })));
        if (!res.pagination.hasNext) return found;
      }
    },
  });
};

/**
 * Whether the person's Knowledge list holds a risk base: a project's own ("Risk: <name>") or the team's Policy library.
 * The server's search also matches descriptions and owners, so each page found is checked by name; a sample install,
 * which makes neither, answers false.
 */
export const useSeesRiskBase = (enabled: boolean) =>
  useTeamQuery({
    queryKey: ['knowledge', 'sees-risk-base'],
    enabled,
    queryFn: async (): Promise<boolean> => {
      for (const search of ['Risk: ', 'Policy library']) {
        const res = await sdk((ops) => ops.raw.kb.knowledge_bases_list({ query: { search, pageSize: 50 } }));
        if (res.data.some((k) => isRiskBaseName(k.name))) return true;
      }
      return false;
    },
  });

/**
 * The knowledge bases whose name matches `search`, 20 at most, searched on the server once typing pauses. `within` limits
 * the search to those ids (an agent's own list); an empty `within` asks nothing.
 */
export const useKnowledgeBaseSearch = (search: string, enabled = true, within?: string[]) => {
  const text = useDebounced(search.trim(), 200);
  return useTeamQuery({
    queryKey: ['knowledge', 'kb-search', text, within ?? null],
    enabled: enabled && (!within || within.length > 0),
    placeholderData: keepPreviousData,
    queryFn: async (): Promise<KbName[]> => {
      const res = await sdk((ops) => ops.raw.kb.knowledge_bases_list({ query: { search: text || undefined, ids: within, pageSize: 20 } }));
      return res.data.map((k) => ({ id: k.id, name: k.name, color: k.color }));
    },
  });
};
