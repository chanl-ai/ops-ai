import type { Metadata } from 'next';
import localFont from 'next/font/local';

import { AppShell } from './_shell/app-shell';
import { Providers } from './providers';

// Carlito has Calibri's letter widths, for a computer without Calibri (lib/written/theme.ts). A face is fetched only
// when a page uses it.
import '@fontsource/carlito/400.css';
import '@fontsource/carlito/400-italic.css';
import '@fontsource/carlito/700.css';
import '@fontsource/carlito/700-italic.css';

import './globals.css';

// Served from npm packages, not fetched from Google Fonts at build, so a build behind a package mirror reaches nothing else.
const inter = localFont({ src: '../../node_modules/@fontsource-variable/inter/files/inter-latin-wght-normal.woff2', variable: '--font-inter', weight: '100 900' });
const mono = localFont({ src: '../../node_modules/@fontsource-variable/jetbrains-mono/files/jetbrains-mono-latin-wght-normal.woff2', variable: '--font-jetbrains', weight: '100 800' });

export const metadata: Metadata = {
  title: 'Ops AI',
  description: 'Operations console for AI agents, workflows and human review',
};

// Sets the `dark` class before the first paint from the saved choice (next-themes' storage key `theme`: light, dark or
// system) and follows the OS while the choice is system. ThemeProvider's own script is switched off in providers.tsx:
// React 19 refuses a script rendered by a client component.
const APPLY_THEME = `(function(){try{var d=document.documentElement,m=window.matchMedia('(prefers-color-scheme: dark)');var set=function(){var t=localStorage.getItem('theme');var dark=t==='dark'||(t!=='light'&&m.matches);d.classList.toggle('dark',dark);d.style.colorScheme=dark?'dark':'light'};set();m.addEventListener('change',set)}catch(e){}})();`;

/** Fonts and providers; AppShell adds the dashboard shell (inset sidebar, fixed header) and the sign-in guard. */
export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <head>
        <script dangerouslySetInnerHTML={{ __html: APPLY_THEME }} />
        {/* The colours this environment sets (theme.css/route.ts); it holds the first paint, so no page shows the old ones. */}
        <link rel="stylesheet" href="/theme.css" />
      </head>
      <body className={`${inter.variable} ${mono.variable} font-sans`}>
        <Providers>
          <AppShell>{children}</AppShell>
        </Providers>
      </body>
    </html>
  );
}
