'use client';

import * as React from 'react';
import type { Icon as TablerIcon } from '@tabler/icons-react';
import { AlertCircle, ArrowLeft, Bot, Check, Clock, Database, Loader2, Mail, MessagesSquare, Route, Search, Sparkles, Users, type LucideIcon } from 'lucide-react';

import { Button } from '@/components/ui/button';
import { CommandDialog, CommandEmpty, CommandGroup, CommandInput, CommandItem, CommandList, CommandSeparator, CommandShortcut } from '@/components/ui/command';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { type OptionSource, useOptionSearch } from '@/hooks/options-queries';
import { useOnlyRealRecords } from '@/hooks/settings-queries';
import { cn } from '@/lib/utils';
import type { SearchGroup, SearchHit, SearchResults } from '@/lib/types/search';

export interface PalettePage {
  title: string;
  href: string;
  /** The area the page belongs to (Work, Build, Data, Govern): pages are grouped under it, in the order pages are given. */
  area?: string;
  section?: string;
  icon: TablerIcon | LucideIcon;
  /** Extra words the page should match on, e.g. its full heading when the sidebar name is shorter. */
  keywords?: string;
}

export interface PaletteAction {
  id: string;
  label: string;
  icon: LucideIcon;
  /** Extra words that should find this action, e.g. "create add". */
  keywords?: string;
  /** `teams` opens the team list inside the palette instead of running. */
  opens?: 'teams';
  /** The keys that run it without the menu, shown at the right. */
  shortcut?: string;
  run?: () => void;
}

const GROUP: Record<SearchGroup, { label: string; icon: LucideIcon }> = {
  workflows: { label: 'Workflows', icon: Route },
  agents: { label: 'Agents', icon: Bot },
  cases: { label: 'Cases', icon: Mail },
  knowledge: { label: 'Knowledge bases', icon: Database },
  chats: { label: 'Chats', icon: MessagesSquare },
  skills: { label: 'Skills', icon: Sparkles },
};

/**
 * Top-bar trigger. Adapted from the shared component library's search command, as a labelled field so the shortcut is
 * visible; `iconOnly` keeps the icon alone for a bar that shares its row with a title.
 */
export function SearchButton({ onClick, iconOnly }: { onClick: () => void; iconOnly?: boolean }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>
        <Button variant="outline" size="sm" onClick={onClick} aria-label="Search (⌘K)" data-testid="header-search" className={cn('h-8 gap-2 px-2 text-muted-foreground', !iconOnly && 'sm:w-56 sm:justify-start sm:px-3')}>
          <Search className="size-4" />
          {!iconOnly && (
            <>
              <span className="hidden flex-1 text-left font-normal sm:inline">Search or jump to…</span>
              <kbd className="hidden rounded border bg-muted px-1.5 font-mono text-[10px] sm:inline">⌘K</kbd>
            </>
          )}
        </Button>
      </TooltipTrigger>
      <TooltipContent className={iconOnly ? undefined : 'sm:hidden'}>
        Search <kbd className="ml-1 text-xs">⌘K</kbd>
      </TooltipContent>
    </Tooltip>
  );
}

/**
 * ⌘K palette: pages and actions are filtered here, records come from server search. Adapted from the shared
 * component library's search command (CommandDialog, grouped items, run-then-close), with server results, recents and a team list.
 */
