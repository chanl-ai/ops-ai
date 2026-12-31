'use client';

/**
 * Typing in a header or footer where it prints: three thirds laid out as the drawn one, over it, and one thin strip
 * toward the page. Without sheets (a narrow screen) the same stands in the flow of the page.
 */
import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { EditorContent, useEditor } from '@tiptap/react';
import { ChevronDown, Plus, Trash2 } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { Checkbox } from '@/components/ui/checkbox';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Label } from '@/components/ui/label';
import type { PageZones, Zone, ZoneField } from '@/lib/types/written';
import type { Facts } from '@/lib/written/facts';
import { bandClass, bandStyle, picturedBand, printedAs, readsAs, rowClass, RULE_CLASS, type Edge, type PageSetup } from '@/lib/written/pages';
import { mostZoneWidth, picturePlace } from '@/lib/written/zone-picture';
import { zoneContent, zoneExtensions, zoneLines } from '@/lib/written/zone-text';
import { emptyZone, FIELD_NAMES, isEmptyZone, sameZone, THIRDS, type Paper, type ZoneName } from '@/lib/written/zones';
import { cn } from '@/lib/utils';

import { PictureDialog } from './picture-dialog';
import { ZoneRoom, ZoneSide, zonePictureView, type PictureRoom } from './zone-picture-view';

export const ZONE_TITLES: Record<ZoneName, string> = { header: 'Header', footer: 'Footer', firstHeader: 'First page header', firstFooter: 'First page footer' };
const ALIGN = { left: 'text-left', center: 'text-center', right: 'text-right' } as const;
const HINTS = { left: 'Left', center: 'Middle', right: 'Right' } as const;

type Third = keyof Zone;

function ThirdText({ row, third, zone, name, images, shown, facts, focused, readOnly, onChange, onFocus, onReady }: { row: string; third: Third; zone: Zone; name: ZoneName; images: Record<string, string>; shown: (field: ZoneField) => string; facts: Facts;focused: boolean; readOnly: boolean;onChange: (third: Third, lines: Zone['left']) => void; onFocus: (editor: Editor) => void; onReady: (third: Third, editor: Editor) => void }) {
  const [extensions] = React.useState(() => zoneExtensions(zonePictureView));
  const [content] = React.useState(() => zoneContent(zone[third], images, shown, facts));
  const latest = React.useRef({ onChange, onFocus });
  latest.current = { onChange, onFocus };
  const editor = useEditor({
    immediatelyRender: false,
    shouldRerenderOnTransaction: false,
    extensions,
    content,
    autofocus: focused ? 'end' : false,
    editable: !readOnly,
    editorProps: { attributes: { role: 'textbox', 'aria-multiline': 'true', 'aria-label': `${ZONE_TITLES[name]}, ${HINTS[third].toLowerCase()}`, 'data-testid': `zone-${third}`, class: `min-h-4 whitespace-pre-wrap wrap-break-word outline-hidden ${ALIGN[third]}` } },
    onUpdate: ({ editor: e }) => latest.current.onChange(third, zoneLines(e.getJSON())),
    onFocus: ({ editor: e }) => latest.current.onFocus(e),
  });
  // A logo just added is drawn once its address arrives.
  React.useEffect(() => {
    if (!editor) return;
    const tr = editor.state.tr;
    editor.state.doc.descendants((node, pos) => {
      const src = node.type.name === 'zonePicture' && !node.attrs.src ? images[node.attrs.fileId] : undefined;
      if (src) tr.setNodeAttribute(pos, 'src', src);
    });
    if (tr.docChanged) editor.view.dispatch(tr.setMeta('addToHistory', false));
  });
  React.useEffect(() => {
    if (editor) onReady(third, editor);
  }, [editor, third, onReady]);
  // The third being typed in is where "Insert" and the bar's formatting act, from the start.
  React.useEffect(() => {
    if (editor && focused) latest.current.onFocus(editor);
  }, [editor, focused]);
  return (
    <div className={cn('relative min-w-12', row)} data-third={third}>
      {!zone[third].length && (
        <span aria-hidden className={cn('pointer-events-none absolute inset-x-0 top-0 opacity-50 select-none', ALIGN[third])}>
          {HINTS[third]}
        </span>
      )}
      <ZoneSide.Provider value={third}>
        <EditorContent editor={editor} />
      </ZoneSide.Provider>
    </div>
  );
}

