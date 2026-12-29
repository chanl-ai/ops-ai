'use client';

import * as React from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { usePagedQuery } from '@/hooks/paged-query';
import { api, filesOnService } from '@/lib/api';
import { sdk } from '@/lib/api/ops-sdk';
import { expirePickLists } from '@/lib/pick-lists';
import type { OpsAI } from '@chanl-ai/ops-ai';
import type { EvidenceExportInput, FileFilters, FilePurpose, FileScan, FileView, StorageCredentialInput, StorageSettingsInput, StorageTarget } from '@/lib/types/files';
import type { ListParams } from '@/lib/types/query';
import { teamKey, useTeamQuery } from './team-query';

/** True when Files runs on files-service, which does not set retention or export evidence yet. */
export const useFilesOnService = () => filesOnService;

export const fk = {
  watches: (p: unknown) => ['files', 'watches', p] as const,
  list: (p: unknown) => ['files', 'list', p] as const,
  one: (id: string) => ['files', 'one', id] as const,
  limits: ['files', 'limits'] as const,
  storage: ['files', 'storage'] as const,
};

export const useFiles = (p: ListParams<FileFilters> & { view: FileView }) => usePagedQuery({ queryKey: fk.list(p), queryFn: () => api.files.list(p) });
/** Polls while a scan is running so the sheet moves from Scanning to its result without a reload. */
export const useFile = (id: string | null) =>
  useTeamQuery({ queryKey: fk.one(id ?? ''), queryFn: () => api.files.get(id!), enabled: !!id, refetchInterval: (q) => (q.state.data?.scan.status === 'pending' ? 1000 : false) });
/** Reads several files' details at once, e.g. the names and sizes of files picked by id. */
export const useFileDetails = () => React.useCallback((ids: string[]) => Promise.all(ids.map((id) => api.files.get(id))), []);
export const useUploadLimits = () => useTeamQuery({ queryKey: fk.limits, queryFn: api.files.limits, staleTime: 60_000 });
export const useStorageSettings = (enabled = true) => useTeamQuery({ queryKey: fk.storage, queryFn: api.files.storage.get, enabled });

/** File writes show on the Files page, on whatever references the file, and in the audit log. */
function useFileWrite<A, R>(fn: (a: A) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: () => Promise.all(['files', 'logs'].map((k) => qc.invalidateQueries({ queryKey: [k] }))) });
}

/** Asks for a short-lived signed link; each one issued is audited. */
export const useDownloadFile = () => useFileWrite((id: string) => api.files.downloadUrl(id));
export const useSetRetention = () => useFileWrite(({ ids, classId }: { ids: string[]; classId: string }) => api.files.setRetention(ids, classId));
export const useSetLegalHold = () => useFileWrite(({ ids, hold, reason }: { ids: string[]; hold: boolean; reason: string }) => api.files.setLegalHold(ids, hold, reason));
export function useRemoveFiles() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (ids: string[]) => api.files.bulkRemove(ids),
    // A deleted file's own query is left out of the refresh: refetching it answers 404 while its sheet closes.
    onSuccess: (res) => {
      // Cached under the team key (useTeamQuery), so the plain key would match nothing and the file would refetch.
      const gone = new Set(res.updated.map((id) => JSON.stringify(teamKey(fk.one(id)))));
      return Promise.all([
        qc.invalidateQueries({ queryKey: ['files'], predicate: (q) => !gone.has(JSON.stringify(q.queryKey)) }),
        qc.invalidateQueries({ queryKey: ['logs'] }),
      ]);
    },
  });
}
export const useExportEvidence = () => useFileWrite((i: EvidenceExportInput) => api.files.exportEvidence(i));
export const useSaveStorage = () => useFileWrite((i: StorageSettingsInput) => api.files.storage.update(i));
export const useTestStorage = () => useMutation({ mutationFn: (target: StorageTarget) => api.files.storage.test(target) });
export const useStorageCredentials = (enabled = true) => useTeamQuery({ queryKey: [...fk.storage, 'credentials'], queryFn: api.files.storage.credentials.list, enabled });
export const useSetStorageCredential = () => useFileWrite((i: { name: string; input: StorageCredentialInput }) => api.files.storage.credentials.set(i.name, i.input));
export const useRemoveStorageCredential = () => useFileWrite((name: string) => api.files.storage.credentials.remove(name));

// ── Upload ──────────────────────────────────────────────────────────────────

