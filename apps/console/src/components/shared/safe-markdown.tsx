'use client';

import * as React from 'react';
import { defaultComponents, defaultRehypePlugins, type StreamdownProps } from 'streamdown';

import { MessageResponse } from '@/components/ai-elements/message';
import { cn } from '@/lib/utils';

// Markdown in a reply or an uploaded file is not trusted: it can carry text from documents and tool results the model
// read, or whatever a stranger wrote. An image would load from its host on render, with no click, and could carry what
// the person was reading in its URL. Images are never fetched: harden allows no image prefix and puts "[Image blocked:
// alt]" in its place, and the img renderer, a second guard, draws no source. Links keep Streamdown's link-safety
// confirmation before they open. Every markdown the console draws from data goes through this one setting.
type PluggableList = NonNullable<StreamdownProps['rehypePlugins']>;
type Pluggable = PluggableList[number];
const { harden: hardenPlugin, ...otherRehype } = defaultRehypePlugins;
const [harden, hardenOptions] = hardenPlugin as [Pluggable, Record<string, unknown>];
export const SAFE_REHYPE = [...Object.values(otherRehype), [harden, { ...hardenOptions, allowedImagePrefixes: [], allowDataImages: false, blockedImageClass: 'inline-block rounded border border-dashed px-1.5 py-0.5 text-xs text-muted-foreground' }]] as PluggableList;
export const DefaultLink = defaultComponents.a;

export function BlockedImage({ alt }: React.ComponentProps<'img'>) {
  return (
    <span className="inline-flex items-center gap-1 rounded border border-dashed px-1.5 py-0.5 text-xs text-muted-foreground" data-testid="blocked-image">
      Image not shown{alt ? `: ${alt}` : ''}
    </span>
  );
}

const SAFE_COMPONENTS = { img: BlockedImage };

/** Markdown drawn with the safe setting above: headings, lists and tables as written, no remote image, no script. */
export function SafeMarkdown({ text, className }: { text: string; className?: string }) {
  return (
    <MessageResponse className={cn('text-sm leading-relaxed', className)} components={SAFE_COMPONENTS} rehypePlugins={SAFE_REHYPE} isAnimating={false}>
      {text}
    </MessageResponse>
  );
}
