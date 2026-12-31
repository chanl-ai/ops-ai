import { createHash } from 'node:crypto';

import { colourSettings } from '@/lib/api';
import { knownTheme, themeCss } from '@/lib/brand';
import { THEMES } from '@/lib/themes';

// Read when asked for, never at build: one image serves every environment, and pages made at build time would keep the
// build's colours.
export const dynamic = 'force-dynamic';

/**
 * The colours this environment sets (OPS_THEME, OPS_BRAND_PRIMARY, OPS_BRAND_PRIMARY_DARK), linked by layout.tsx. The
 * page that links it was made at build and cannot name the theme in the address, so the browser asks each time and a
 * new theme shows on the next page load.
 */
export function GET(request: Request) {
  const settings = colourSettings();
  if (settings.theme && !knownTheme(settings.theme)) console.warn(`OPS_THEME is not a theme, so the console keeps its own colours. Themes: ${Object.keys(THEMES).join(', ')}`);
  const css = themeCss(settings);
  const etag = `"${createHash('sha256').update(css).digest('hex').slice(0, 16)}"`;
  const headers = { 'content-type': 'text/css; charset=utf-8', 'cache-control': 'no-cache', etag };
  // A proxy that compresses the answer marks the tag as weak (W/).
  const same = request.headers.get('if-none-match')?.replace(/^W\//, '') === etag;
  return new Response(same ? null : css, { status: same ? 304 : 200, headers });
}