export type UploadPhase = 'hashing' | 'uploading' | 'scanning' | 'ready' | 'blocked' | 'error';

export interface UploadItem {
  key: string;
  name: string;
  size: number;
  phase: UploadPhase;
  /** 0..1 while uploading. */
  progress: number;
  fileId?: string;
  /** The file's scan as Files answers it; unset for a file stored somewhere else. */
  scan?: FileScan;
  /** Set when the content was already stored in the team; the existing file is reused. */
  deduplicated?: boolean;
  error?: string;
  /** False when retrying cannot help (wrong type, too large). */
  retryable?: boolean;
  /** Set for a file of a folder, the same each time the folder is chosen, so a second choice adds nothing twice. */
  origin?: string;
}

/** Why a purpose does not take a file: `kind` to count by, `error` to say beside the file. */
export interface UploadRefusal {
  kind: 'type' | 'size' | 'empty';
  error: string;
}

const ext = (name: string) => name.split('.').pop()?.toLowerCase() ?? '';
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));

/** sha256 of the bytes, hex. Storage checks the PUT against it, so a corrupted transfer is refused. */
async function sha256(file: Blob & { name?: string; lastModified?: number }) {
  if (typeof crypto !== 'undefined' && crypto.subtle) {
    const buf = await crypto.subtle.digest('SHA-256', await file.arrayBuffer());
    return Array.from(new Uint8Array(buf), (b) => b.toString(16).padStart(2, '0')).join('');
  }
  // Insecure origins have no SubtleCrypto; the server computes the digest on completion instead.
  return `unverified-${file.name}-${file.size}-${file.lastModified ?? 0}`;
}

/**
 * The upload pipeline every upload in the console uses: check the purpose's limits, hash, ask the Files API for a
 * presigned URL, PUT straight to storage with progress, complete, then wait for the malware scan. Only
 * `components/shared/file-upload.tsx` calls it.
 */
export function useFileUpload({ purpose, team, retentionClass, multiple, upload }: { purpose: FilePurpose; team?: string; retentionClass?: string; multiple: boolean; upload?: (file: File) => Promise<{ fileId: string }> }) {
  const qc = useQueryClient();
  const limits = useUploadLimits();
  const limit = limits.data?.perPurpose.find((l) => l.purpose === purpose);
  const [items, setItems] = React.useState<UploadItem[]>([]);
  const sources = React.useRef(new Map<string, File>());
  const alive = React.useRef(true);
  React.useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);

  const patch = React.useCallback((key: string, p: Partial<UploadItem>) => {
    if (alive.current) setItems((xs) => xs.map((x) => (x.key === key ? { ...x, ...p } : x)));
  }, []);

  const run = React.useCallback(
    async (key: string, file: File) => {
      try {
        if (upload) {
          // A caller that stores the file somewhere other than Files: one request with the bytes.
          patch(key, { phase: 'uploading', progress: 0, error: undefined });
          const r = await upload(file);
          patch(key, { phase: 'ready', progress: 1, fileId: r.fileId });
          return;
        }
        patch(key, { phase: 'hashing', progress: 0, error: undefined });
        const digest = await sha256(file);
        patch(key, { phase: 'uploading' });
        const ticket = await api.files.createUpload({ name: file.name, size: file.size, mime: file.type, purpose, team, retentionClass, digest });
        await api.files.transfer(ticket, file, (f) => patch(key, { progress: f }));
        const done = await api.files.completeUpload(ticket.fileId, { digest });
        let f = done.file;
        patch(key, { phase: f.scan.status === 'pending' ? 'scanning' : 'ready', progress: 1, fileId: f.id, deduplicated: done.deduplicated, scan: f.scan });
        while (f.scan.status === 'pending' && alive.current) {
          await sleep(600);
          f = await api.files.get(f.id);
        }
        const ok = f.scan.status === 'clean';
        patch(key, { phase: ok ? 'ready' : 'blocked', scan: f.scan, error: ok ? undefined : f.scan.status === 'infected' ? `Quarantined: ${f.scan.detail ?? 'malware found'}` : (f.scan.detail ?? 'The scan could not read the file') });
        qc.invalidateQueries({ queryKey: ['files'] });
        // An upload is no mutation, so the client's mutation cache does not expire the pickers for it.
        void expirePickLists(qc);
      } catch (e) {
        const status = (e as { status?: number }).status ?? 0;
        // A browser words a lost connection as a TypeError.
        patch(key, { phase: 'error', error: e instanceof TypeError ? 'The connection was lost' : (e as Error).message, retryable: ![400, 413, 415].includes(status) });
      }
    },
    [patch, purpose, team, retentionClass, qc],
  );

  const refusal = React.useCallback(
    (file: File): UploadRefusal | undefined => {
      const type = ext(file.name);
      if (limit && !limit.allowedTypes.includes(type)) return { kind: 'type', error: `${type.toUpperCase() || 'This type'} is not accepted here. Accepted: ${limit.allowedTypes.map((t) => t.toUpperCase()).join(', ')}.` };
      if (limit && file.size > limit.maxSizeMb * 1024 * 1024) return { kind: 'size', error: `Over the ${limit.maxSizeMb} MB limit` };
      return file.size === 0 ? { kind: 'empty', error: 'The file is empty' } : undefined;
    },
    [limit],
  );

  const add = React.useCallback(
    (picked: File[], originOf?: (file: File) => string | undefined) => {
      const next: UploadItem[] = [];
      for (const file of multiple ? picked : picked.slice(0, 1)) {
        const key = `${file.name}-${file.size}-${file.lastModified}-${Math.random().toString(36).slice(2, 6)}`;
        const error = refusal(file)?.error;
        next.push({ key, name: file.name, size: file.size, phase: error ? 'error' : 'hashing', progress: 0, error, retryable: !error, origin: originOf?.(file) });
        if (!error) sources.current.set(key, file);
      }
      setItems((xs) => (multiple ? [...xs, ...next] : next));
      for (const it of next) if (it.phase !== 'error') void run(it.key, sources.current.get(it.key)!);
    },
    [refusal, multiple, run],
  );

  const remove = React.useCallback((key: string) => {
    sources.current.delete(key);
    setItems((xs) => xs.filter((x) => x.key !== key));
  }, []);
  const retry = React.useCallback(
    (key: string) => {
      const f = sources.current.get(key);
      if (f) void run(key, f);
    },
    [run],
  );
  const reset = React.useCallback(() => {
    sources.current.clear();
    setItems([]);
  }, []);

  return { items, add, refusal, remove, retry, reset, limit, limitsLoading: limits.isPending, scanning: limits.data?.scanning ?? true };
}