export interface ZoneTypingProps {
  name: ZoneName;
  edge: Edge;
  page: number;
  pages: number;
  zone: Zone;
  /** The third the cursor starts in; none where the box stands in a form and takes no focus of its own. */
  start?: Third;
  /** A header or footer holds one picture; false where none can be added. */
  pictures?: boolean;
  /** Shown as it stands: nothing is typed and there is no strip to change it from. */
  readOnly?: boolean;
  differentFirstPage: boolean;
  values: PageSetup['values'];
  images: Record<string, string>;
  /** The document's own facts, for the widths beside a picture. */
  facts: Facts;
  /** Where the drawn one stands on its sheet; null on a screen too narrow for sheets. */
  at: { paper: Paper; top: number } | null;
  /** `shown` is what the box showed before this change. */
  onChange: (change: Partial<PageZones>, shown?: Partial<PageZones>) => void;
  onClose: () => void;
  /** "Remove" was chosen; `before` is what it held. */
  onRemoved: (before: Zone) => void;
  /** The third now typed in, for the main bar's Bold and Italic. */
  onEditor: (editor: Editor) => void;
  box: React.Ref<ZoneBox>;
  /** What a picture here may take. */
  room: { textMm: number; tallMm: number } | undefined;
  /** A picture is on its way to this header or footer. */
  adding: boolean;
}

/** What an upload that finishes while the box is open reaches it by. */
export interface ZoneBox {
  name: ZoneName;
  /** Puts the cursor where a picture on its way will land. */
  aim: (third: Third) => void;
  /** Typed in as the person would have, so one undo takes it out again. */
  insert: (third: Third, picture: { fileId: string; alt: string; widthMm: number }) => void;
}

