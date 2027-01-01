/** Written items on files-service (`/v1/files/written`) and their downloads: the one place the console names these routes. */
import type { OpsAI } from '@chanl-ai/ops-ai';

import type { EditReply, ReplyChange } from '@/lib/types/written';
import { turnGroups } from '@/lib/written/in-chat';

import { ApiError } from './contract';
import { createTransport } from './http';
import { fetchWithIdentity } from './request-identity';
import type { WrittenApi } from './written-contract';

const base = '/files/written';
const at = (id: string) => `${base}/${encodeURIComponent(id)}`;
const v1 = (url: string) => `${url.replace(/\/+$/, '').replace(/\/v1$/, '')}/v1`;

const refuse = async (): Promise<never> => {
  throw new ApiError('Documents are kept by the files service, and this console is not connected to one.', 503);
};

/** Beside real services with no files service, documents say they are not connected rather than show sample ones. */
export function createNoWritten(): WrittenApi {
  return { list: refuse, get: refuse, changes: refuse, create: refuse, listTemplates: refuse, template: refuse, composeTemplate: refuse, saveAsTemplate: refuse, changeTemplate: refuse, deleteTemplate: refuse, edit: refuse, replyChanges: refuse, turnChanges: refuse, undo: refuse, redo: refuse,versions: refuse, version: refuse, restore: refuse, remove: refuse, undelete: refuse, listDeleted: refuse, brand: refuse, saveBrand: refuse, listExports: refuse, startExport: refuse, getExport: refuse, cancelExport: refuse, exportFile: refuse, layouts: refuse };
}

/** The jobs that make a file are documents-service's; the file's bytes are files-service's. */
function createExports(filesBase: string, documentsUrl: string | undefined): Pick<WrittenApi, 'listExports' | 'startExport' | 'getExport' | 'cancelExport' | 'exportFile' | 'layouts'> {
  if (!documentsUrl) return { listExports: refuse, startExport: refuse, getExport: refuse, cancelExport: refuse, exportFile: refuse, layouts: refuse };
  // Loaded on first use: the SDK client reads the service addresses from the module that builds this one.
  const documents = async <T>(call: (ops: OpsAI) => Promise<T>) => (await import('./ops-sdk')).sdk(call);
  const of = (id: string, exportId: string) => ({ path: { item_id: id, export_id: exportId } });
  return {
    layouts: async () => (await documents((ops) => ops.raw.documents.written_list_layouts({}))).data,
    listExports: (id) => documents((ops) => ops.raw.documents.written_list_exports({ path: { item_id: id } })),
    // The file's date is the day where the reader is. A zone the service does not know never fails the download.
    startExport: async (id, format, key) => {
      const start = (idempotencyKey: string, timeZone?: string) => documents((ops) => ops.raw.documents.written_start_export({ path: { item_id: id }, headers: { 'idempotency-key': idempotencyKey }, body: { format, timeZone } }));
      try {
        return await start(key, Intl.DateTimeFormat().resolvedOptions().timeZone);
      } catch (e) {
        if (e instanceof ApiError && e.status === 400 && `${e.message} ${JSON.stringify(e.details)}`.includes('timeZone')) return start(`${key}-no-zone`);
        throw e;
      }
    },
    getExport: (id, exportId) => documents((ops) => ops.raw.documents.written_get_export(of(id, exportId))),
    cancelExport: (id, exportId) => documents((ops) => ops.raw.documents.written_cancel_export(of(id, exportId))),
    exportFile: async (id, exportId) => {
      const res = await fetchWithIdentity(`${filesBase}${at(id)}/exports/${encodeURIComponent(exportId)}/content`);
      if (!res.ok) {
        const said = ((await res.json().catch(() => null)) as { error?: { message?: string } } | null)?.error?.message;
        throw new ApiError(said ?? `The download was refused (${res.status}).`, res.status);
      }
      // The header's UTF-8 form holds the name as it is written; the plain form replaces what is not ASCII.
      const header = res.headers.get('Content-Disposition') ?? '';
      const encoded = /filename\*=UTF-8''([^;]+)/i.exec(header)?.[1];
      return { url: URL.createObjectURL(await res.blob()), name: encoded ? decodeURIComponent(encoded) : /filename="([^"]+)"/.exec(header)?.[1] };
    },
  };
}

export function createWrittenHttp(url: string, documentsUrl?: string): WrittenApi {
  const filesBase = v1(url);
  const { get, send, qs } = createTransport(filesBase);
  return {
    list: (kind, params) => get(`${base}?${qs({ ...params, filters: { kind: [kind] } })}`),
    get: (id) => get(at(id)),
    changes: (id, since) => get(`${at(id)}/changes?since=${since}`),
    create: (input, key) => send('POST', base, input, { 'Idempotency-Key': key }),
    listTemplates: (params) => get(`${base}/templates?${qs(params)}`),
    template: (id, version) => get(`${base}/templates/${encodeURIComponent(id)}?version=${version}`),
    composeTemplate: (id, request) => send('POST', `${base}/templates/${encodeURIComponent(id)}/compose`, request),
    saveAsTemplate: (id, request) => send('POST', `${at(id)}/save-as-template`, request),
    changeTemplate: (id, request) => send('PATCH', `${base}/templates/${encodeURIComponent(id)}`, request),
    deleteTemplate: (id, version) => send('DELETE', `${base}/templates/${encodeURIComponent(id)}?version=${version}`),
    edit: (id, request) => send<EditReply>('POST', `${at(id)}/edits`, request),
    replyChanges: async (writes) => {
      const read = (ids: string[]) => get<{ turns: { turnId: string; items: Omit<ReplyChange, 'turnId'>[] }[] }>(`${base}/turns?${new URLSearchParams({ ids: ids.join(',') })}`);
      const answers = await Promise.all(turnGroups(writes).map(read));
      return answers.flatMap((a) => a.turns.flatMap((t) => t.items.map((item) => ({ ...item, turnId: t.turnId }))));
    },
    turnChanges: (id, turnId) => get(`${at(id)}/turns/${encodeURIComponent(turnId)}/changes`),
    undo: (id, turnId, baseRevision) => send('POST', `${at(id)}/turns/${encodeURIComponent(turnId)}/undo`, { baseRevision }),
    redo: (id, turnId, baseRevision) => send('POST', `${at(id)}/turns/${encodeURIComponent(turnId)}/redo`, { baseRevision }),
    versions: (id, params) => get(`${at(id)}/versions?${qs(params)}`),
    version: (id, version) => get(`${at(id)}?version=${version}`),
    restore: (id, input) => send('POST', `${at(id)}/restore`, input),
    remove: (id) => send('DELETE', at(id)),
    undelete: (id) => send('POST', `${at(id)}/undelete`, {}),
    listDeleted: (kind, params) => get(`${base}?${qs({ ...params, filters: { kind: [kind], deleted: ['true'] } })}`),
    brand: () => get(`${base}/brand`),
    saveBrand: (input) => send('PUT', `${base}/brand`, input),
    ...createExports(filesBase, documentsUrl),
  };
}
