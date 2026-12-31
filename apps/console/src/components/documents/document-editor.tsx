'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { EditorContent, useEditorState } from '@tiptap/react';
import { CircleAlert, Users } from 'lucide-react';
import { toast } from 'sonner';

import { DisabledReason } from '@/components/shared/disabled-reason';
import { SaveState } from '@/components/shared/save-state';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import type { MenuBridge } from '@/components/shared/rich-text-editor/extensions';
import { isOffered, useDocumentSaver, useSetTheme } from '@/hooks/written-queries';
import type { Piece, WrittenItem, Zone } from '@/lib/types/written';
import { zoneMarksOf } from '@/lib/written/fresh';
import { zoneFor, type Edge } from '@/lib/written/pages';
import { isEmptyZone, marginsOf, THIRDS, withPageNumber, type ZoneName } from '@/lib/written/zones';
import { picturesIn } from '@/lib/written/incoming';
import { fitZoneWidth, PICTURE_ONCE, pictureOf, withPicture, ZONE_PICTURE_MM } from '@/lib/written/zone-picture';
import { askAbout, type DocumentAsk } from '@/lib/written/ask';
import { insertBlock } from '@/lib/written/commands';
import { blockOf } from '@/lib/written/pieces';
import { themeVars } from '@/lib/written/theme';

import { AskBox, type Asking } from './ask-box';
import { BlockMenu } from './block-menu';
import { ChartDialog } from './chart-dialog';
import { NoteTools, useGoTo, useShowPart } from './to-fill-walk';
import { ConflictPanel } from './conflict-panel';
import type { Adding } from './document-actions';
import { FieldDialog } from './field-dialog';
import { InsertBar } from './insert-bar';
import { LinkDialog } from './link-dialog';
import { PictureDialog } from './picture-dialog';
import { SaveAsTemplate } from './save-as-template';
import { SelectionMenu } from './selection-menu';
import { ShowChange } from './show-change';
import { SlashMenu } from './slash-menu';
import { useDocumentEditor } from './use-document-editor';
import { factNotSaved } from '@/lib/written/fact-save';
import { showFacts } from '@/lib/written/fact-view';
import { usePictureUploads, type ZoneArrival } from './use-picture-uploads';
import { usePageSheets } from './use-page-sheets';
import { ZoneBand } from './zone-band';
import { useFillIn } from './use-fill-in';
import { ThemeDialog } from './theme-dialog';
import { useCover } from './use-cover';
import { useThemeChanged } from './use-theme-changed';
import { useZoneRemoved } from './use-zone-removed';
import { ZONE_TITLES, ZoneTyping, type ZoneBox } from './zone-typing';

const oncePerZone = (why = PICTURE_ONCE) => toast(why, { id: 'written-one-picture' });

