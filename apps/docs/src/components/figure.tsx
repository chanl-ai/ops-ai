import type { ReactNode } from 'react';

/** A wireframe or screenshot, framed like the spec pages, with its alt text as the caption. */
export function OpsFigure({ caption, children }: { caption?: string; children: ReactNode }) {
  return (
    <figure className="ops-figure not-prose">
      <div className="ops-figure-media">{children}</div>
      {caption && <figcaption>{caption}</figcaption>}
    </figure>
  );
}

/** A recorded walkthrough in the same frame. It never autoplays; the caption names what it shows for readers who skip it. */
export function OpsVideo({ src, caption }: { src: string; caption?: string }) {
  return (
    <figure className="ops-figure not-prose">
      <div className="ops-figure-media">
        <video src={src} controls muted playsInline preload="metadata" aria-label={caption} className="w-full" />
      </div>
      {caption && <figcaption>{caption}</figcaption>}
    </figure>
  );
}
