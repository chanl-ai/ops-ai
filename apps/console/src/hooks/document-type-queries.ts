"use client";

import { useMutation, useQueryClient } from "@tanstack/react-query";

import { fileOptions, type OptionSource } from "@/hooks/options-queries";
import { usePagedQuery } from "@/hooks/paged-query";
import { api } from "@/lib/api";
import { relativeTime } from "@/lib/format";
import type { ListParams } from "@/lib/types/query";
import type {
  DocumentTypeInput,
  DocumentTypeSampleInput,
  DocumentTypeTestRun,
  DocumentTypeVersionInput,
} from "@/lib/types/document-types";
import { teamKey, useTeamQuery } from "./team-query";

export const dtk = {
  list: ["document-types", "list"] as const,
  one: (id: string) => ["document-types", "one", id] as const,
  estimate: (id: string, version: number) =>
    ["document-types", "estimate", id, version] as const,
  prompt: (id: string, version: number) =>
    ["document-types", "prompt", id, version] as const,
  readingCost: ["document-types", "reading-cost"] as const,
  test: (id: string, testId: string) =>
    ["document-types", "test", id, testId] as const,
  /** Tests started in this session, by version: the service lists no past runs, so the page remembers its own. */
  sessionTests: (id: string) =>
    ["document-types", "session-tests", id] as const,
  tryEstimate: (id: string, files: number, readingTier: DocumentTypeVersionInput['readingTier'], many: boolean) =>
    ["document-types", "try-estimate", id, files, readingTier ?? 'team', many] as const,
  aTry: (id: string, tryId: string) =>
    ["document-types", "try", id, tryId] as const,
  /** The try last started in this session: the service lists no past tries, so the page remembers its own. */
  sessionTry: (id: string) => ["document-types", "session-try", id] as const,
};

/** One page of the team's types; the server searches, orders and counts. */
export const useDocumentTypes = (p: ListParams) =>
  usePagedQuery({
    queryKey: [...dtk.list, p],
    queryFn: () => api.files.documentTypes.list(p),
  });

/** Document types for a picker: searched on the server as typed, or named by id; a page number is the cursor. */
export const documentTypeOptions: OptionSource = {
  key: "document-type-options",
  fetch: async ({ search, cursor, limit = 25, ids }) => {
    const page = Number(cursor ?? 1);
    const res = await api.files.documentTypes.list(
      ids?.length
        ? { page: 1, pageSize: Math.min(ids.length, 50), ids }
        : { page, pageSize: limit, search: search || undefined },
    );
    return {
      data: res.data.map((t) => ({ id: t.id, label: t.name, hint: t.description })),
      nextCursor: !ids?.length && res.pagination.hasNext ? String(page + 1) : null,
    };
  },
};
export const useDocumentType = (id: string) =>
  useTeamQuery({
    queryKey: dtk.one(id),
    queryFn: () => api.files.documentTypes.get(id),
    enabled: !!id,
  });

/** A saved version's prompt. Corrections people make change it, so it is read again on each visit. */
export const useDocumentTypePrompt = (id: string, version: number) =>
  useTeamQuery({
    queryKey: dtk.prompt(id, version),
    queryFn: () => api.files.documentTypes.versionPrompt(id, version),
  });

export const useReadingCost = () =>
  useTeamQuery({
    queryKey: dtk.readingCost,
    queryFn: () => api.files.documentTypes.readingCost(),
  });

/** Writes change the type's page and the list; samples also change what references their files. */
function useDocumentTypeWrite<A, R>(
  fn: (a: A) => Promise<R>,
  alsoFiles = false,
) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: fn,
    // Not every `document-types` key: the session's test ids live in the cache and a refetch would forget them.
    onSuccess: () =>
      Promise.all([
        ...[
          dtk.list,
          ["document-types", "one"],
          ["document-types", "estimate"],
        ].map((queryKey) => qc.invalidateQueries({ queryKey })),
        ...(alsoFiles ? [qc.invalidateQueries({ queryKey: ["files"] })] : []),
      ]),
  });
}

export const useCreateDocumentType = () =>
  useDocumentTypeWrite((i: DocumentTypeInput) =>
    api.files.documentTypes.create(i),
  );
export const useAddDocumentTypeVersion = () =>
  useDocumentTypeWrite(
    ({ id, input }: { id: string; input: DocumentTypeVersionInput }) =>
      api.files.documentTypes.addVersion(id, input),
  );
export const useAddSample = () =>
  useDocumentTypeWrite(
    ({ id, input }: { id: string; input: DocumentTypeSampleInput }) =>
      api.files.documentTypes.addSample(id, input),
    true,
  );
export const useRemoveSample = () =>
  useDocumentTypeWrite(
    ({ id, sampleId }: { id: string; sampleId: string }) =>
      api.files.documentTypes.removeSample(id, sampleId),
    true,
  );

/** Read fresh each time the run dialog opens, since samples may have changed. */
export const useTestEstimate = (
  id: string,
  version: number,
  enabled: boolean,
) =>
  useTeamQuery({
    queryKey: dtk.estimate(id, version),
    queryFn: () => api.files.documentTypes.estimate(id, version),
    enabled: enabled && !!id && version > 0,
    staleTime: 0,
    gcTime: 0,
  });

