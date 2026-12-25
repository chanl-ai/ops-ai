'use client';

import * as React from 'react';

/** Whether an element is narrower than `below` pixels, for what a container query cannot move, such as a menu's items. */
export function useNarrower(below: number): [React.RefCallback<HTMLElement>, boolean] {
  const [narrower, setNarrower] = React.useState(false);
  const ref = React.useCallback(
    (el: HTMLElement | null) => {
      if (!el) return;
      const measure = () => setNarrower(el.offsetWidth < below);
      // Once now, before the first paint: the observer's first report comes a frame later.
      measure();
      const seen = new ResizeObserver(measure);
      seen.observe(el);
      return () => seen.disconnect();
    },
    [below],
  );
  return [ref, narrower];
}
