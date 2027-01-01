'use client';

import * as React from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';

import { api } from '@/lib/api';
import type { ReadRequestInput } from '@/lib/types/files';
import { useTeamQuery } from './team-query';

export const ek = {
  byFile: (fileId: string) => ['extractions', 'file', fileId] as const,
  one: (id: string) => ['extractions', 'one', id] as const,
};

const running = (status: string | undefined) => status === 'queued' || status === 'running';

/** The file's extractions, newest first; polls while the newest is still running. */
export const useFileExtractions = (fileId: string) =>
  useTeamQuery({
    queryKey: ek.byFile(fileId),
    queryFn: () => api.files.extractions.byFile(fileId),
    refetchInterval: (q) => (running(q.state.data?.data[0]?.status) ? 1500 : false),
  });

/**
 * The file's layout for its Text tab: the cached one, or read now when there is none (a scanned page through OCR). The
 * read can take a minute on a long scan, so it is asked for once per visit and never retried on its own.
 */
export const useFileLayout = (fileId: string) => {
  const qc = useQueryClient();
  return useTeamQuery({
    queryKey: ['files', 'layout', fileId],
    queryFn: async () => {
      const kept = await api.files.layouts.get(fileId, { ocr: true });
      if (kept) return kept;
      const read = await api.files.layouts.read(fileId, { ocr: true });
      void qc.invalidateQueries({ queryKey: textReadKey(fileId) });
      return read;
    },
    enabled: !!fileId,
    staleTime: Infinity,
    retry: false,
  });
};

const textReadKey = (fileId: string) => ['files', 'text-read', fileId] as const;

/**
 * Whether the file's text was read (Full text records no read, only the layout it shows), from the first page of the
 * saved layout so the header never starts a read itself.
 */
export const useFileTextRead = (fileId: string) =>
  useTeamQuery({
    queryKey: textReadKey(fileId),
    queryFn: async () => (await api.files.layouts.get(fileId, { ocr: true, page: 1 })) !== null,
    enabled: !!fileId,
    staleTime: Infinity,
    retry: false,
  });

export interface ReadResult {
  runId: string;
  /** The run's status when the console stopped waiting: finished, waiting at a Human Task for a person, or `reading`
   * while the file is still being read. */
  status: string;
  outcome: string | null;
}

// A run parked on its own read (a long file read in the background) is not waiting for a person: it is said as
// `reading`, and the file's page shows the read's fields as soon as the read is done.
const onTheRead = (run: { status: string; waiting?: { payload?: Record<string, unknown> } | null }) =>
  run.status === 'waiting' && run.waiting?.payload?.kind === 'external';
const settled = (run: { status: string }) => ['succeeded', 'failed', 'cancelled', 'waiting'].includes(run.status);

/**
 * Reads the file: a read request on files-service raises the file's read event, which starts the system extract
 * workflow as the person; that run extracts, asks a person to check doubtful fields, and records Read as on the file.
 * Resolves once the run is finished or waiting for a person. One key per dialog opening, so a double click starts one.
 */
export function useStartExtraction() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ fileId, input, key }: { fileId: string; input: ReadRequestInput; key: string }): Promise<ReadResult> => {
      let req = await api.files.readRequests.start(fileId, input, key);
      for (let i = 0; !req.runId && req.status !== 'unhandled' && i < 60; i++) {
        await new Promise((r) => setTimeout(r, 500));
        // The request is looked up by the key the service gave it, which is not the idempotency key.
        req = await api.files.readRequests.get(fileId, req.key);
      }
      if (req.status === 'unhandled') throw new Error('No live workflow reads files in this workspace. Publish the Extract from file workflow, then try again.');
      if (!req.runId) throw new Error('The read was requested but its run has not started yet. Look for it under Runs in a moment.');
      let run = await api.engine.run(req.runId);
      for (let i = 0; !settled(run) && i < 240; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        run = await api.engine.run(req.runId);
      }
      return { runId: req.runId, status: onTheRead(run) ? 'reading' : run.status, outcome: run.outcome ?? null };
    },
    onSuccess: (_, { fileId }) =>
      Promise.all([qc.invalidateQueries({ queryKey: ek.byFile(fileId) }), qc.invalidateQueries({ queryKey: ['files'] })]),
  });
}

/**
 * The file's bytes as a link the viewer can frame. files-service sends downloads as attachments, so a frame pointed at
 * a signed storage link would save the file instead of showing it; such a link's bytes are fetched once and shown from
 * memory. Each signed link issued is audited, so this asks for one per page visit. `asLink` hands back the signed link itself,
 * for text, markdown and tables: they read it as a stream and stop at their cap, so a 50 MB log is not downloaded whole.
 */
export function useFilePreviewUrl(fileId: string, enabled: boolean, asLink = false) {
  // A side read: the preview says in its own place when the bytes cannot be had, and the page around it still works.
  const link = useTeamQuery({ queryKey: ['files', 'preview-link', fileId], queryFn: () => api.files.downloadUrl(fileId), enabled, staleTime: Infinity, gcTime: 0, retry: false, meta: { side: true } });
  // Kept with the file it was read for, so one taken off or swapped is never shown in its place.
  const [read, setState] = React.useState<{ of: string; url: string | null; error: string | null; missing: boolean }>({ of: '', url: null, error: null, missing: false });
  const state = enabled && read.of === fileId ? read : { url: null, error: null, missing: false };
  const signed = link.data?.url;
  React.useEffect(() => {
    if (!signed) return;
    let created: string | null = null;
    let live = true;
    // On the local backend the client already hands back a blob link to the bytes. That link is the cached query's, so
    // it is never revoked here: a remount (a resize across the phone breakpoint) reads it again from the cache.
    const bytes = signed.startsWith('blob:') || asLink
      ? Promise.resolve(signed)
      : fetch(signed)
          .then((r) => (r.ok ? r.blob() : Promise.reject(Object.assign(new Error('The file could not be read.'), { status: r.status }))))
          .then((b) => (created = URL.createObjectURL(b)));
    bytes.then((u) => live && setState({ of: fileId, url: u, error: null, missing: false })).catch((e: Error & { status?: number }) => live && setState({ of: fileId, url: null, error: e.message, missing: e.status === 404 }));
    return () => {
      live = false;
      if (created) URL.revokeObjectURL(created);
    };
  }, [signed, asLink, fileId]);
  // A file whose bytes are gone answers 404 when they are read (files-service app.py:714): from the link call on the local
  // backend, which reads them itself, and from the signed link's fetch on a storage-backed host. The viewer says so in its
  // own words, not as a failure to try again.
  const missing = state.missing || (link.error as { status?: number } | null)?.status === 404;
  return { url: state.url, missing, error: link.error ? (link.error as Error).message : state.error, loading: link.isLoading || (!!signed && !state.url && !state.error) };
}

/** Saves a person's values for a read's fields, one call per changed field, then reads the file's reads again. */
export function useCorrectFields(fileId: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ id, changes }: { id: string; changes: { key: string; value: unknown; record?: number }[] }) => {
      for (const c of changes) await api.files.extractions.correct(id, c.key, c.value, c.record);
    },
    onSuccess: () => {
      // A correction on the newest read re-saves the file's data through a workflow a few seconds later.
      setTimeout(() => void qc.invalidateQueries({ queryKey: ['files'] }), 4000);
      return qc.invalidateQueries({ queryKey: ek.byFile(fileId) });
    },
  });
}