/** The newest test started in this session for each version of a type. */
export function useSessionTests(id: string) {
  const qc = useQueryClient();
  return useTeamQuery({
    queryKey: dtk.sessionTests(id),
    // Nothing to fetch: a broad invalidation (a team switch) refetches it, which must keep the ids already held.
    queryFn: () => qc.getQueryData<Record<number, string>>(teamKey(dtk.sessionTests(id))) ?? {},
    initialData: {} as Record<number, string>,
    staleTime: Infinity,
    gcTime: Infinity,
  });
}

/** Starts a test and remembers it as the version's newest, so the Tests tab follows it. */
export function useStartTest() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) =>
      api.files.documentTypes.startTest(id, version),
    onSuccess: (run) => {
      qc.setQueryData<Record<number, string>>(
        teamKey(dtk.sessionTests(run.typeId)),
        (prev) => ({ ...prev, [run.version]: run.id }),
      );
      qc.setQueryData(teamKey(dtk.test(run.typeId, run.id)), run);
    },
  });
}

const settled = (run?: DocumentTypeTestRun) =>
  run?.status === "done" || run?.status === "failed";

/** Polls every 2 seconds while the test is queued or running. */
export const useTestRun = (id: string, testId: string | undefined) =>
  useTeamQuery({
    queryKey: dtk.test(id, testId ?? ""),
    queryFn: () => api.files.documentTypes.test(id, testId!),
    enabled: !!testId,
    refetchInterval: (q) =>
      q.state.data && !settled(q.state.data) ? 2000 : false,
    staleTime: (q) => (settled(q.state.data) ? Infinity : 0),
  });

/** The try last started in this session: what was tried, so its result keeps its own field names after the page changes. */
export interface SessionTry {
  id: string;
  input: DocumentTypeVersionInput;
  fileIds: string[];
}

export function useSessionTry(id: string) {
  const qc = useQueryClient();
  return useTeamQuery({
    queryKey: dtk.sessionTry(id),
    // Nothing to fetch, as in useSessionTests.
    queryFn: () => qc.getQueryData<SessionTry | null>(teamKey(dtk.sessionTry(id))) ?? null,
    initialData: null as SessionTry | null,
    staleTime: Infinity,
    gcTime: Infinity,
  });
}

/** Drops the remembered try: once its version is saved there is nothing left to compare. */
export function useForgetTry() {
  const qc = useQueryClient();
  return (id: string) => qc.setQueryData(teamKey(dtk.sessionTry(id)), null);
}

/** What a try spends: a version read Accurate, or read as several records, takes other calls than one that is not. */
export const useTryEstimate = (id: string, files: number, { readingTier, many }: DocumentTypeVersionInput) =>
  useTeamQuery({
    queryKey: dtk.tryEstimate(id, files, readingTier, many ?? false),
    queryFn: () => api.files.documentTypes.tryEstimate(id, files, { readingTier, many }),
    retry: false,
  });

export function useStartTry() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, input, fileIds }: { id: string; input: DocumentTypeVersionInput; fileIds: string[] }) =>
      api.files.documentTypes.startTry(id, { version: input, fileIds }),
    onSuccess: (started, { id, input, fileIds }) => {
      qc.setQueryData(teamKey(dtk.aTry(id, started.id)), started);
      qc.setQueryData<SessionTry>(teamKey(dtk.sessionTry(id)), { id: started.id, input, fileIds });
    },
  });
}

/** Polls every 2 seconds while the files are being read. */
export const useTry = (id: string, tryId: string) =>
  useTeamQuery({
    queryKey: dtk.aTry(id, tryId),
    queryFn: () => api.files.documentTypes.getTry(id, tryId),
    refetchInterval: (q) => (q.state.data?.status === "running" ? 2000 : false),
    staleTime: (q) => (q.state.data?.status === "done" ? Infinity : 0),
  });

/** Files for a try: before anything is typed, the ones the type read last come first, then the team's others. */
export function tryFileOptions(typeId: string): OptionSource {
  let asked: ReturnType<typeof api.files.documentTypes.readFiles> | undefined;
  const lastRead = () => (asked ??= api.files.documentTypes.readFiles(typeId, 20).catch((e) => ((asked = undefined), Promise.reject(e))));
  return {
    key: `try-file-options:${typeId}`,
    fetch: async (p) => {
      if (p.ids?.length) return fileOptions.fetch(p);
      const [page, { files }] = await Promise.all([fileOptions.fetch(p), lastRead()]);
      const read = files.map((f) => ({ id: f.fileId, label: f.name, hint: `Read by this type ${relativeTime(f.readAt)}` }));
      const byId = new Map(read.map((o) => [o.id, o]));
      if (p.search) return { ...page, data: page.data.map((o) => ({ ...o, hint: byId.get(o.id)?.hint ?? o.hint })) };
      return { ...page, data: [...(p.cursor ? [] : read), ...page.data.filter((o) => !byId.has(o.id))] };
    },
  };
}
