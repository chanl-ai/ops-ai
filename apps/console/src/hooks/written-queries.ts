'use client';

/** Reads and writes of written items (lib/api/written-contract.ts), and the saver of an open document. */
import * as React from 'react';
import type { Editor } from '@tiptap/core';
import type { EditorState } from '@tiptap/pm/state';
import { keepPreviousData, useMutation, useQueryClient } from '@tanstack/react-query';
import { nanoid } from 'nanoid';
import { toast } from 'sonner';

import { api, writtenCallMocked, writtenCallOn } from '@/lib/api';
import type { ListParams } from '@/lib/types/query';
import type { BrandSave, ComposedDocument, ComposeRequest, ExportFormat, PageZones, ReplyWrite, SaveAsRequest, TemplateChange, ThemeChange, WrittenItem, WrittenKind, WrittenRecord, Zone } from '@/lib/types/written';
import type { ZoneName } from '@/lib/written/zones';
import { DocumentSaver, type SaverState } from '@/lib/written/saver';
import { keepSaid } from '@/lib/written/keep-said';
import { afterSaving, holdOpen } from '@/lib/written/open-savers';
import { withChanges } from '@/lib/written/whole';

import { usePagedQuery } from './paged-query';
import { teamKey, useTeamQuery } from './team-query';

const WRITTEN = ['written'] as const;
/** How often an open document asks what changed, and how often it is read whole where that cannot be asked. */
const CHANGES_EVERY_MS = 15_000;
const WHOLE_EVERY_MS = 8_000;

export const useWrittenList = (kind: WrittenKind, params: ListParams, enabled = true) =>
  usePagedQuery({ queryKey: [...WRITTEN, 'list', kind, params], queryFn: () => api.written.list(kind, params), enabled });

/** What the replies of a chat changed. Nothing is asked where the route is not there to answer (lib/api/written-contract.ts). */
export const useReplyChanges = (writes: ReplyWrite[]) =>
  // A new reply changes what is asked; the cards already drawn stay while it is.
  useTeamQuery({ queryKey: [...WRITTEN, 'replies', writes], queryFn: () => api.written.replyChanges(writes), enabled: writes.length > 0 && writtenCallOn('replyChanges'), placeholderData: keepPreviousData });

/** The old and new words of one reply's change, read when the card is opened and again after each save. */
export const useTurnChanges = (id: string, turnId: string, enabled: boolean) =>
  useTeamQuery({ queryKey: [...WRITTEN, 'turn', id, turnId], queryFn: () => api.written.turnChanges(id, turnId), enabled: enabled && writtenCallOn('turnChanges'), staleTime: 0 });

/**
 * An open item, asked again while it is open and visible, and on focus, so another person's change appears. Once read,
 * only what changed since is asked for (the `changes` switch in lib/api/written-contract.ts). Never kept for a later
 * visit. `seen` is the newest revision heard of elsewhere on the page: an older copy is asked about at once.
 */
export function useWrittenItem(id: string, seen = 0, enabled = true) {
  const qc = useQueryClient();
  const newest = async () => {
    const held = writtenCallOn('changes') ? qc.getQueryData<WrittenRecord>(teamKey([...WRITTEN, 'item', id])) : undefined;
    if (!held) return api.written.get(id);
    return withChanges(held, await api.written.changes(id, held.revision)) ?? api.written.get(id);
  };
  const query = useTeamQuery({ queryKey: [...WRITTEN, 'item', id], queryFn: newest, enabled, refetchInterval: writtenCallOn('changes') ? CHANGES_EVERY_MS : WHOLE_EVERY_MS, refetchOnWindowFocus: 'always', gcTime: 0, staleTime: 0 });
  const { refetch } = query;
  const have = query.data?.revision;
  const asked = React.useRef(0);
  React.useEffect(() => {
    if (have === undefined || seen <= have || seen <= asked.current) return;
    asked.current = seen;
    void refetch();
  }, [seen, have, refetch]);
  return query;
}

export function useCreateWritten() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ key, ...input }: { kind: WrittenKind; title: string; /** The document a deck is made from. */ fieldsFrom?: string; key: string }) => api.written.create(input, key),
    onSuccess: () => qc.invalidateQueries({ queryKey: [...WRITTEN, 'list'] }),
  });
}

