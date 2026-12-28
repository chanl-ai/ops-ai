'use client';

import * as React from 'react';
import { flushSync } from 'react-dom';
import { AlertCircle, CheckCircle2, ChevronRight, Copy, FolderUp, Loader2, Paperclip, RotateCcw, ShieldOff, ShieldX, Upload, X } from 'lucide-react';

import { fileIcon, notScanned } from '@/components/files/file-meta';
import { Button } from '@/components/ui/button';
import { Collapsible, CollapsibleContent, CollapsibleTrigger } from '@/components/ui/collapsible';
import { Progress } from '@/components/ui/progress';
import { type UploadItem, type UploadRefusal, useFileUpload } from '@/hooks/file-queries';
import { bytes, plural } from '@/lib/format';
import type { FilePurpose } from '@/lib/types/files';
import { cn } from '@/lib/utils';

export type { UploadItem } from '@/hooks/file-queries';

/**
 * The types and size a purpose accepts, in words. A purpose Settings → Storage sets no limit for takes any type up to the
 * service-wide size, which the console is not told.
 */
export function uploadRule(limit: { allowedTypes: string[]; maxSizeMb: number } | undefined, multiple = true) {
  if (!limit) return 'Any file type';
  return `${limit.allowedTypes.map((t) => t.toUpperCase()).join(', ')} · up to ${limit.maxSizeMb} MB${multiple ? ' each' : ''}`;
}

/** True when every item finished, passed the scan and has a file id to hand on. */
export const uploadsReady = (items: UploadItem[]) => items.length > 0 && items.every((i) => i.phase === 'ready' && !!i.fileId);
/** The message a form shows when it cannot continue yet, or undefined. */
export function uploadsBlocker(items: UploadItem[]): string | undefined {
  if (items.some((i) => i.phase === 'hashing' || i.phase === 'uploading')) return 'Wait for the upload to finish.';
  if (items.some((i) => i.phase === 'scanning')) return 'Wait for the malware scan to finish.';
  if (items.some((i) => i.phase === 'blocked')) return 'Remove the quarantined file to continue.';
  if (items.some((i) => i.phase === 'error')) return 'Remove or retry the file that failed.';
  return undefined;
}

/** Where a file lies in the folder it was chosen or dropped with, such as `Loans/2026/fees.pdf`; none for a file taken by itself. */
const droppedPaths = new WeakMap<File, string>();
const folderPath = (f: File) => f.webkitRelativePath || droppedPaths.get(f);
/** The same for one file each time its folder is chosen, until the file changes. */
const originOf = (f: File) => {
  const path = folderPath(f);
  return path && [path, f.size, f.lastModified].join('|');
};

/** The folders between the chosen one and the file, which tell two files of one name apart. */
const inside = (origin: string | undefined) => origin?.split('|')[0].split('/').slice(1, -1).join('/');

/** Hidden files a folder carries (.DS_Store, Thumbs.db, what a .git folder holds) are left out rather than listed as refused. */
const hidden = (f: File) => (folderPath(f) ?? f.name).split('/').some((part) => part.startsWith('.')) || f.name === 'Thumbs.db' || f.name === 'desktop.ini';

type Entry = { isFile: boolean; isDirectory: boolean; fullPath: string; file?: (ok: (f: File) => void, err: (e: unknown) => void) => void; createReader?: () => { readEntries: (ok: (es: Entry[]) => void, err: (e: unknown) => void) => void } };