export function ZoneTyping({ name, edge, page, pages, zone, start, differentFirstPage, values, images, facts, at, onChange, onClose, onRemoved, onEditor, box, room = { textMm: 160, tallMm: 99 }, adding, pictures = true, readOnly = false }: ZoneTypingProps) {
  const active = React.useRef<Editor | null>(null);
  const editors = React.useRef<Partial<Record<Third, Editor>>>({});
  const ready = React.useCallback((third: Third, editor: Editor) => void (editors.current[third] = editor), []);
  React.useImperativeHandle(box, () => ({
    name,
    aim: (third) => void editors.current[third]?.commands.focus('end'),
    insert: (third, picture) => {
      const editor = editors.current[third];
      editor?.commands.insertContentAt(editor.state.doc.content.size - 1, { type: 'zonePicture', attrs: picture });
    },
  }));
  const [logo, setLogo] = React.useState(false);
  // The picture whose words are being changed, and the third it stands in.
  const [describing, setDescribing] = React.useState<{ third: Third; fileId: string; alt: string } | null>(null);
  const describe = () => {
    for (const third of THIRDS) {
      for (const line of held.current[third]) {
        const run = line.find((one) => one.kind === 'image');
        if (run?.kind === 'image') return setDescribing({ third, fileId: run.fileId, alt: run.alt });
      }
    }
  };
  const reword = ({ alt }: { alt: string }) => {
    const editor = describing && editors.current[describing.third];
    editor?.state.doc.descendants((node, pos) => void (node.type.name === 'zonePicture' && editor.view.dispatch(editor.state.tr.setNodeAttribute(pos, 'alt', alt))));
  };
  const switchId = React.useId();
  const word = edge === 'header' ? 'header' : 'footer';
  // What the box shows: filled once, then changed by typing here and by nothing else. The editors report one at a time,
  // and each keeps what the others reported.
  const held = React.useRef(zone);
  const change = (third: Third, lines: Zone['left']) => {
    const shown = held.current;
    const next = { ...shown, [third]: lines };
    // A picture's address arriving redraws a third without changing it.
    if (sameZone(shown, next)) return;
    held.current = next;
    onChange({ [name]: next }, { [name]: shown });
  };
  const shown = (field: ZoneField) => readsAs({ kind: 'field', field }, page, pages, values);
  const focus = (editor: Editor) => {
    active.current = editor;
    onEditor(editor);
  };
  const insert = (field: ZoneField) => active.current?.chain().focus().insertContent({ type: 'zoneField', attrs: { field, shown: shown(field) } }).run();
  const pictured = THIRDS.some((third) => zone[third].some((line) => line.some((run) => run.kind === 'image')));
  const printed = printedAs(values, facts);
  const lies = picturedBand(zone, room, printed);
  const picture: PictureRoom = {
    textMm: room.textMm,
    tallMm: picturePlace(zone, room, printed)?.tallMm ?? room.tallMm,
    placeMm: (shape) => mostZoneWidth(zone, { ...room, shape }, printed),
  };

  const strip = (
    <div className={cn('flex flex-wrap items-center gap-x-3 gap-y-1 border-y bg-card px-2 py-1 text-card-foreground', at && 'absolute inset-x-0', at && (edge === 'header' ? 'top-full' : 'bottom-full'))} data-testid="zone-strip">
      <span className="text-xs font-medium">{ZONE_TITLES[name]}</span>
      {adding && (
        <span role="status" className="text-xs text-muted-foreground" data-testid="zone-picture-adding">
          Adding picture…
        </span>
      )}
      <div className="ml-auto flex flex-wrap items-center gap-2">
        {page === 1 && (
          <span className="flex items-center gap-2">
            <Checkbox id={switchId} checked={differentFirstPage} onCheckedChange={(on) => onChange({ differentFirstPage: on === true })} data-testid="zone-different-first" />
            <Label htmlFor={switchId} className="text-xs">
              Different first page
            </Label>
          </span>
        )}
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button type="button" variant="ghost" size="sm" data-testid="zone-insert">
              <Plus aria-hidden /> Insert
            </Button>
          </DropdownMenuTrigger>
          {/* Focus goes back to the third being typed in, not to the button. */}
          <DropdownMenuContent align="end" onCloseAutoFocus={(e) => (e.preventDefault(), active.current?.commands.focus())}>
            {(Object.keys(FIELD_NAMES) as ZoneField[]).map((field) => (
              <DropdownMenuItem key={field} onSelect={() => insert(field)} data-testid={`zone-insert-${field}`}>
                {FIELD_NAMES[field]}
              </DropdownMenuItem>
            ))}
            {/* A header or footer holds one picture. */}
            {pictures && (
              <DropdownMenuItem disabled={pictured || adding} onSelect={() => setLogo(true)} data-testid="zone-add-logo">
                {pictured || adding ? 'Logo (one only)' : 'Logo'}
              </DropdownMenuItem>
            )}
          </DropdownMenuContent>
        </DropdownMenu>
        <DropdownMenu>
          <DropdownMenuTrigger asChild>
            <Button type="button" variant="ghost" size="sm" data-testid="zone-options">
              Options <ChevronDown aria-hidden />
            </Button>
          </DropdownMenuTrigger>
          <DropdownMenuContent align="end">
            {pictured && (
              <DropdownMenuItem onSelect={describe} data-testid="zone-describe">
                Picture description
              </DropdownMenuItem>
            )}
            <DropdownMenuItem variant="destructive" disabled={isEmptyZone(zone)} onSelect={() => (onChange({ [name]: emptyZone() }, { [name]: held.current }), onRemoved(held.current), onClose())} data-testid="zone-remove">
              <Trash2 aria-hidden /> Remove {word}
            </DropdownMenuItem>
          </DropdownMenuContent>
        </DropdownMenu>
      </div>
    </div>
  );

  return (
    <div
      className={cn('z-10 flex cursor-default flex-col font-sans', at ? 'absolute inset-x-0' : edge === 'footer' && 'flex-col-reverse')}
      style={at ? ({ top: at.top, '--zone-picture-tall': `${Math.floor(at.paper.height / 3)}px` } as React.CSSProperties) : undefined}
      data-zone={name}
      // Kept from the document under it, and from its menu.
      onMouseDown={(e) => e.stopPropagation()}
      onClick={(e) => e.stopPropagation()}
      onContextMenu={(e) => e.stopPropagation()}
      // The editor marks every Escape as handled, so that says nothing here. A menu or dialog opened from the strip is
      // outside this element in the DOM, and its Escape closes only itself.
      onKeyDown={(e) => e.key === 'Escape' && e.currentTarget.contains(e.target as Node) && (e.preventDefault(), onClose())}
      role="group"
      aria-label={ZONE_TITLES[name]}
      data-testid="zone-typing"
    >
      <div
        // Nothing is cut off here: a picture's corners reach past it.
        className={cn(bandClass(edge, !!at, zone), 'cursor-text overflow-visible bg-(--doc-paper) font-(family-name:--doc-text-font)', !at && 'min-h-9')}
        style={{ ...(at ? bandStyle(edge, at.paper) : {}), ...(lies && { gridTemplateColumns: lies.gridTemplateColumns, columnGap: 0, ...(at && { '--zone-picture-tall': `${lies.tall}px` }) }) } as React.CSSProperties}
      >
        <ZoneRoom.Provider value={picture}>
          {THIRDS.map((third) => (
            <ThirdText key={third} row={rowClass(!!at)} third={third} zone={zone} name={name} images={images} shown={shown} facts={facts} focused={third === start} readOnly={readOnly} onChange={change} onFocus={focus} onReady={ready} />
          ))}
        </ZoneRoom.Provider>
        {at && !isEmptyZone(zone) && <div className={RULE_CLASS[edge]} />}
      </div>
      {!readOnly && strip}
      <PictureDialog open={logo} onOpenChange={setLogo} picture={null} onSave={({ fileId, alt }) => active.current?.chain().focus().insertContent({ type: 'zonePicture', attrs: { fileId, alt: alt || 'Logo', widthMm: 25 } }).run()} />
      <PictureDialog open={!!describing} onOpenChange={(open) => !open && setDescribing(null)} picture={describing} onSave={reword} />
    </div>
  );
}