/** The team's templates by name, as far as one page of the dialog shows them. */
export const useTemplates = (search: string, enabled: boolean) =>
  usePagedQuery({ queryKey: [...WRITTEN, 'templates', search], queryFn: () => api.written.listTemplates({ page: 1, pageSize: 24, search: search || undefined }), enabled: enabled && writtenCallOn('listTemplates') });

/** One template with its pages, as the list offered it. */
export const useTemplate = (chosen: { id: string; version: number } | null) =>
  useTeamQuery({ queryKey: [...WRITTEN, 'template', chosen?.id, chosen?.version], queryFn: () => api.written.template(chosen!.id, chosen!.version), enabled: chosen !== null && writtenCallOn('template'), retry: false });

/**
 * Makes a document from a template and answers its id. The composed body and its key are held while the title, the
 * template and the ticks stay the same, so pressing again after a lost answer sends the same two and opens the one
 * document.
 */
export function useCreateFromTemplate() {
  const qc = useQueryClient();
  const attempt = React.useRef<{ of: string; key: string; body?: ComposedDocument }>({ of: '', key: '' });
  const make = useMutation({
    mutationFn: async ({ id, ...request }: ComposeRequest & { id: string }) => {
      const of = JSON.stringify([id, request.title, request.options]);
      if (attempt.current.of !== of) attempt.current = { of, key: nanoid() };
      const one = attempt.current;
      try {
        one.body ??= await api.written.composeTemplate(id, request);
        return (await api.written.create(one.body, one.key)).id;
      } catch (e) {
        const { code, details } = e as { code?: string; details?: { documentId?: string; deleted?: boolean } };
        // What was made and then deleted cannot be opened, so the next press makes another.
        if (details?.deleted) attempt.current = { of: '', key: '' };
        else if (details?.documentId) return details.documentId;
        if (code === 'template_changed' || code === 'not_found') {
          attempt.current = { of: '', key: '' };
          void qc.invalidateQueries({ queryKey: [...WRITTEN, 'templates'] });
          void qc.invalidateQueries({ queryKey: [...WRITTEN, 'template'] });
        }
        throw e;
      }
    },
    onSuccess: () => qc.invalidateQueries({ queryKey: [...WRITTEN, 'list'] }),
  });
  return make;
}

/** Saves a document as a template of the team. */
export function useSaveAsTemplate(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (request: SaveAsRequest) => api.written.saveAsTemplate(id, request),
    onSuccess: () => qc.invalidateQueries({ queryKey: [...WRITTEN, 'templates'] }),
  });
}

/** Renames a template. The list is read again before it answers, and after a refusal, which may mean it is out of date. */
export function useChangeTemplate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, ...request }: TemplateChange & { id: string }) => api.written.changeTemplate(id, request),
    onSettled: () => qc.invalidateQueries({ queryKey: [...WRITTEN, 'templates'] }),
  });
}

export function useDeleteTemplate() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ id, version }: { id: string; version: number }) => api.written.deleteTemplate(id, version),
    onSettled: () => qc.invalidateQueries({ queryKey: [...WRITTEN, 'templates'] }),
  });
}

/** Reads the whole item again after a save whose answer does not carry it. */
function useReadAgain(id: string) {
  const qc = useQueryClient();
  return async () => {
    const item = await api.written.get(id);
    qc.setQueryData(teamKey([...WRITTEN, 'item', id]), item);
    return item;
  };
}

/**
 * Gives a fact its value. `seen` is the revision the person was looking at, so a value written since is not written
 * over. The whole item is read after: it alone carries the facts.
 */
export function useSetFact(id: string) {
  const [sittingId] = React.useState(() => nanoid());
  const read = useReadAgain(id);
  const set = useMutation({
    mutationFn: async ({ name, value, label, seen }: { name: string; value: string; /** Given when the fact is new. */ label?: string; seen: number }) => {
      await api.written.edit(id, { baseRevision: seen, ops: [{ op: 'setField', name, value, ...(label ? { label } : {}) }], sittingId });
      return read();
    },
  });
  // Several values as one save, so they are one version.
  const many = useMutation({
    mutationFn: async ({ values, seen }: { values: { name: string; value: string }[]; seen: number }) => {
      await api.written.edit(id, { baseRevision: seen, ops: values.map(({ name, value }) => ({ op: 'setField' as const, name, value })), sittingId });
      return read();
    },
  });
  return { set: set.mutateAsync, setMany: many.mutateAsync, saving: set.isPending || many.isPending, read };
}

