'use client';

import * as React from 'react';
import Link from 'next/link';
import { FileText, MoreVertical, Presentation } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { Item, ItemContent, ItemDescription, ItemTitle } from '@/components/ui/item';
import { Skeleton } from '@/components/ui/skeleton';
import { isOffered } from '@/hooks/written-queries';
import { relativeTime } from '@/lib/format';
import type { WrittenRow } from '@/lib/types/written';
import { brandTile } from '@/lib/written/theme';

import { DeleteDocument } from './delete-document';
import { downloadsOf, useDownload } from './download-button';
import { SaveAsTemplate } from './save-as-template';

/** Where focus goes once `id` has left the list: the document after it, else the one before, else the page's heading. */
function focusAfter(id: string): () => void {
  const ids = Array.from(document.querySelectorAll<HTMLElement>('[data-library-menu]'), (el) => el.dataset.libraryMenu!);
  const at = ids.indexOf(id);
  const next = ids[at + 1] ?? ids[at - 1];
  // Waits for the dialog to have gone, which would otherwise hand focus to the button that left with the card.
  return () =>
    void setTimeout(() => {
      const to =
        document.querySelector<HTMLElement>(`[data-testid="library-card-${next}"]`) ??
        document.querySelector<HTMLElement>(`[data-library-menu="${next}"]`) ??
        document.querySelector<HTMLElement>('h1');
      if (!to) return;
      if (to.tagName === 'H1') to.tabIndex = -1;
      to.focus();
    }, 250);
}

/** What can be done to a document from the list; nothing is drawn where no action has a route to call. */
export function DocumentMenu({ item }: { item: WrittenRow }) {
  const [deleting, setDeleting] = React.useState(false);
  const [templating, setTemplating] = React.useState(false);
  const moveFocus = React.useRef<() => void>(undefined);
  const download = useDownload(item);
  const canDownload = isOffered('startExport') && item.can?.download.ok === true;
  // A template makes documents.
  const canTemplate = item.kind === 'document' && isOffered('saveAsTemplate') && item.can?.saveAsTemplate.ok === true;
  const canDelete = isOffered('remove');
  if (!canDownload && !canTemplate && !canDelete) return null;
  const refused = item.can && !item.can.delete.ok ? (item.can.delete.reason ?? 'You cannot delete this.') : null;
  return (
    // A press in the menu or the dialog is not a press on the row behind it.
    <span onClick={(e) => e.stopPropagation()}>
      <DropdownMenu>
        <DropdownMenuTrigger asChild>
          <Button variant="ghost" size="icon" aria-label={`Actions for ${item.title}`} data-testid={`library-menu-${item.id}`} data-library-menu={item.id}>
            <MoreVertical className="size-4" aria-hidden />
          </Button>
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end" className="max-w-64">
          {canDownload &&
            downloadsOf(item.kind).map(({ format, name }) => (
              <DropdownMenuItem key={format} disabled={download.working} onSelect={() => download.now(format)} data-testid={`library-download-${format}`}>
                Download {name}
              </DropdownMenuItem>
            ))}
          {canTemplate && (
            <DropdownMenuItem onSelect={() => setTemplating(true)} data-testid="library-save-as-template">
              Save template
            </DropdownMenuItem>
          )}
          {(canDownload || canTemplate) && canDelete && <DropdownMenuSeparator />}
          {canDelete && (
            <DropdownMenuItem className="text-destructive-text" disabled={!!refused} onSelect={() => {
                moveFocus.current = focusAfter(item.id);
                setDeleting(true);
              }} data-testid="library-delete">
              <span className="flex flex-col">
                Delete
                {refused && <span className="text-xs text-muted-foreground">{refused}</span>}
              </span>
            </DropdownMenuItem>
          )}
        </DropdownMenuContent>
      </DropdownMenu>
      {canTemplate && <SaveAsTemplate item={item} open={templating} onOpenChange={setTemplating} />}
      <DeleteDocument item={item} open={deleting} onOpenChange={setDeleting} onDeleted={() => moveFocus.current?.()} />
    </span>
  );
}

/** A small square in the document's brand colour with an icon on it. The border keeps it seen where the colour is near the card's. */
export function BrandTile({ look, children }: { look: WrittenRow['theme']; children: React.ReactNode }) {
  return (
    <span className="flex size-9 shrink-0 items-center justify-center rounded-md border bg-(--doc-brand) text-(--doc-onBrand)" style={brandTile(look) as React.CSSProperties}>
      {children}
    </span>
  );
}

const CARD_GRID_ITEM = 'h-full flex-nowrap items-start bg-card';

/** The Library while it loads, in the shape of its cards. */
export function LibrarySkeleton({ className }: { className: string }) {
  return (
    <div className={className} role="status" aria-label="Loading the library">
      {Array.from({ length: 6 }, (_, i) => (
        <Item key={i} variant="outline" className={CARD_GRID_ITEM}>
          <Skeleton className="size-9 rounded-md" />
          <ItemContent className="min-w-0 pr-8">
            {/* Two lines of title and one of version and age, as a card holds. */}
            <span className="flex h-[2lh] flex-col justify-center gap-2 leading-snug">
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-1/2" />
            </span>
            <span className="flex h-[1lh] items-center text-sm leading-normal">
              <Skeleton className="h-4 w-24" />
            </span>
          </ItemContent>
        </Item>
      ))}
    </div>
  );
}

/** A document in the Library: its kind on a tile of its own colour, its name and when it last changed. */
export function LibraryCard({ item }: { item: WrittenRow }) {
  const Kind = item.kind === 'deck' ? Presentation : FileText;
  return (
    <div className="relative h-full">
      <Item asChild variant="outline" className={CARD_GRID_ITEM}>
        <Link href={`/work/library/${encodeURIComponent(item.id)}`} data-testid={`library-card-${item.id}`}>
          <BrandTile look={item.theme}>
            <Kind className="size-4" role="img" aria-label={item.kind === 'deck' ? 'Slides' : 'Document'} />
          </BrandTile>
          {/* Room on the right for the menu, which is not part of the link. */}
          <ItemContent className="min-w-0 pr-8">
            {/* Two lines' height whatever the name's length, so every card is as tall. */}
            <ItemTitle className="line-clamp-2 min-h-[2lh] w-full wrap-anywhere" title={item.title}>{item.title}</ItemTitle>
            {/* One line either way: what is about to be removed says so where its age stands. */}
            <ItemDescription className="line-clamp-1 tabular-nums">
              v{item.version} · {item.removeAfter ? <span className="text-warning">To be removed {relativeTime(item.removeAfter)}</span> : relativeTime(item.updatedAt)}
            </ItemDescription>
          </ItemContent>
        </Link>
      </Item>
      <div className="absolute top-2 right-2">
        <DocumentMenu item={item} />
      </div>
    </div>
  );
}
