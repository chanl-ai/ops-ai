'use client';

/** A template's pages or slides as what is made from it will open, drawn small: a picture that cannot be typed in. */
import * as React from 'react';
import { EditorContent } from '@tiptap/react';

import { QueryError } from '@/components/shared/query-states';
import type { MenuBridge } from '@/components/shared/rich-text-editor/extensions';
import { Skeleton } from '@/components/ui/skeleton';
import { useLayouts } from '@/hooks/deck-queries';
import type { Template, WrittenItem } from '@/lib/types/written';
import { slidesOf } from '@/lib/written/deck';
import { showFacts } from '@/lib/written/fact-view';
import { factsOf } from '@/lib/written/facts';
import { themeVars } from '@/lib/written/theme';

import { SlideDrawing } from './slide-drawing';
import { useCover } from './use-cover';
import { useDocumentEditor } from './use-document-editor';
import { usePageSheets } from './use-page-sheets';

/** Smaller than the open document's floor: nobody types here, and a small box still shows the first page whole. */
const SMALLEST = 0.2;
const nothing = () => {};

/** The template as the document it makes: only the passages ticked, each fact empty under its label. */
function asDocument(template: Template, options: string[]): WrittenItem {
  const pieces = template.pieces.filter((p) => !p.option || options.includes(p.option));
  const note = pieces.filter((p) => p.id === 'note').map((p) => p.id);
  return {
    id: template.id,
    kind: template.kind,
    title: template.name,
    revision: 1,
    mayEdit: false,
    pieces,
    page: template.page ?? undefined,
    theme: template.theme,
    fields: {},
    fieldInfo: Object.fromEntries(template.needs.map((n) => [n.name, { label: n.label, required: n.required, missing: true }])) as WrittenItem['fieldInfo'],
    toFill: { count: note.length, items: note.length ? [{ kind: 'note', pieceIds: note }] : [] },
  };
}

/** Its words are fixed when it is first drawn, so the caller keys it on the template and its ticks. */
export function TemplatePreview(props: { template: Template; options: string[] }) {
  return props.template.kind === 'deck' ? <Slides {...props} /> : <Pages {...props} />;
}

function Slides({ template, options }: { template: Template; options: string[] }) {
  const item = asDocument(template, options);
  const layouts = useLayouts();
  if (!layouts.data) return layouts.isError ? <QueryError what="the slides" onRetry={() => void layouts.refetch()} retrying={layouts.isFetching} error={layouts.error} /> : <Skeleton className="aspect-video w-full" />;
  return (
    <ol className="flex flex-col gap-3" inert>
      {slidesOf(item, layouts.data).map((slide, i) => (
        <li key={slide.key} className="overflow-hidden rounded-lg border">
          <SlideDrawing slide={slide} layouts={layouts.data} title={item.title} number={i + 1} theme={item.theme} facts={factsOf(item)} />
        </li>
      ))}
    </ol>
  );
}

function Pages({ template, options }: { template: Template; options: string[] }) {
  const [item] = React.useState(() => asDocument(template, options));
  const slash = React.useRef<MenuBridge | null>(null);
  const editor = useDocumentEditor(item, { mayEdit: false, slash, onLink: nothing, onToolbar: nothing, onPictures: nothing });
  const pages = usePageSheets(editor, item, { version: 1, savedAt: undefined, offered: true, typing: false, typed: null, smallest: SMALLEST });
  const cover = useCover(editor, item);
  // Each fact reads as its label, as in the document that is made; without this it reads as its inner name.
  React.useEffect(() => {
    if (editor && !editor.isDestroyed) showFacts(editor.view, factsOf(item));
  }, [editor, item]);
  return (
    <div ref={pages.ref} className="min-w-0" inert>
      <div ref={pages.cardRef} className="light-page relative isolate mx-auto flex w-full min-w-0 flex-col rounded-lg border bg-(--doc-paper) font-(family-name:--doc-text-font) text-(--doc-text) has-data-paged:border-transparent has-data-paged:bg-transparent" style={{ ...themeVars(item.theme), ...pages.style, ...cover.style }} data-look={item.theme ? '' : undefined}>
        <EditorContent editor={editor} />
      </div>
    </div>
  );
}