/** Sets the document's look, or takes it away with `null`, and reads the item again as `useSetFact` does. */
export function useSetTheme(id: string) {
  const qc = useQueryClient();
  const [sittingId] = React.useState(() => nanoid());
  const read = useReadAgain(id);
  const set = useMutation({
    mutationFn: async ({ theme, seen }: { theme: ThemeChange | null; seen: number }) => {
      await api.written.edit(id, { baseRevision: seen, ops: [{ op: 'setTheme', theme }], sittingId });
      // A card on the shelf is drawn with the look.
      void qc.invalidateQueries({ queryKey: [...WRITTEN, 'list'] });
      return read();
    },
  });
  return { set: set.mutateAsync, saving: set.isPending, read };
}

/** Whether a control that makes this call is drawn at all, and whether its answer is sample data (`answer` is a chat send). */
export { writtenCallMocked as isMocked, writtenCallOn as isOffered };
export const isDeleted = (error: unknown) => (error as { code?: string } | null)?.code === 'item_deleted';

export const useVersions = (id: string, params: ListParams, enabled: boolean) =>
  usePagedQuery({ queryKey: [...WRITTEN, 'versions', id, params], queryFn: () => api.written.versions(id, params), enabled: enabled && writtenCallOn('versions'), staleTime: 0 });

export const useVersion = (id: string, version: number | null) =>
  useTeamQuery({ queryKey: [...WRITTEN, 'version', id, version], queryFn: () => api.written.version(id, version!), enabled: version !== null && writtenCallOn('version') });

export const useDeletedList = (kind: WrittenKind, params: ListParams, enabled = true) =>
  usePagedQuery({ queryKey: [...WRITTEN, 'deleted', kind, params], queryFn: () => api.written.listDeleted(kind, params), enabled: enabled && writtenCallOn('listDeleted') });

/** A write that changes what lists and versions say, so everything written is read again. */
function useChange<T, R>(call: 'restore' | 'remove' | 'undelete' | 'undo' | 'redo',mutationFn: (input: T) => Promise<R>, done?: (input: T) => void) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn,
    onSuccess: (_answer: R, input: T) => {
      done?.(input);
      if (writtenCallMocked(call)) toast('Mocked. Nothing saved.');
      return qc.invalidateQueries({ queryKey: WRITTEN });
    },
    // A refusal means what is on screen may be old, such as a reply's card after words were typed since.
    onError: () => qc.invalidateQueries({ queryKey: WRITTEN }),
  });
}

export const useRestore = (id: string) => useChange('restore', (input: { version: number; baseRevision: number }) => api.written.restore(id, input));
export const useRemove = () => useChange('remove', (id: string) => api.written.remove(id));
/** The notice that a document was deleted, which offers to take it back. */
export const deletedNotice = (id: string) => `written-deleted-${id}`;
// Every way of bringing one back goes through here, so its notice never offers what is already done.
export const useUndelete = () => useChange('undelete', (id: string) => api.written.undelete(id), (id) => toast.dismiss(deletedNotice(id)));

export const useBrand = (enabled: boolean) => useTeamQuery({ queryKey: [...WRITTEN, 'brand'], queryFn: () => api.written.brand(), enabled: enabled && writtenCallOn('brand') });

export function useSaveBrand() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (input: BrandSave) => api.written.saveBrand(input),
    onSuccess: (saved) => {
      if (writtenCallMocked('saveBrand')) toast('Mocked. Nothing saved.');
      qc.setQueryData(teamKey([...WRITTEN, 'brand']), saved);
    },
  });
}

/**
 * Undo of what a reply changed, or putting it back. What was typed in the open document is stored first. The newest
 * revision is read after that: a reply's line does not say which revision it left.
 */
const useTurn = (call: 'undo' | 'redo') =>
  useChange(call, ({ documentId, turnId }: { documentId: string; turnId: string }) => afterSaving(documentId, async () => api.written[call](documentId, turnId, (await api.written.get(documentId)).revision)));
export const useUndo = () => useTurn('undo');
export const useRedo = () => useTurn('redo');

/** The formats of a document and the files made of it, asked at each press of Download. */
export const useAskExports = (id: string) => useMutation({ mutationFn: () => api.written.listExports(id) });