export function CommandPalette({
  open,
  onOpenChange,
  query,
  onQueryChange,
  pages,
  actions,
  results,
  loading,
  error,
  onRetry,
  recents,
  onOpenHit,
  onNavigate,
  teamSource,
  currentTeamId,
  onSwitchTeam,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  query: string;
  onQueryChange: (q: string) => void;
  pages: PalettePage[];
  actions: PaletteAction[];
  results?: SearchResults;
  loading: boolean;
  error?: string;
  onRetry: () => void;
  recents: SearchHit[];
  onOpenHit: (hit: SearchHit) => void;
  onNavigate: (href: string) => void;
  /** The teams to switch to, searched on the server with what is typed once the team list is open. */
  teamSource: OptionSource;
  currentTeamId: string;
  onSwitchTeam: (id: string, name: string) => void;
}) {
  const [sub, setSub] = React.useState<'teams' | null>(null);
  const found = useOptionSearch(teamSource, query, open && sub === 'teams');
  const teams = (found.data?.pages ?? []).flatMap((p) => p.data);
  React.useEffect(() => {
    if (!open) setSub(null);
  }, [open]);

  const pagesOnly = useOnlyRealRecords();
  const typed = query.trim();
  // Server hits carry the current query in their value so cmdk's client filter never hides them.
  const hitValue = (h: SearchHit) => `${typed} ${h.group} ${h.title} ${h.id}`;

  return (
    <CommandDialog open={open} onOpenChange={onOpenChange} title="Search and commands" description={pagesOnly ? 'Open pages and run actions' : 'Search records, open pages and run actions'} className="sm:max-w-xl">
      <CommandInput
        placeholder={sub === 'teams' ? 'Switch to team…' : pagesOnly ? 'Search pages and actions…' : 'Search workflows, agents, skills, cases, knowledge, chats…'}
        value={query}
        onValueChange={onQueryChange}
        onKeyDown={(e) => {
          if (sub && e.key === 'Backspace' && !query) setSub(null);
        }}
      />
      <CommandList className="max-h-[min(60vh,440px)]">
        {sub === 'teams' ? (
          <CommandGroup heading="Switch team">
            <CommandItem value="back" onSelect={() => setSub(null)}>
              <ArrowLeft /> Back
            </CommandItem>
            {found.isPending && (
              <div className="flex items-center gap-2 px-4 py-3 text-sm text-muted-foreground" role="status">
                <Loader2 className="size-4 animate-spin" /> Searching…
              </div>
            )}
            {found.isError && <p className="px-4 py-3 text-sm text-destructive-text" role="alert">Couldn’t load your teams. Try again.</p>}
            {!found.isPending && !found.isError && !teams.length && <p className="px-4 py-3 text-sm text-muted-foreground">{typed ? `No team matches “${typed}”.` : 'No other team.'}</p>}
            {/* The server searched; the typed words are in each value so cmdk's own filter keeps every row. */}
            {teams.map((t) => (
              <CommandItem key={t.id} value={`${typed} team ${t.label} ${t.id}`} onSelect={() => onSwitchTeam(t.id, t.label)}>
                <Users />
                <span className="flex-1">{t.label}</span>
                {t.id === currentTeamId && <Check className="size-4" aria-label="Current team" />}
              </CommandItem>
            ))}
            {found.hasNextPage && (
              <CommandItem value={`${typed} more teams`} onSelect={() => void found.fetchNextPage()}>
                {found.isFetchingNextPage ? <Loader2 className="animate-spin" /> : <Users />} Show more teams
              </CommandItem>
            )}
          </CommandGroup>
        ) : (
          <>
            {!loading && <CommandEmpty>{typed ? `Nothing matches “${typed}”.` : 'Type to search.'}</CommandEmpty>}

            {/* Hits for an older query are hidden while the new one runs, so ↵ never opens a stale result. */}
            {typed && loading && (
              <div className="flex items-center gap-2 px-4 py-3 text-sm text-muted-foreground" role="status">
                <Loader2 className="size-4 animate-spin" /> Searching…
              </div>
            )}
            {typed && error && (
              <CommandGroup heading="Records">
                <CommandItem value={`${typed} retry search`} onSelect={onRetry} className="text-destructive-text">
                  <AlertCircle className="text-destructive-text" /> Search failed. Try again
                </CommandItem>
              </CommandGroup>
            )}

            {!typed && recents.length > 0 && (
              <CommandGroup heading="Recent">
                {recents.map((h) => {
                  const G = GROUP[h.group];
                  return (
                    <CommandItem key={`recent-${h.group}-${h.id}`} value={`recent ${h.title} ${h.id}`} onSelect={() => onOpenHit(h)}>
                      <Clock />
                      <span className="min-w-0 flex-1 truncate">{h.title}</span>
                      <span className="text-xs text-muted-foreground">{G.label}</span>
                    </CommandItem>
                  );
                })}
              </CommandGroup>
            )}

            {typed &&
              !loading &&
              results?.groups.map((g) => {
                const G = GROUP[g.group];
                return (
                  <CommandGroup key={g.group} heading={g.total > g.hits.length ? `${G.label} · ${g.hits.length} of ${g.total}` : G.label}>
                    {g.hits.map((h) => (
                      <CommandItem key={`${h.group}-${h.id}`} value={hitValue(h)} onSelect={() => onOpenHit(h)}>
                        <G.icon />
                        <div className="min-w-0 flex-1">
                          <div className="truncate">{h.title}</div>
                          {h.detail && <div className="truncate text-xs text-muted-foreground">{h.detail}</div>}
                        </div>
                      </CommandItem>
                    ))}
                  </CommandGroup>
                );
              })}

            <CommandGroup heading="Actions">
              {actions.map((a) => (
                <CommandItem key={a.id} value={`${a.label} ${a.keywords ?? ''}`} onSelect={() => {
                    if (a.opens !== 'teams') return a.run?.();
                    setSub('teams');
                    onQueryChange('');
                  }}>
                  <a.icon />
                  <span className="flex-1">{a.label}</span>
                  {a.opens && <CommandShortcut>›</CommandShortcut>}
                  {a.shortcut && <CommandShortcut>{a.shortcut}</CommandShortcut>}
                </CommandItem>
              ))}
            </CommandGroup>
            <CommandSeparator />
            {/* One group per area, so the palette reads like the header's area buttons. */}
            {[...new Set(pages.map((p) => p.area ?? 'Pages'))].map((area) => (
              <CommandGroup key={area} heading={area}>
                {pages
                  .filter((p) => (p.area ?? 'Pages') === area)
                  .map((p) => (
                    <CommandItem key={p.href} value={`${p.title} ${area} ${p.section ?? ''} ${p.href} ${p.keywords ?? ''}`} onSelect={() => onNavigate(p.href)}>
                      <p.icon />
                      <span className="flex-1">{p.title}</span>
                      {p.section && <span className="text-xs text-muted-foreground">{p.section}</span>}
                    </CommandItem>
                  ))}
              </CommandGroup>
            ))}
          </>
        )}
      </CommandList>
      <div className="flex items-center gap-3 border-t px-3 py-2 text-[11px] text-muted-foreground">
        <span>↵ open</span>
        <span>↑↓ move</span>
        <span>esc close</span>
        {loading && typed && (
          <span className="ml-auto flex items-center gap-1">
            <Loader2 className="size-3 animate-spin" /> Searching
          </span>
        )}
      </div>
    </CommandDialog>
  );
}
