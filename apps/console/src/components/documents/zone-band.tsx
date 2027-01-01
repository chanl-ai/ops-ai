'use client';

/** The header or footer of a page with no sheets (a narrow screen), drawn as a sheet draws it. */
import * as React from 'react';

import { band, type Edge, type PageSetup } from '@/lib/written/pages';

export function ZoneBand({ edge, setup }: { edge: Edge; setup: Omit<PageSetup, 'paper'> }) {
  const ref = React.useRef<HTMLDivElement>(null);
  const drawn = JSON.stringify(setup);
  const latest = React.useRef(setup);
  latest.current = setup;
  React.useLayoutEffect(() => {
    ref.current?.replaceChildren(band({ ...latest.current, paper: null }, edge, 1, 1));
  }, [edge, drawn]);
  return <div ref={ref} className="font-sans in-data-look:font-(family-name:--doc-text-font)" />;
}