/** An open document for whatever frame stands around it: the Library's page, or the pane beside a chat. */
export function useOpenedDocument(item: WrittenItem, { onAsk, busy = false, templateInBar }: { /** Sends an ask to the document's chat; absent where the person may not write in it. */ onAsk?: (ask: DocumentAsk) => void; /** Its chat is answering. */ busy?: boolean; /** Where the frame has no menu of its own, the bar's holds "Save template". */ templateInBar?: boolean } = {}) {
  // The text fills the editor once; every later version goes through the saver, which keeps the unsaved text.
  const [opened] = React.useState(item);
  const [linking, setLinking] = React.useState(false);
  const [theming, setTheming] = React.useState(false);
  const [templating, setTemplating] = React.useState(false);
  const themeSet = useSetTheme(opened.id);
  const themeChanged = useThemeChanged(themeSet, opened.id);
  const [adding, setAdding] = React.useState<Adding | null>(null);
  const [askOpen, setAskOpen] = React.useState(false);
  const slash = React.useRef<MenuBridge | null>(null);
  // A finger's long press selects words, so only a mouse or the keyboard opens the menu.
  const touch = React.useRef(false);
  const bar = React.useRef<HTMLDivElement>(null);
  const [mayEdit, setMayEdit] = React.useState(opened.mayEdit);
  // The uploads need the editor, which needs somewhere to hand the files to from the start.
  const takePictures = React.useRef<(files: File[], pos: number) => void>(() => {});
  // The fact being filled: its place in the text, or the control it was chosen from, and the revision it was seen at.
  const [factAt, setFactAt] = React.useState<{ pos?: number; from?: { name: string; anchor: HTMLElement }; seen: number } | null>(null);
  const editor = useDocumentEditor(opened, { mayEdit, slash, onFact: (pos) => setFactAt({ pos, seen: (item ?? opened).revision }),onPictures: (files, pos) => takePictures.current(files, pos),onAsk: onAsk && !busy ? () => setAskOpen(true) : undefined, onLink: () => setLinking(true), onToolbar: () => bar.current?.querySelector<HTMLElement>('button:not([disabled])')?.focus() });
  const { state, save, choose, setPage, choosePage, putBackZone, idOf } = useDocumentSaver(editor, opened, item);
  const zoneRemoved = useZoneRemoved(putBackZone);
  // The values behind each `{name}`, as last read.
  const cover = useCover(editor, item ?? opened);
  /** A dialog opened from a menu closes into the text, as the menu item it came from is gone by then. */
  const backToText = (e: Event) => {
    if (!editor) return;
    e.preventDefault();
    editor.view.focus();
  };
  const add = (what: Adding) => {
    if (what === 'cover') cover.add();
    else if (what === 'remove-cover') cover.remove();
    else if (what === 'remove-cover-picture') cover.setFile('pictureFileId', null);
    else if (what === 'remove-cover-logo') cover.setFile('logoFileId', null);
    else setAdding(what);
  };
  const filling = useFillIn(item ?? opened, save);
  const { facts, setFact } = filling;
  const factsSaid = JSON.stringify(facts);
  React.useEffect(() => {
    if (editor && !editor.isDestroyed) showFacts(editor.view, JSON.parse(factsSaid));
  }, [editor, factsSaid]);
  // A header's picture lands through the box open for it, and straight on the page once that box has closed.
  const zonePicture = React.useRef<ZoneArrival>(() => {});
  const { upload, uploadToZone, zonesWaiting, zonesAdding, uploading } =usePictureUploads(editor, (place, picture) => zonePicture.current(place, picture));
  const zoneBox = React.useRef<ZoneBox>(null);
  takePictures.current = upload;
  const factNode = factAt?.pos !== undefined && editor ? editor.state.doc.nodeAt(factAt.pos) : null;
  const factName = factAt?.from?.name ?? (factNode?.type.name === 'field' ? (factNode.attrs.name as string) : null);
  const factDom = factAt?.from?.anchor ?? (factName && editor ? (editor.view.nodeDOM(factAt!.pos!) as HTMLElement | null) : null);
  const closeFact = () => {
    setFactAt(null);
    if (factAt?.from) factAt.from.anchor.focus();
    else editor?.view.focus();
  };
  const addFact = async ({ name, label, value }: { name: string; label: string; value: string }) => {
    // What was just typed goes first, and the newest facts are read: one of this name is never written over.
    await save();
    try {
      const now = await setFact.read();
      if (now.fieldInfo?.[name]) return 'This document already has that fact. Choose it below.';
      await setFact.set({ name, label, value, seen: now.revision });
      return null;
    } catch (e) {
      const not = factNotSaved(e, name);
      return 'why' in not ? not.why : 'The document changed meanwhile. Choose Insert again.';
    }
  };
  const factBox = factAt && factName && factDom && filling.box({ name: factName, anchor: factDom, of: factAt, seen: factAt.seen, onClose: closeFact });
  React.useEffect(() => {
    setMayEdit(state.mayEdit);
  }, [state.mayEdit]);
  const toFill = (item ?? opened).toFill;
  const goTo = useGoTo(editor, toFill, idOf);
  const showPart = useShowPart(editor, idOf);
  const saveAsTemplate = isOffered('saveAsTemplate') && (item ?? opened).can?.saveAsTemplate.ok ? () => setTemplating(true) : undefined;
  const asking: Asking | undefined = onAsk && {
    busy,
    open: () => setAskOpen(true),
    send: async (request) => {
      if (!editor) return;
      // The agent reads the stored text, so what was just typed goes first.
      if (!(await save())) return void toast.error('Your last change is not saved yet', { description: 'Save it or settle it first, then ask.' });
      onAsk(askAbout(editor, opened.id, request));
    },
  };
  // The header or footer being typed in: which page's, and where it is drawn. What is typed goes to the saver at once.
  // The edge is held, not the zone: "Different first page" changes which zone the first page shows.
  const [zoneAt, setZoneAt] = React.useState<{ edge: Edge; page: number; pages: number; top: number; start: keyof Zone; opened: number } | null>(null);
  const [zoneEditor, setZoneEditor] = React.useState<Editor | null>(null);
  const typing = isOffered('setZones') && mayEdit;
  const changed = useEditorState({ editor, selector: ({ editor: e }) => (e ? zoneMarksOf(e.state) : undefined) }) ?? undefined;
  const pages = usePageSheets(editor, item, { version: state.version, savedAt: state.updatedAt, offered: isOffered('setZones'), typing, typed: state.page, changed });
  const zoneName = zoneAt && pages.zones ? zoneFor(zoneAt.edge, zoneAt.page, pages.zones.differentFirstPage) : null;
  const openZone = (drawn: HTMLElement, start: keyof Zone = 'left') => {
    const card = pages.card;
    if (!typing || !card) return;
    const top = (drawn.getBoundingClientRect().top - card.getBoundingClientRect().top) / pages.scale;
    setZoneAt((held) => ({ edge: drawn.dataset.edge as Edge, page: Number(drawn.dataset.page), pages: Number(drawn.dataset.pages), top, start, opened: (held?.opened ?? 0) + 1 }));
  };
  const closeZone = () => {
    setZoneAt(null);
    setZoneEditor(null);
  };
  const drawnZone = (e: { target: EventTarget }) => (typing ? (e.target as Element).closest<HTMLElement>('[data-zone]') : null);
  /** From the Add menu: a page number goes to the right of the footer, on a page that shows the usual one. */
  const openFromMenu = (what: 'header' | 'footer' | 'pageNumber') => {
    const edge: Edge = what === 'header' ? 'header' : 'footer';
    const zones = pages.zones;
    const usual = what === 'pageNumber' && zones?.differentFirstPage ? pages.card?.querySelector<HTMLElement>(`[data-edge="${edge}"][data-page="2"]`) : null;
    // A cover's first page shows no header or footer, so the one on the second is opened.
    const first = pages.card?.querySelector<HTMLElement>(`[data-edge="${edge}"][data-page="1"]`);
    const covered = first?.style.visibility === 'hidden' ? pages.card?.querySelector<HTMLElement>(`[data-edge="${edge}"][data-page="2"]`) : null;
    const drawn = usual ?? covered ?? first;
    if (!drawn || !zones) return;
    if (what === 'pageNumber') {
      const name = drawn.dataset.zone as ZoneName;
      setPage({ [name]: withPageNumber(zones[name]) });
    }
    drawn.scrollIntoView({ block: 'nearest' });
    openZone(drawn, what === 'pageNumber' ? 'right' : 'left');
  };
  zonePicture.current = ({ name, third }, { fileId, shape, alt }) => {
    const zone = pages.zones?.[name];
    if (!zone || !pages.pictureRoom) return;
    const picture = { fileId, alt, widthMm: fitZoneWidth(ZONE_PICTURE_MM.usual, { ...pages.pictureRoom, shape }) };
    const next = withPicture(zone, third, picture);
    // One may have been added elsewhere while this one uploaded.
    if (!next) return void oncePerZone();
    if (zoneBox.current?.name === name) zoneBox.current.insert(third, picture);
    else setPage({ [name]: next }, { [name]: zone });
  };
  /** Picture files pasted or dropped on a header or footer, typed in or not. */
  const takeZonePictures = (target: Element, x: number | undefined, data: DataTransfer) => {
    const drawn = typing ? target.closest<HTMLElement>('[data-zone]') : null;
    if (!drawn || !data.files.length || !pages.zones) return false;
    const files = picturesIn(data.files, data.getData('text/plain'));
    // Text with a picture of itself beside it is text.
    if (!files.length && data.getData('text/plain').trim()) return false;
    const name = drawn.dataset.zone as ZoneName;
    const at = target.closest<HTMLElement>('[data-third]')?.dataset.third as keyof Zone | undefined;
    const across = x === undefined ? 0 : Math.floor(((x - drawn.getBoundingClientRect().left) * THIRDS.length) / drawn.getBoundingClientRect().width);
    if (!files.length) toast('Only pictures can be added here.', { id: 'written-no-picture' });
    else if (pictureOf(pages.zones[name]) || zonesWaiting.includes(name)) oncePerZone();
    else {
      if (files.length > 1) oncePerZone('Only the first picture is added. A header or footer holds one.');
      const third = at ?? THIRDS[Math.max(0, Math.min(2, across))];
      // The cursor goes where the picture will, so one undo there takes it out again.
      if (zoneBox.current?.name === name) zoneBox.current.aim(third);
      uploadToZone(files[0], { name, third });
    }
    return true;
  };
  const typingZone = zoneAt && zoneName && pages.zones && (
    <ZoneTyping
      key={`${zoneName}-${zoneAt.opened}`}
      name={zoneName}
      edge={zoneAt.edge}
      page={zoneAt.page}
      pages={zoneAt.pages}
      zone={pages.zones[zoneName]}
      start={zoneAt.start}
      differentFirstPage={pages.zones.differentFirstPage}
      values={pages.values}
      images={pages.images}
      facts={facts}
      at={pages.paper && { paper: { ...pages.paper, ...marginsOf(pages.paper, zoneAt.page - 1) }, top: zoneAt.top }}
      onChange={(change, shown) => {
        setPage(change, shown);
        const typed = change[zoneName];
        if (typed && !isEmptyZone(typed)) zoneRemoved.typed(zoneName);
      }}
      onRemoved={(before) => zoneRemoved.removed(zoneName, ZONE_TITLES[zoneName], before, closeZone)}
      onClose={() => {
        const { edge, page } = zoneAt;
        closeZone();
        // Back to the one that was open, for a person on a keyboard.
        requestAnimationFrame(() => pages.card?.querySelector<HTMLElement>(`[data-edge="${edge}"][data-page="${page}"]`)?.focus({ preventScroll: true }));
      }}
      onEditor={setZoneEditor}
      box={zoneBox}
      room={pages.pictureRoom}
      adding={zonesAdding.includes(zoneName)}
    />
  );
  // Without sheets the header and footer stand at the top and foot of the page. A reader is shown only one that says something.
  const flat = (edge: Edge) => {
    if (pages.paper || !pages.zones || !isOffered('setZones')) return null;
    if (zoneAt?.edge === edge) return typingZone;
    const shown = zoneFor(edge, 1, pages.zones.differentFirstPage);
    return typing || !isEmptyZone(pages.zones[shown]) ? <ZoneBand edge={edge} setup={{ zones: pages.zones, values: pages.values, images: pages.images, facts, room: pages.pictureRoom, typing, changed }} /> : null;
  };
  const sheet = (
    <div ref={pages.ref} className="min-w-0">
      {/* A click on the empty part of the sheet starts typing at its end, as on a page of paper. */}
      {/* White paper in both themes, as the Word file is (globals.css, `.light-page`). */}
      <div
        ref={pages.cardRef}
        className="light-page relative isolate mx-auto flex min-h-[70vh] w-full max-w-4xl min-w-0 cursor-text flex-col rounded-lg border bg-(--doc-paper) font-(family-name:--doc-text-font) text-(--doc-text) shadow-sm has-data-paged:border-transparent has-data-paged:bg-transparent has-data-paged:shadow-none"
        style={{ ...themeVars((item ?? opened).theme), ...pages.style, ...cover.style }}
        data-look={(item ?? opened).theme ? '' : undefined}
        onClick={(e) => {
          const drawn = drawnZone(e);
          if (drawn) openZone(drawn);
        }}
        onKeyDown={(e) => {
          const drawn = e.key === 'Enter' || e.key === ' ' ? drawnZone(e) : null;
          if (drawn && drawn === e.target) (e.preventDefault(), openZone(drawn));
        }}
        onMouseDown={(e) => {
          // Pressing a header or footer opens it and leaves the text's cursor and selection as they were.
          if (drawnZone(e)) return void e.preventDefault();
          if (e.target === e.currentTarget && mayEdit) (e.preventDefault(), editor?.commands.focus('end'));
        }}
        // Ahead of the editors under it, which would put a header's picture into the text.
        onPasteCapture={(e) => takeZonePictures(e.target as Element, undefined, e.clipboardData) && (e.preventDefault(), e.stopPropagation())}
        onDropCapture={(e) => takeZonePictures(e.target as Element, e.clientX, e.dataTransfer) && (e.preventDefault(), e.stopPropagation())}
        onDragOver={(e) => drawnZone(e) && e.dataTransfer.types.includes('Files') && e.preventDefault()}
        data-asking={askOpen || undefined}
        data-testid="document"
      >
        {flat('header')}
        <EditorContent
          editor={editor}
          onPointerDown={(e) => {
            // Back in the text.
            if (zoneAt && !(e.target as Element).closest('[data-zone]')) closeZone();
            touch.current = e.pointerType === 'touch';
            if (touch.current) e.stopPropagation();
          }}
          // With Shift the browser's own menu opens, which holds its spelling suggestions.
          onContextMenu={(e) => (touch.current || e.shiftKey) && e.stopPropagation()}
        />
        {pages.paper ? typingZone : flat('footer')}
      </div>
      {editor && <ShowChange editor={editor} busy={busy} />}
      {pages.paper && (
        <p className="mt-2 text-center text-xs text-muted-foreground" data-testid="document-pages-note">
          Page breaks are close to Word’s, not identical.
        </p>
      )}
    </div>
  );
  // A picture still uploading is lost by leaving, as unsaved words are.
  const unsaved = state.status !== 'saved' || uploading;
  const failed = state.status === 'failed';
  const refused = state.refused.length > 0;
  return {
    version: state.version,
    unsaved,
    uploading,
    failed,
    save,
    /** Opens the box of a fact chosen away from the text, under the control it was chosen from. */
    fillFact: mayEdit ? (name: string, anchor: HTMLElement) => setFactAt({ from: { name, anchor }, seen: (item ?? opened).revision }) : undefined,
    /** How much is not filled in, and the form of it. Absent for a reader, and where nothing is left. */
    toFill: mayEdit && toFill?.count ? { count: toFill.count, open: filling.openForm } : undefined,
    /** Opens the dialog that saves it as a template. Absent where the person may not. */
    saveAsTemplate,
    // A full document takes no more, so leaving does not offer a save; a header or footer not yet stored still has one.
    canSave: mayEdit && !uploading && !state.conflicts.length && !state.pageClash && !(state.full && !state.page),
    status:
      mayEdit || unsaved ? (
        <SaveState compact status={state.status} detail={state.detail} retryStale={refused} onRetry={() => void save()} />
      ) : (
        <DisabledReason reason={item.can?.edit.reason ?? undefined}>
          <Badge variant="secondary" data-testid="document-view-only">View only</Badge>
        </DisabledReason>
      ),
    // Null where there is nothing to say, so a frame draws no empty strip.
    bar: !mayEdit && !failed && !refused && !state.conflicts.length && !state.pageClash ? null : (
      <>
        {editor && mayEdit && <InsertBar ref={bar} editor={editor} asking={asking} onAdd={add} onLink={() => setLinking(true)} zone={zoneAt ? zoneEditor : null} onPage={typing ? openFromMenu : undefined} onTheme={() => setTheming(true)} onTemplate={templateInBar ? saveAsTemplate : undefined} />}
        {state.pageClash && (
          <div className="border-b bg-card p-3">
            <Alert data-testid="document-page-conflict">
              <Users className="size-4" aria-hidden />
              <AlertTitle className="line-clamp-none">Someone else changed the header or footer too</AlertTitle>
              <AlertDescription className="flex w-full flex-col gap-3">
                <p>Yours is on the page and is not saved.</p>
                <div className="flex flex-wrap gap-2">
                  <Button type="button" size="sm" onClick={() => choosePage('mine')} data-testid="page-conflict-mine">
                    Keep mine
                  </Button>
                  <Button type="button" size="sm" variant="outline" onClick={() => (closeZone(), choosePage('theirs'))} data-testid="page-conflict-theirs">
                    Use theirs
                  </Button>
                </div>
              </AlertDescription>
            </Alert>
          </div>
        )}
        {(failed || refused) && (
          <div className="bg-card px-2 py-2">
            <Alert variant="destructive" data-testid="document-save-failed">
              <CircleAlert className="size-4" aria-hidden />
              <AlertDescription>{failed ? 'Your last change is only on this page.' : state.refused.length > 1 ? 'The marked parts are only on this page.' : 'The marked part is only on this page.'} {state.detail}</AlertDescription>
            </Alert>
          </div>
        )}
        {cover.light && mayEdit && (
          <p role="status" className="px-4 py-1 text-sm text-muted-foreground" data-testid="document-cover-light">
            The cover’s words are white, so they may be hard to read on this light picture.
          </p>
        )}
        {editor && <ConflictPanel editor={editor} conflicts={state.conflicts} onChoose={choose} />}
        {editor && mayEdit && (
          <>
            <LinkDialog editor={editor} open={linking} onOpenChange={setLinking} onCloseAutoFocus={backToText} />
            <ThemeDialog open={theming} onOpenChange={setTheming} onCloseAutoFocus={backToText} theme={item.theme} revision={item.revision} onSave={themeSet.set} onSaved={themeChanged} />
            <SaveAsTemplate item={opened} open={templating} onOpenChange={setTemplating} before={save} onShow={showPart} onCloseAutoFocus={backToText} />
            <ChartDialog open={adding === 'chart'} onOpenChange={(o) => !o && setAdding(null)} onCloseAutoFocus={backToText} chart={null} onSave={(data) => insertBlock(editor, blockOf({ kind: 'chart', ...data } as Piece))} />
            <PictureDialog open={adding === 'picture'} onOpenChange={(o) => !o && setAdding(null)} onCloseAutoFocus={backToText} picture={null} onSave={(attrs) => insertBlock(editor, { type: 'picture', attrs })} />
            <PictureDialog open={adding === 'cover-picture' || adding === 'cover-logo'} onOpenChange={(o) => !o && setAdding(null)} onCloseAutoFocus={backToText} picture={null} cover={adding === 'cover-logo' ? 'logo' : 'picture'} onSave={({ fileId }) => cover.setFile(adding === 'cover-logo' ? 'logoFileId' : 'pictureFileId', fileId)} />
            <FieldDialog editor={editor} open={adding === 'field'} onOpenChange={(o) => !o && setAdding(null)} onCloseAutoFocus={backToText} info={facts.info} onAdd={addFact} />
            <SlashMenu editor={editor} bridge={slash} asking={asking} onAdd={add} />
            <SelectionMenu editor={editor} onLink={() => setLinking(true)} asking={asking} />
            {factBox}
            <NoteTools editor={editor} toFill={toFill} idOf={idOf} />
            {filling.form(goTo)}
            {asking && <AskBox editor={editor} open={askOpen} onOpenChange={setAskOpen} onSend={asking.send} />}
          </>
        )}
      </>
    ),
    sheet:
      editor && mayEdit ? (
        <BlockMenu editor={editor} asking={asking} onAdd={add} onLink={() => setLinking(true)}>
          {sheet}
        </BlockMenu>
      ) : (
        sheet
      ),
  };
}
