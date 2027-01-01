'use client';

/** A cover's own changes, with Undo from the shared notice, and the pictures it is drawn with. */
import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { useEditorState } from '@tiptap/react';
import { toast } from 'sonner';

import { useFilePreviewUrl } from '@/hooks/extraction-queries';
import { setCoverFile, withCover, withCoverBack, type CoverFile } from '@/lib/written/commands';
import { coverLines } from '@/lib/written/cover-lines';
import type { Look } from '@/lib/written/theme';
import { hardToRead } from '@/lib/written/theme-form';

import { useUndoNotice } from './use-undo-notice';

const SAID: Record<CoverFile, string> = { pictureFileId: 'Picture', logoFileId: 'Logo' };

/** Whether white words are hard to read on a picture: its average colour, read from a small copy, is a light one. */
function useLight(url: string | null | undefined): boolean {
  const [light, setLight] = React.useState<string>();
  React.useEffect(() => {
    if (!url) return;
    const picture = new Image();
    picture.onload = () => {
      const canvas = document.createElement('canvas');
      canvas.width = canvas.height = 16;
      const context = canvas.getContext('2d');
      if (!context) return;
      context.drawImage(picture, 0, 0, 16, 16);
      // The address is a blob of this page's own (useFilePreviewUrl), so its pixels may be read.
      const { data } = context.getImageData(0, 0, 16, 16);
      const sums = [0, 0, 0];
      for (let i = 0; i < data.length; i++) if (i % 4 < 3) sums[i % 4]! += data[i]!;
      const hex = sums.map((sum) => Math.round(sum / 256).toString(16).padStart(2, '0')).join('');
      if (hardToRead(hex)) setLight(url);
    };
    picture.src = url;
  }, [url]);
  return !!url && light === url;
}

export function useCover(editor: Editor | null, { id, title, theme }: { id: string; title: string; theme?: Look | null }) {
  const notice = useUndoNotice();
  const files = useEditorState({
    editor,
    selector: ({ editor: e }) => ({ covered: e?.state.doc.firstChild?.type.name === 'cover', picture: (e?.state.doc.firstChild?.attrs.pictureFileId ?? '') as string, logo: (e?.state.doc.firstChild?.attrs.logoFileId ?? '') as string }),
  });
  const picture = useFilePreviewUrl(files?.picture ?? '', !!files?.picture).url;
  const logo = useFilePreviewUrl(files?.logo ?? '', !!files?.logo).url;
  const light = useLight(picture);

  const dispatch = (tr: ReturnType<typeof withCover>) => {
    if (!editor || !tr) return false;
    editor.view.dispatch(tr);
    return true;
  };

  const add = () => {
    if (dispatch(editor && withCover(editor.state, title))) editor!.view.focus();
  };

  const remove = () => {
    const first = editor?.state.doc.firstChild;
    if (!editor || first?.type.name !== 'cover') return;
    const cover = first.toJSON();
    editor.view.dispatch(editor.state.tr.delete(0, first.nodeSize).scrollIntoView());
    editor.view.focus();
    notice.show(`written-cover-${id}`, 'Cover removed', () => {
      if (!dispatch(withCoverBack(editor.state, cover))) toast.error('There is a cover again, so nothing was undone.', { id: notice.own(`written-cover-${id}-after-undo`) });
    });
  };

  /** Sets or takes off the picture or the logo. Undo puts back what was there, which may be none. */
  const setFile = (which: CoverFile, fileId: string | null) => {
    const before = (editor?.state.doc.firstChild?.attrs[which] ?? null) as string | null;
    if (!dispatch(editor && setCoverFile(editor.state, which, fileId))) return;
    // No dialog gives the text the focus back after a removal.
    if (!fileId) editor!.view.focus();
    notice.show(`written-cover-${which}-${id}`, `${SAID[which]} ${!fileId ? 'removed' : before ? 'changed' : 'added'}`, () => void dispatch(editor && setCoverFile(editor.state, which, before)));
  };

  /** What the page's styles draw them from (app/sheet.css). */
  const style = { ...(files?.covered && !files.picture ? { '--cover-lines': coverLines(theme) } : {}), ...(picture ? { '--cover-picture': `url("${picture}")` } : {}), ...(logo ? { '--cover-logo': `url("${logo}")` } : {}) } as React.CSSProperties;

  return { add, remove, setFile, style, light };
}