async function walk(entry: Entry): Promise<File[]> {
  if (entry.isFile && entry.file) {
    const file = await new Promise<File>((ok, err) => entry.file!(ok, err));
    // `/fees.pdf` was dropped by itself; `/Loans/fees.pdf` came with its folder.
    const path = entry.fullPath.replace(/^\//, '');
    if (path.includes('/')) droppedPaths.set(file, path);
    return [file];
  }
  if (!entry.isDirectory || !entry.createReader) return [];
  const reader = entry.createReader();
  const out: File[] = [];
  // readEntries answers in batches (100 in Chrome) until it answers an empty one.
  for (;;) {
    const batch = await new Promise<Entry[]>((ok, err) => reader.readEntries(ok, err));
    if (!batch.length) break;
    for (const e of batch) out.push(...(await walk(e)));
  }
  return out;
}

/**
 * Every file a drop holds, with each dropped folder walked to the files inside it. `dataTransfer.files` lists a folder
 * as one empty entry, so folders are read through `webkitGetAsEntry`.
 */
export async function filesFromDrop(dt: DataTransfer): Promise<File[]> {
  const entries = Array.from(dt.items ?? [])
    .filter((i) => i.kind === 'file')
    .map((i) => (i as DataTransferItem & { webkitGetAsEntry?: () => Entry | null }).webkitGetAsEntry?.() ?? null);
  if (!entries.length || entries.some((e) => !e)) return Array.from(dt.files);
  const files = (await Promise.all(entries.map((e) => walk(e!)))).flat();
  return files.filter((f) => !hidden(f));
}

/**
 * How many files the caller can hold: `what` takes `max`, and `room` more fit beside those it has already, the
 * uploads listed here not counted. Without `max` the number is not read yet, or its read failed (`retry` reads it
 * again): a folder waits until it is known.
 */
export interface FileRoom {
  max?: number;
  retry?: () => void;
  /** The number is being read right now. */
  reading?: boolean;
  room: number;
  what: string;
  /** The `origin` of each folder file it has already; choosing that folder again takes none of them a second time. */
  origins: Set<string>;
}

/** The files of a folder that were not taken, and why; `room` is a file past what the caller can hold. */
interface LeftOut {
  kind: UploadRefusal['kind'] | 'room';
  error: string;
  origin: string;
  path: string;
}

/** "3 files left out: 2 not an accepted type, 1 over 10 MB"; one reason alone needs no number. */
function leftOutLine(left: LeftOut[], maxSizeMb = 0, holder = '') {
  const words: Record<LeftOut['kind'], string> = { type: 'not an accepted type', size: `over ${maxSizeMb} MB`, empty: 'empty', room: `more than ${holder} takes` };
  const kinds = (Object.keys(words) as LeftOut['kind'][]).map((kind) => ({ kind, files: left.filter((l) => l.kind === kind) })).filter((k) => k.files.length);
  return `${plural(left.length, 'file')} left out: ${kinds.map((k) => (kinds.length > 1 ? `${k.files.length} ${words[k.kind]}` : words[k.kind])).join(', ')}`;
}

/** True when a drag carries files, not text or a link dragged from the page. */
export const dragHasFiles = (e: React.DragEvent | DragEvent) => Array.from(e.dataTransfer?.types ?? []).includes('Files');

function StatusLine({ item }: { item: UploadItem }) {
  if (item.phase === 'hashing') return <span className="text-muted-foreground">Preparing…</span>;
  if (item.phase === 'uploading') return <span className="tabular-nums text-muted-foreground">Uploading · {Math.round(item.progress * 100)}%</span>;
  if (item.phase === 'scanning')
    return (
      <span className="inline-flex items-center gap-1 text-muted-foreground">
        <Loader2 className="size-3 animate-spin" /> Scanning for malware…
      </span>
    );
  if (item.phase === 'ready' && !item.deduplicated && item.scan && notScanned(item.scan))
    return (
      <span className="inline-flex items-center gap-1 text-muted-foreground">
        <ShieldOff className="size-3" /> Uploaded · not scanned
      </span>
    );
  if (item.phase === 'ready')
    return (
      <span className="inline-flex items-center gap-1 text-success-text">
        <CheckCircle2 className="size-3" /> {item.deduplicated ? 'Already stored in your team · reused' : item.scan ? 'Uploaded · scan clean' : 'Uploaded'}
      </span>
    );
  if (item.phase === 'blocked')
    return (
      <span className="inline-flex items-center gap-1 text-destructive-text">
        <ShieldX className="size-3" /> {item.error}
      </span>
    );
  return (
    <span className="inline-flex items-center gap-1 text-destructive-text">
      <AlertCircle className="size-3" /> {item.error}
    </span>
  );
}

/**
 * The one upload control in the console. Bytes go from the browser to object storage on a presigned link from
 * the Files API; callers receive file ids through `onChange` and pass those on, never the bytes. Limits come from
 * Settings → Storage. `onPick` hands over the chosen files for local preview (for example CSV rows) only.
 */
export function FileUpload({
  purpose,
  multiple = false,
  team,
  retentionClass,
  onChange,
  onPick,
  variant = 'dropzone',
  title,
  hint,
  disabled,
  id = 'file-upload',
  testId,
  types,
  upload,
  others = [],
  shown,
  folder = false,
  room,
  initialFiles,
  startWith,
}: {
  purpose: FilePurpose;
  multiple?: boolean;
  team?: string;
  retentionClass?: string;
  onChange: (items: UploadItem[]) => void;
  onPick?: (files: File[]) => void;
  /** `compact` is an Attach button with chips, for composers. */
  variant?: 'dropzone' | 'compact';
  title?: string;
  hint?: string;
  disabled?: boolean;
  id?: string;
  testId?: string;
  /** Narrows the purpose's allowed extensions for this control, e.g. `['md', 'zip']` for a skill import. */
  types?: string[];
  /** Sends each file somewhere other than Files in one request, as a dev page's mock does; yields its id. */
  upload?: (file: File) => Promise<{ fileId: string }>;
  /** Files attached another way (picked from Files), listed as rows beside the uploads so each file shows once. */
  others?: { key: string; name: string; status: string; onRemove: () => void }[];
  /** Which uploads to list; a caller that no longer holds a finished upload leaves it out. All by default. */
  shown?: (item: UploadItem) => boolean;
  /** Offers "Choose a folder" beside the drop zone; every supported file inside it is added (needs `multiple`). */
  folder?: boolean;
  /** Set where the caller holds only so many files: a folder adds its first ones by name that fit, and names the rest. */
  room?: FileRoom;
  /** Files already chosen elsewhere (dropped on the page), added once the purpose's limits have loaded. */
  initialFiles?: File[];
  /** Opens the file or folder chooser as soon as the control mounts, for a menu item that names one. */
  startWith?: 'files' | 'folder';
}) {
  const up = useFileUpload({ purpose, team, retentionClass, multiple, upload });
  const inputRef = React.useRef<HTMLInputElement>(null);
  const folderRef = React.useRef<HTMLInputElement>(null);
  const folderButton = React.useRef<HTMLButtonElement>(null);
  const zoneRef = React.useRef<HTMLDivElement>(null);
  const seeded = React.useRef(false);
  // A folder's files that are not taken are named in one line, so they never hold back the rest.
  const [leftOut, setLeftOut] = React.useState<LeftOut[]>([]);
  // What a chosen folder came to when it added nothing.
  const [folderNote, setFolderNote] = React.useState<string>();
  React.useEffect(() => {
    // Added after the limits load, so each file is checked against the purpose's types and size.
    if (seeded.current || up.limitsLoading || !initialFiles) return;
    seeded.current = true;
    pickRef.current(initialFiles);
  }, [initialFiles, up.limitsLoading]);
  React.useEffect(() => {
    if (startWith === 'folder') folderRef.current?.click();
    else if (startWith === 'files') inputRef.current?.click();
    // Once, on mount: the menu click that opened this control is the gesture the chooser needs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const counting = !!room && (room.max === undefined || up.limitsLoading);
  // What was dropped with a folder before the caller's number is known, taken up once it is.
  const waiting = React.useRef<File[]>([]);
  const triedAgain = React.useRef(false);
  React.useEffect(() => {
    if (counting) return;
    // Try again goes away with its line, so the button it opened takes the focus.
    if (triedAgain.current) folderButton.current?.focus();
    triedAgain.current = false;
    if (!waiting.current.length) return;
    const files = waiting.current;
    waiting.current = [];
    pickRef.current(files);
  }, [counting]);
  const onChangeRef = React.useRef(onChange);
  onChangeRef.current = onChange;
  React.useEffect(() => {
    onChangeRef.current(up.items);
  }, [up.items]);

  const allowed = up.limit ? (types ? up.limit.allowedTypes.filter((t) => types.includes(t)) : up.limit.allowedTypes) : undefined;
  const accept = allowed?.map((t) => `.${t}`).join(',');
  const rule = up.limitsLoading ? 'Loading limits…' : uploadRule(up.limit && allowed ? { allowedTypes: allowed, maxSizeMb: up.limit.maxSizeMb } : undefined, multiple);
  const pick = (list: FileList | File[] | null) => {
    const files = Array.from(list ?? []).filter((f) => !hidden(f));
    // One file has no folder to speak of, so only a control that takes many sorts a folder's files.
    if (!multiple) {
      if (!files.length) return;
      onPick?.(files);
      up.add(files);
      return;
    }
    if (counting && files.some((f) => originOf(f))) {
      const known = new Set(waiting.current.map(originOf));
      waiting.current.push(...files.filter((f) => !originOf(f) || !known.has(originOf(f))));
      setFolderNote(`This folder’s files are added as soon as it is known how many files ${room.what} takes.`);
      return;
    }
    const refused: LeftOut[] = [];
    const found: File[] = [];
    let held = false;
    for (const f of files) {
      const origin = originOf(f);
      const refusal = origin ? up.refusal(f) : undefined;
      const had = origin ? up.items.find((i) => i.origin === origin) : undefined;
      const attached = !!origin && !!room?.origins.has(origin);
      if (origin && refusal) refused.push({ ...refusal, origin, path: folderPath(f)!.split('/').slice(1).join('/') });
      else if (!had && !attached) found.push(f);
      else {
        held = true;
        // Choosing the folder again after a lost connection sends what did not arrive.
        if (had?.phase === 'error' && had.retryable) up.retry(had.key);
      }
    }
    // A chooser answers a folder's files in any order.
    const loose = found.filter((f) => !originOf(f));
    const inFolder = found.filter((f) => originOf(f)).sort((a, b) => folderPath(a)!.localeCompare(folderPath(b)!, undefined, { numeric: true }));
    const usable = loose.filter((f) => !up.refusal(f));
    // An upload that failed keeps its place while it can be tried again; one that can never be added takes none.
    const coming = up.items.filter((u) => u.phase !== 'blocked' && !(u.phase === 'error' && !u.retryable));
    const fits = room ? Math.max(0, room.room - coming.length - usable.length) : inFolder.length;
    const over = inFolder.slice(fits);
    const take = [...loose, ...inFolder.slice(0, fits)];
    refused.push(...over.map((f) => ({ kind: 'room' as const, error: `more than ${room!.what} takes`, origin: originOf(f)!, path: folderPath(f)!.split('/').slice(1).join('/') })));
    // The lines speak of the last folder; files picked by hand leave them, so the names can still be read.
    const spoken = files.length === 0 || files.some((f) => originOf(f));
    if (spoken) setLeftOut(refused);
    const tooMany = room && over.length ? `Found ${plural(inFolder.length, 'file')} to add, and ${room.what} takes ${room.max}. ${fits ? `The first ${fits} by name ${fits === 1 ? 'was' : 'were'} added.` : 'None was added.'}` : undefined;
    if (spoken) setFolderNote(tooMany ?? (take.length ? undefined : held ? 'Every file of this folder that can be added is already here.' : files.length ? 'This folder has no file that can be added here.' : 'This folder has no files in it.'));
    if (!take.length) return;
    onPick?.(take);
    up.add(take, originOf);
  };
  const pickRef = React.useRef(pick);
  pickRef.current = pick;
  React.useEffect(() => {
    // A browser answers an empty folder as it answers a closed chooser: `cancel` and no files. React has no prop for it.
    const el = folderRef.current;
    const nothing = () => setFolderNote('No folder was added. If you chose one, it has no files in it.');
    el?.addEventListener('cancel', nothing);
    return () => el?.removeEventListener('cancel', nothing);
  }, []);

  const input = (
    <input
      ref={inputRef}
      id={id}
      type="file"
      multiple={multiple}
      accept={accept}
      className="sr-only"
      tabIndex={-1}
      // Hidden behind the Attach button or the drop zone, but still in the accessibility tree, so it carries a name.
      aria-label={title ?? (multiple ? 'Choose files' : 'Choose a file')}
      disabled={disabled || up.limitsLoading}
      onChange={(e) => {
        pick(e.target.files);
        e.target.value = '';
      }}
    />
  );
  const folderInput = folder && multiple && (
    <input
      ref={folderRef}
      type="file"
      multiple
      className="sr-only"
      tabIndex={-1}
      aria-label="Choose a folder"
      data-testid={testId ? `${testId}-folder` : undefined}
      disabled={disabled || up.limitsLoading || counting}
      // A folder chooser: not in React's typings, so set on the element.
      {...({ webkitdirectory: '', directory: '' } as Record<string, string>)}
      onChange={(e) => {
        pick(e.target.files);
        e.target.value = '';
      }}
    />
  );

  const listed = shown ? up.items.filter(shown) : up.items;
  const settling = listed.some((i) => i.phase === 'hashing' || i.phase === 'uploading' || i.phase === 'scanning');
  const arrived = listed.filter((i) => i.phase === 'ready');
  const listRef = React.useRef<HTMLUListElement>(null);
  // The next file's button takes the focus, so a person can go on removing; the last one hands it to the chooser.
  const removeRow = (key: string, from: HTMLElement) => {
    const row = from.closest('li');
    const next = (row?.nextElementSibling ?? row?.previousElementSibling)?.querySelector<HTMLElement>('[aria-label^="Remove "]');
    (next ?? zoneRef.current?.querySelector<HTMLElement>('[role="button"], button'))?.focus();
    if (listed.length === 1) {
      setLeftOut([]);
      if (!waiting.current.length) setFolderNote(undefined);
    }
    up.remove(key);
  };
  const failed = listed.filter((i) => i.phase === 'error' && i.retryable);
  const rows = (listed.length > 0 || others.length > 0) && (
    <ul ref={listRef} tabIndex={-1} aria-label="Files to add" className={cn('max-h-80 divide-y overflow-y-auto rounded-md border', variant === 'compact' && 'max-h-none overflow-visible border-0 divide-y-0 flex flex-wrap gap-1.5')} data-testid={testId ? `${testId}-items` : undefined}>
      {listed.map((it) => {
        const Icon = fileIcon(it.name);
        if (variant === 'compact')
          return (
            <li key={it.key} className={cn('inline-flex max-w-full items-center gap-1 rounded-md border bg-muted/40 py-0.5 pr-1 pl-2 text-xs', (it.phase === 'error' || it.phase === 'blocked') && 'border-destructive/40 text-destructive-text')} data-phase={it.phase} title={it.error}>
              {it.phase === 'ready' ? <Paperclip className="size-3" /> : it.phase === 'error' || it.phase === 'blocked' ? <AlertCircle className="size-3" /> : <Loader2 className="size-3 animate-spin" />}
              <span className="max-w-40 truncate">{it.name}</span>
              {/* A composer has no room for a status line, so the chip itself says why a file was refused. */}
              {it.phase === 'error' || it.phase === 'blocked' ? <span className="max-w-72 break-words">{it.error}</span> : <span className="text-muted-foreground tabular-nums">{it.phase === 'uploading' ? `${Math.round(it.progress * 100)}%` : it.phase === 'scanning' ? 'scanning' : bytes(it.size)}</span>}
              {it.phase === 'error' && it.retryable && (
                <button type="button" onClick={() => up.retry(it.key)} className="rounded-sm p-0.5 hover:bg-foreground/10" aria-label={`Retry ${it.name}`}>
                  <RotateCcw className="size-3" />
                </button>
              )}
              <button type="button" onClick={() => up.remove(it.key)} className="rounded-sm p-0.5 hover:bg-foreground/10" aria-label={`Remove ${it.name}`}>
                <X className="size-3" />
              </button>
            </li>
          );
        return (
          <li key={it.key} className="flex items-center gap-3 px-3 py-2" data-phase={it.phase}>
            <Icon className="size-4 shrink-0 text-muted-foreground" />
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2 text-sm">
                <span className="truncate font-medium">{it.name}</span>
                {inside(it.origin) && <span className="min-w-6 flex-1 truncate text-xs text-muted-foreground">{inside(it.origin)}</span>}
                <span className="shrink-0 text-xs text-muted-foreground tabular-nums">{bytes(it.size)}</span>
              </div>
              <div className="text-xs">
                <StatusLine item={it} />
              </div>
              {it.phase === 'uploading' && <Progress value={it.progress * 100} className="mt-1 h-1" aria-label={`Uploading ${it.name}`} />}
            </div>
            {it.deduplicated && it.phase === 'ready' && <Copy className="size-3.5 shrink-0 text-muted-foreground" aria-label="Reused stored copy" />}
            {it.phase === 'error' && it.retryable && (
              <Button variant="ghost" size="sm" className="h-7" onClick={() => (listRef.current?.focus(), up.retry(it.key))}>
                <RotateCcw className="size-3.5" /> Retry
              </Button>
            )}
            <Button variant="ghost" size="icon" className="size-7" onClick={(e) => removeRow(it.key, e.currentTarget)} aria-label={`Remove ${[inside(it.origin), it.name].filter(Boolean).join('/')}`}>
              <X className="size-3.5" />
            </Button>
          </li>
        );
      })}
      {others.map((o) => {
        const Icon = fileIcon(o.name);
        return (
          <li key={o.key} className="flex items-center gap-3 px-3 py-2" data-phase="ready">
            <Icon className="size-4 shrink-0 text-muted-foreground" />
            <div className="min-w-0 flex-1">
              <div className="truncate text-sm font-medium">{o.name}</div>
              <div className="inline-flex items-center gap-1 text-xs text-success-text">
                <CheckCircle2 className="size-3" /> {o.status}
              </div>
            </div>
            <Button variant="ghost" size="icon" className="size-7" onClick={o.onRemove} aria-label={`Remove ${o.name}`}>
              <X className="size-3.5" />
            </Button>
          </li>
        );
      })}
    </ul>
  );

  if (variant === 'compact')
    return (
      <div className="flex min-w-0 flex-wrap items-center gap-1.5" data-testid={testId}>
        {input}
        <Button variant="ghost" size="sm" className="h-7 gap-1 px-2 text-xs" onClick={() => inputRef.current?.click()} disabled={disabled || up.limitsLoading} aria-label="Attach files" title={rule}>
          <Paperclip className="size-3.5" /> Attach
        </Button>
        {rows}
      </div>
    );

  // A control that holds one file gives way to that file's row once it is chosen; removing it brings the zone back.
  const full = !multiple && (listed.length > 0 || others.length > 0);
  return (
    <div ref={zoneRef} className="flex flex-col gap-2" data-testid={testId}>
      {input}
      {folderInput}
      {!full && (
        <DropZone
          title={title ?? (multiple ? 'Drop files here or choose files' : 'Drop a file here or choose one')}
          rule={rule}
          hint={hint}
          scanning={up.scanning}
          disabled={disabled}
          onChoose={() => inputRef.current?.click()}
          // Reading a dropped folder takes a while, so it is sorted by what the list holds then, not at the drop.
          onFiles={(files) => flushSync(() => pickRef.current(files))}
        />
      )}
      {folderInput && (
        <Button ref={folderButton} type="button" variant="outline" size="sm" className="self-start" onClick={() => folderRef.current?.click()} disabled={disabled || up.limitsLoading || counting}>
          <FolderUp className="size-4" /> Choose a folder
        </Button>
      )}
      {room && room.max === undefined && room.retry && (
        <div className="flex items-center justify-between gap-2 text-xs text-destructive-text" role="alert">
          How many files {room.what} takes could not be read, so a folder can’t be added yet.
          <Button type="button" variant="outline" size="sm" className="h-7" onClick={() => ((triedAgain.current = true), room.retry?.())} onBlur={() => (triedAgain.current = false)} data-testid={testId ? `${testId}-room-retry` : undefined}>
            <RotateCcw className={cn('size-3.5', room.reading && 'animate-spin')} /> {room.reading ? 'Trying again…' : 'Try again'}
          </Button>
        </div>
      )}
      {/* Always there, so a screen reader hears what a chosen folder came to and when its files are in. */}
      <div role="status" className="text-xs text-muted-foreground empty:-mt-2">
        {folderNote && <p data-testid={testId ? `${testId}-folder-note` : undefined}>{folderNote}</p>}
        {leftOut.length > 0 && <span className="sr-only">{leftOutLine(leftOut, up.limit?.maxSizeMb, room?.what)}</span>}
        {!settling && arrived.length > 0 && <span className="sr-only">{plural(arrived.length, 'file')} uploaded</span>}
        {failed.length === 1 && <span className="sr-only">{failed[0].name} did not upload</span>}
      </div>
      {leftOut.length > 0 && (
        <Collapsible className="text-xs text-muted-foreground" data-testid={testId ? `${testId}-left-out` : undefined}>
          <CollapsibleTrigger className="group flex items-center gap-1 rounded-sm text-left underline-offset-2 hover:underline focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none">
            <ChevronRight className="size-3 shrink-0 transition-transform group-data-[state=open]:rotate-90" />
            {leftOutLine(leftOut, up.limit?.maxSizeMb, room?.what)}
          </CollapsibleTrigger>
          <CollapsibleContent>
            <ul className="mt-1 max-h-40 space-y-1 overflow-y-auto rounded-md border px-3 py-2 focus-visible:ring-2 focus-visible:ring-ring focus-visible:outline-none" tabIndex={0} aria-label="Files left out">
              {leftOut.map((l) => (
                <li key={l.origin} className="break-words">
                  <span className="font-medium text-foreground">{l.path}</span> · {l.kind === 'type' ? 'not an accepted type' : l.error}
                </li>
              ))}
            </ul>
          </CollapsibleContent>
        </Collapsible>
      )}
      {failed.length > 1 && (
        <div className="flex items-center justify-between gap-2 text-xs text-destructive-text" role="alert">
          {plural(failed.length, 'file')} did not upload
          <Button type="button" variant="outline" size="sm" className="h-7" onClick={() => (listRef.current?.focus(), failed.forEach((i) => up.retry(i.key)))} data-testid={testId ? `${testId}-retry-all` : undefined}>
            <RotateCcw className="size-3.5" /> Retry {plural(failed.length, 'file')}
          </Button>
        </div>
      )}
      {rows}
    </div>
  );
}

/**
 * The dashed zone a person drops files or folders on, or clicks to choose them. FileUpload draws it over its own input;
 * a page that opens its upload dialog on a click or a drop draws it alone. A drop is handled here only, so a page-wide
 * drop target around it does not take the same files again.
 */
export function DropZone({ title, rule, hint, scanning, disabled, onChoose, onFiles, testId }: { title: string; rule: string; hint?: string; scanning?: boolean; disabled?: boolean; onChoose: () => void; onFiles: (files: File[]) => void; testId?: string }) {
  const [over, setOver] = React.useState(false);
  return (
    <div
      role="button"
      tabIndex={disabled ? -1 : 0}
      aria-disabled={disabled}
      aria-label={`${title}: ${rule}`}
      data-testid={testId}
      onClick={() => !disabled && onChoose()}
      onKeyDown={(e) => {
        if ((e.key === 'Enter' || e.key === ' ') && !disabled) {
          e.preventDefault();
          onChoose();
        }
      }}
      onDragOver={(e) => {
        e.preventDefault();
        if (!disabled) setOver(true);
      }}
      onDragLeave={() => setOver(false)}
      onDrop={(e) => {
        e.preventDefault();
        e.stopPropagation();
        setOver(false);
        if (!disabled) void filesFromDrop(e.dataTransfer).then(onFiles);
      }}
      className={cn(
        'flex cursor-pointer flex-col items-center gap-1.5 rounded-lg border border-dashed px-4 py-6 text-center transition-colors hover:bg-muted/40 focus-visible:ring-[3px] focus-visible:ring-ring/50 focus-visible:outline-none',
        over && 'border-primary bg-primary/5',
        disabled && 'cursor-not-allowed opacity-60',
      )}
    >
      <Upload className="size-5 text-muted-foreground" />
      <span className="text-sm font-medium">{title}</span>
      <span className="text-xs text-muted-foreground">{rule}</span>
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
      {scanning && <span className="text-xs text-muted-foreground">Each file is scanned for malware before anyone can open it.</span>}
    </div>
  );
}
