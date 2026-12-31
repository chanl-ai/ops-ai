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

/** Text of a reply or a file. Streamdown draws list markers inside the line, so a wrapped line would start under the
 * bullet; here markers hang outside and every line of an item starts at the same edge. */
export const MARKDOWN_TEXT = 'space-y-2 text-sm [&_h1]:mt-3 [&_h1]:text-base [&_h2]:mt-3 [&_h2]:text-base [&_h3]:mt-2 [&_h3]:text-sm [&_h4]:text-sm [&_li]:py-0.5 [&_ol]:list-outside [&_ol]:ps-5 [&_td]:px-2 [&_td]:py-1.5 [&_td]:text-xs [&_th]:px-2 [&_th]:py-1.5 [&_th]:text-xs [&_ul]:list-outside [&_ul]:ps-5';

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
    <MessageResponse className={cn(MARKDOWN_TEXT, className)} components={SAFE_COMPONENTS} rehypePlugins={SAFE_REHYPE} isAnimating={false}>
      {text}
    </MessageResponse>
  );
}