// ── Watched folders ─────────────────────────────────────────────────────────

type FilesOps = OpsAI['raw']['files'];
type Data<K extends keyof FilesOps> = Awaited<ReturnType<FilesOps[K]>>;
export type WatchPage = Data<'watches_list'>;
export type Watch = WatchPage['data'][number];
export type WatchLastCheck = NonNullable<Watch['lastCheck']>;
export type WatchInput = NonNullable<NonNullable<Parameters<FilesOps['watches_create_watch']>[0]>['body']>;

/** How often a list with a check running is read again, so Checking… ends without a reload. */
const CHECK_POLL_MS = 2000;

/** One page of the team's watched folders, searched on the server (GET /v1/watches); polls while a check runs. */
export const useWatches = (p: ListParams) =>
  usePagedQuery({
    queryKey: fk.watches(p),
    queryFn: () => sdk((ops) => ops.raw.files.watches_list({ query: { page: p.page, pageSize: p.pageSize, search: p.search } })),
    refetchInterval: (q) => (q.state.data?.data.some((w) => w.checking) ? CHECK_POLL_MS : false),
  });

/** A watch's writes show in the list and in the audit log, which names the folders. */
function useWatchWrite<A, R>(fn: (a: A) => Promise<R>) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: fn, onSuccess: () => Promise.all(['files', 'logs'].map((k) => qc.invalidateQueries({ queryKey: [k] }))) });
}

export const useCreateWatch = () => useWatchWrite((body: WatchInput) => sdk((ops) => ops.raw.files.watches_create_watch({ body })));
export const useChangeWatch = () =>
  useWatchWrite(({ id, name, values, names }: { id: string; name?: string; values?: WatchInput['values']; names?: WatchInput['names'] }) =>
    sdk((ops) => ops.raw.files.watches_change_watch({ path: { watch_id: id }, body: { name, values, names } })),
  );
/** Check now; a check already running answers 409 `already_checking`, which the caller words. */
export const useCheckWatch = () => useWatchWrite((id: string) => sdk((ops) => ops.raw.files.watches_check_watch({ path: { watch_id: id } })));
export const useDeleteWatch = () => useWatchWrite((id: string) => sdk((ops) => ops.raw.files.watches_delete_watch({ path: { watch_id: id } })));
