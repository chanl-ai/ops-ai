'use client';

import * as React from 'react';
import { usePathname, useRouter } from 'next/navigation';
import { Bot, Cable, Save, Link2, Mail, MessageSquarePlus, Route, Sparkles, Users } from 'lucide-react';
import { IconShieldCheck } from '@tabler/icons-react';
import { toast } from 'sonner';

import { CommandPalette, type PaletteAction, type PalettePage, SearchButton } from '@/components/header/command-palette';
import { useFlagged } from '@/hooks/flag-queries';
import { useNavAllows } from '@/hooks/me-queries';
import { type MenuPanel, useMenuPanel } from '@/hooks/use-menu-panel';
import { useRecentSearches, useSearch, useVisitSearchHit } from '@/hooks/search-queries';
import { comboLabel, usePageShortcuts } from '@/hooks/use-shortcut';
import { teamOptions } from '@/hooks/options-queries';
import { useTeam } from '@/hooks/use-team';
import { heldByPage } from '@/lib/leave';
import { AREA_LABEL, childrenOffered, itemOffered, NAV, SETTINGS_VIEW } from '@/lib/nav';
import type { NavNeed } from '@/lib/nav';
import { SAMPLE_SETTINGS } from '@/lib/settings-tree';
import type { FlagName } from '@/lib/types/flags';
import type { SearchHit } from '@/lib/types/search';

/** Sub-pages that are not in the sidebar but are worth jumping to; one with a `flag` shows only while the install turns it on. */
const TEAMS = teamOptions();

const EXTRA_PAGES: (PalettePage & { flag?: FlagName; needs?: NavNeed })[] = [
  // Connecting an assistant is the MCP channel of Deployments, so the page entry opens that tab.
  { title: 'MCP links', href: '/build/channels/mcp', area: 'Build', section: 'Channels', icon: Link2, keywords: 'MCP URL Claude Cursor Copilot ChatGPT connect', flag: 'mcp_gateway', needs: { area: 'deployments', action: 'view' } },
  { title: 'Gate policies', href: '/settings/policies/gates', area: 'Govern', section: 'Policies', icon: IconShieldCheck, flag: SAMPLE_SETTINGS, needs: SETTINGS_VIEW },
];

/**
 * The ⌘K palette and its top-bar button. ⌘K / Ctrl+K opens it from anywhere, including inside chat, where
 * "New chat" is offered first. With `panel` a menu item opens it and it draws no button.
 */
