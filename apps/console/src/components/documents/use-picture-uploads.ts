'use client';

/**
 * Pictures pasted or dropped into the text, or into a header or footer: uploaded as "Add picture" does, and put in once
 * the scan is clean. One held for a header is remembered here, so it arrives though the box it was dropped on has closed.
 */
import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { toast } from 'sonner';

import { useFileUpload } from '@/hooks/file-queries';
import type { Zone } from '@/lib/types/written';
import { dropPlace, holdPlaces, markPlace, putPicture } from '@/lib/written/incoming';
import { pictureWords } from '@/lib/written/picture-words';
import type { ZoneName } from '@/lib/written/zones';

export interface ZonePlace {
  name: ZoneName;
  third: keyof Zone;
}

/** `shape` is height over width, read from the file itself so the picture can be sized before it is ever drawn. */
export type ZoneArrival = (place: ZonePlace, picture: { fileId: string; shape: number; alt: string }) => void;

const shapeOf = (file: File) =>
  createImageBitmap(file).then(
    ({ width, height }) => height / width,
    () => 1,
  );

export function usePictureUploads(editor: Editor | null, onZone: ZoneArrival) {
  const { items, add, retry, remove } = useFileUpload({ purpose: 'written_picture', multiple: true });
  const told = React.useRef(new Set<string>());
  const zoned = React.useRef(new Map<string, ZonePlace & { shape: Promise<number> }>());
  const arrive = React.useRef(onZone);
  arrive.current = onZone;

  // A notice offering another try goes with the document it was for.
  React.useEffect(() => {
    const shown = told.current;
    return () => shown.forEach((key) => toast.dismiss(key));
  }, []);

  React.useEffect(() => {
    if (!editor || editor.isDestroyed) return;
    const { view } = editor;
    const forget = (key: string) => {
      if (!editor.isDestroyed) view.dispatch(dropPlace(view.state.tr, key));
      zoned.current.delete(key);
      remove(key);
    };
    for (const item of items) {
      if (item.phase === 'ready' && item.fileId) {
        const held = zoned.current.get(item.key);
        const { fileId } = item;
        const alt = pictureWords(item.name) || 'Picture';
        if (held) void held.shape.then((shape) => arrive.current(held, { fileId, shape, alt }));
        else {
          const tr = putPicture(view.state, item.key, { fileId, alt });
          if (tr) view.dispatch(tr);
        }
        zoned.current.delete(item.key);
        remove(item.key);
      } else if ((item.phase === 'error' || item.phase === 'blocked') && !told.current.has(item.key)) {
        told.current.add(item.key);
        view.dispatch(markPlace(view.state.tr, item.key, true));
        const again = item.phase === 'error' && item.retryable;
        toast.error('Couldn’t add the picture', {
          id: item.key,
          description: item.error,
          ...(again
            ? {
                duration: Infinity,
                closeButton: true,
                onDismiss: () => forget(item.key),
                action: {
                  label: 'Try again',
                  onClick: () => {
                    told.current.delete(item.key);
                    view.dispatch(markPlace(view.state.tr, item.key, false));
                    retry(item.key);
                  },
                },
              }
            : {}),
        });
        if (!again) forget(item.key);
      }
    }
  }, [editor, items, retry, remove]);

  const upload = React.useCallback(
    (files: File[], pos: number) => {
      if (!editor || !files.length) return;
      const keys = add(files);
      editor.view.dispatch(holdPlaces(editor.state.tr, keys, pos));
    },
    [editor, add],
  );
  const uploadToZone = React.useCallback(
    (file: File, place: ZonePlace) => {
      const [key] = add([file]);
      zoned.current.set(key, { ...place, shape: shapeOf(file) });
    },
    [add],
  );
  const busy = items.filter((i) => i.phase === 'hashing' || i.phase === 'uploading' || i.phase === 'scanning');
  const zonesOf = (some: typeof items) => some.flatMap((i) => zoned.current.get(i.key)?.name ?? []);
  /** `zonesWaiting` counts one that failed and offers another try, which still holds its header's one place. */
  return { upload, uploadToZone, zonesWaiting: zonesOf(items), zonesAdding: zonesOf(busy), uploading: busy.length > 0 };
}
