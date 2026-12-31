import { THEMES, type ThemeColours } from './themes.ts';

/** The colour settings of an install. None set, the console keeps the colours of globals.css. */
export interface ColourSettings {
  /** The name of a ready-made theme (lib/themes.ts), from OPS_THEME. */
  theme?: string;
  /** One main colour of its own, over the theme's, from OPS_BRAND_PRIMARY and OPS_BRAND_PRIMARY_DARK. */
  primary?: string;
  primaryDark?: string;
}

// Only a plain CSS colour is accepted, so a value cannot close its rule and start another.
const COLOUR = /^(#[0-9a-f]{3,8}|(oklch|rgb|hsl)a?\([0-9.,%\s/-]+\))$/i;

function colour(value: string | undefined): string | undefined {
  const v = value?.trim();
  return v && COLOUR.test(v) ? v : undefined;
}

export const knownTheme = (name: string | undefined) => (name && Object.hasOwn(THEMES, name.trim()) ? THEMES[name.trim()] : undefined);

const rule = (selector: string, colours: ThemeColours) => {
  const lines = Object.entries(colours).map(([name, value]) => `--${name}:${value}`);
  return lines.length ? `${selector}{${lines.join(';')}}` : '';
};

/**
 * The colours an install sets, as the style sheet /theme.css answers with; empty when it sets none. Each selector
 * counts one class more than its rule in globals.css, so these win whichever sheet loads first. `.light-page`, a
 * document's sheet, keeps the light colours in the dark.
 */
export function themeCss(settings: ColourSettings): string {
  const theme = knownTheme(settings.theme);
  const primary = colour(settings.primary);
  const primaryDark = colour(settings.primaryDark) ?? primary;
  return (
    rule(':root:root,:root .light-page', { ...theme?.light, ...(primary && { primary }) }) +
    rule(':root:root.dark', { ...theme?.dark, ...(primaryDark && { primary: primaryDark }) })
  );
}