/** One file being made, asked again until it is done. Give null when no notice is open, and nothing is asked. */
export const useExportJob = (id: string, exportId: string | null) =>
  useTeamQuery({
    queryKey: [...WRITTEN, 'export', id, exportId],
    queryFn: () => api.written.getExport(id, exportId!),
    enabled: exportId !== null && writtenCallOn('getExport'),
    staleTime: 0,
    refetchInterval: (query) => (query.state.data?.status === 'preparing' || query.state.data?.status === 'checking' ? 1_500 : false),
  });

export function useStartExport(id: string) {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ format, key }: { format: ExportFormat; key: string }) => api.written.startExport(id, format, key),
    // The notice says how far it is at once, without waiting for the first question.
    onSuccess: (job) => qc.setQueryData(teamKey([...WRITTEN, 'export', id, job.exportId]), job),
  });
}
export function useCancelExport(id: string) {
  const qc = useQueryClient();
  return useMutation({ mutationFn: (exportId: string) => api.written.cancelExport(id, exportId), onSuccess: () => qc.invalidateQueries({ queryKey: [...WRITTEN, 'export', id] }) });
}
export const useExportFile = (id: string) => useMutation({ mutationFn: (exportId: string) => api.written.exportFile(id, exportId) });

/**
 * Saves what is typed in `editor` and brings newer versions in. `opened` is the item the editor was filled with;
 * `latest` is the last one read. Changes are also sent when the page is hidden or left.
 */
export function useDocumentSaver(editor: Editor | null, opened: WrittenItem, latest: WrittenItem | undefined) {
  const qc = useQueryClient();
  const [state, setState] = React.useState<SaverState>({ status: 'saved', detail: null, version: opened.version, mayEdit: opened.mayEdit, conflicts: [], refused: [], full: false, page: null, pageClash: false });
  const saver = React.useRef<DocumentSaver | null>(null);

  React.useEffect(() => {
    if (!editor) return;
    // The last save goes on after the editor is gone, against the text it held.
    let left: EditorState | null = null;
    const one = new DocumentSaver({
      item: opened,
      sittingId: nanoid(),
      page: {
        get state() {
          return left ?? editor.state;
        },
        dispatch(tr) {
          if (left) left = left.apply(tr);
          else editor.view.dispatch(tr);
        },
      },
      send: (request) => api.written.edit(opened.id, request),
      read: () => api.written.get(opened.id),
      onState: setState,
      onNotice: (text) => toast(text),
      // Never the revision: without its parts, the next "what changed since" would skip them.
      onSaid: (said) => keepSaid(qc, teamKey([...WRITTEN, 'item', opened.id]), said),
    });
    saver.current = one;
    const release = holdOpen(opened.id, () => one.flush());
    const edited = () => one.edited();
    const hidden = () => {
      if (document.visibilityState === 'hidden') void one.flush();
    };
    editor.on('update', edited);
    document.addEventListener('visibilitychange', hidden);
    return () => {
      editor.off('update', edited);
      document.removeEventListener('visibilitychange', hidden);
      left = editor.state;
      release();
      // A page left in code goes without the leave check, so what is still unsaved is sent here.
      void one.flush().then(() => qc.invalidateQueries({ queryKey: [...WRITTEN, 'list'] }));
      one.close();
    };
  }, [editor, opened, qc]);

  React.useEffect(() => {
    if (!latest) return;
    const take = () => saver.current?.receive(latest);
    // A change to the page would break off a character being composed (Japanese, accents), so it waits for its end.
    if (!editor?.view.composing) return void take();
    const dom = editor.view.dom;
    const ended = () => setTimeout(take);
    dom.addEventListener('compositionend', ended, { once: true });
    return () => dom.removeEventListener('compositionend', ended);
  }, [editor, latest]);

  return {
    state,
    save: React.useCallback(async () => (await saver.current?.flush()) ?? true, []),
    choose: React.useCallback((key: string, which: 'mine' | 'theirs') => saver.current?.choose(key, which), []),
    setPage: React.useCallback((change: Partial<PageZones>, shown?: Partial<PageZones>) => saver.current?.setPage(change, shown), []),
    choosePage: React.useCallback((which: 'mine' | 'theirs') => saver.current?.choosePage(which), []),
    putBackZone: React.useCallback((name: ZoneName, before: Zone) => saver.current?.putBackZone(name, before), []),
    /** The stored part a block on the page is: its key until the save that placed it answers with an id. */
    idOf: React.useCallback((key: string) => saver.current?.idOf(key) ?? key, []),
  };
}