export function HeaderSearch({ panel }: { panel?: MenuPanel }) {
  const router = useRouter();
  const allows = useNavAllows();
  const pathname = usePathname();
  const { open, setOpen } = useMenuPanel(panel);
  const [query, setQuery] = React.useState('');
  const search = useSearch(query, open);
  const recents = useRecentSearches(open);
  const visit = useVisitSearchHit();
  const { teamId, switchTeam } = useTeam();
  const extraPages = useFlagged(EXTRA_PAGES);
  const pageShortcuts = usePageShortcuts();
  // The palette has no trigger of its own to give focus back to, so closing it without a choice returns to where the
  // person was.
  const from = React.useRef<HTMLElement | null>(null);
  // Before the palette's own effect takes the focus.
  React.useLayoutEffect(() => {
    if (open) from.current = document.activeElement instanceof HTMLElement ? document.activeElement : null;
  }, [open]);
  const toggle = (next: boolean) => {
    if (!next) requestAnimationFrame(() => from.current?.focus());
    setOpen(next);
  };
  const latest = React.useRef(toggle);
  React.useEffect(() => {
    latest.current = toggle;
  });

  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (!(e.metaKey || e.ctrlKey) || e.altKey || e.shiftKey || e.key.toLowerCase() !== 'k') return;
      e.preventDefault();
      // Capture phase plus stopPropagation keeps page-level ⌘K handlers from also firing.
      e.stopPropagation();
      latest.current(!open);
    };
    window.addEventListener('keydown', onKey, true);
    return () => window.removeEventListener('keydown', onKey, true);
  }, [open]);
  React.useEffect(() => {
    if (!open) setQuery('');
  }, [open]);

  const go = (href: string) => {
    setOpen(false);
    if (!heldByPage(href)) router.push(href);
  };
  // Every page the person's cells open, grouped by area as the header offers them. Child routes are tabs, not sidebar
  // rows, so they are listed here to stay reachable by name. The chat entry is the New chat action below.
  const navPages: PalettePage[] = NAV.flatMap((g) =>
    g.items
      .filter((i) => i.url !== '/chat' && itemOffered(allows, i))
      .flatMap((i) => [
        { title: i.title, href: i.url, area: AREA_LABEL[g.label], icon: i.icon },
        ...childrenOffered(allows, i).map((c) => ({ title: c.title, href: c.url, area: AREA_LABEL[g.label], section: i.title, icon: c.icon ?? i.icon })),
      ])
  );
  const chatPages: PalettePage[] = NAV.flatMap((g) => g.items.filter((i) => i.url === '/chat' && itemOffered(allows, i)).flatMap((i) => childrenOffered(allows, i).map((c) => ({ title: c.title, href: c.url, area: AREA_LABEL[g.label], section: 'Chat', icon: c.icon ?? i.icon }))));
  const allowedExtra = extraPages.filter((e) => allows(e.needs) === true);
  const pages: PalettePage[] = [...navPages, ...chatPages, ...allowedExtra.filter((e) => ![...navPages, ...chatPages].some((p) => p.href === e.href))];
  const newChat: PaletteAction = { id: 'new-chat', label: 'New chat', icon: MessageSquarePlus, keywords: 'ask conversation start', run: () => go('/chat') };
  const listed: (PaletteAction & { flag?: FlagName })[] = [
    // What the open page binds to keys (Save on an edit page), first, so it is found without typing.
    ...pageShortcuts.map((s) => ({ id: `page-${s.id}`, label: s.label, icon: Save, shortcut: comboLabel(s.combo), run: () => (setOpen(false), s.run()) })),
    ...(pathname.startsWith('/chat') ? [newChat] : []),
    { id: 'mcp-links', label: 'MCP links', flag: 'mcp_gateway', icon: Link2, keywords: 'connect assistant claude cursor copilot chatgpt mcp url address', run: () => go('/build/channels/mcp') },
    { id: 'new-workflow', label: 'New workflow', icon: Route, keywords: 'create add', run: () => go('/build/workflows?create=1') },
    { id: 'new-agent', label: 'New agent', icon: Bot, keywords: 'create add describe draft', run: () => go('/build/agents/describe') },
    { id: 'generate-skill', label: 'Generate skill', icon: Sparkles, keywords: 'create add skill procedure sop draft ai', run: () => go('/build/skills?create=generate') },
    { id: 'new-skill', label: 'New skill', icon: Sparkles, keywords: 'create add blank skill procedure', run: () => go('/build/skills?create=1') },
    { id: 'connect-system', label: 'Connect a system', icon: Cable, keywords: 'integration connection oauth sharepoint servicenow salesforce credential', run: () => go('/data/connectors?tab=catalog') },
    { id: 'connect-mailbox', label: 'Connect mailbox', icon: Mail, keywords: 'email inbox deployment outlook', run: () => go('/build/channels/email/connect') },
    ...(pathname.startsWith('/chat') ? [] : [newChat]),
    { id: 'switch-team', label: 'Switch team', icon: Users, keywords: 'team change', opens: 'teams' },
  ];
  const actions: PaletteAction[] = useFlagged(listed);

  return (
    <>
      {!panel && <SearchButton onClick={() => toggle(true)} />}
      <CommandPalette
        open={open}
        onOpenChange={toggle}
        query={query}
        onQueryChange={setQuery}
        pages={pages}
        actions={actions}
        results={search.data}
        loading={search.settling || search.isFetching}
        error={search.isError ? search.error.message : undefined}
        onRetry={() => search.refetch()}
        recents={recents.data ?? []}
        onOpenHit={(hit: SearchHit) => {
          visit.mutate(hit);
          go(hit.href);
        }}
        onNavigate={go}
        teamSource={TEAMS}
        currentTeamId={teamId}
        onSwitchTeam={(id, name) => {
          setOpen(false);
          switchTeam(id);
          toast.success(`Switched to ${name}`);
        }}
      />
    </>
  );
}
