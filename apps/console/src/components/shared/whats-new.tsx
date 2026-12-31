'use client';

import * as React from 'react';

import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Popover, PopoverAnchor, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { ScrollArea } from '@/components/ui/scroll-area';
import { Tabs, TabsContent, TabsList, TabsTrigger } from '@/components/ui/tabs';
import { useChangelog } from '@/hooks/use-changelog';
import { type MenuPanel, useMenuPanel } from '@/hooks/use-menu-panel';
import { type ChangelogEntry, type ChangelogRelease, groupByRelease } from '@/lib/changelog';
import { dateOnly } from '@/lib/format';

const TAG: Record<ChangelogEntry['tag'], { label: string; variant: 'default' | 'secondary' | 'outline' }> = {
  new: { label: 'New', variant: 'default' },
  improved: { label: 'Improved', variant: 'secondary' },
  fix: { label: 'Fix', variant: 'outline' },
};

/** The What's new mark: a ring with an arc inside, turned a quarter. */
function WhatsNewMark() {
  return (
    <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" className="size-4" aria-hidden>
      <g transform="rotate(-90 12 12)">
        <path d="M5.636 5.636a9 9 0 1 0 12.728 12.728a9 9 0 0 0 -12.728 -12.728z" />
        <path d="M16.243 7.757a6 6 0 0 0 -8.486 0" />
      </g>
    </svg>
  );
}

function EntryRow({ entry: e }: { entry: ChangelogEntry }) {
  return (
    <li className="flex flex-col gap-1.5" data-testid="whats-new-entry">
      <div className="flex items-center gap-2">
        <Badge variant={TAG[e.tag].variant}>{TAG[e.tag].label}</Badge>
      </div>
      <p className="text-sm font-medium leading-tight">{e.title}</p>
      {e.description && <p className="text-xs leading-relaxed text-muted-foreground">{e.description}</p>}
    </li>
  );
}

/** One release: its heading, its new and improved entries as rows, and its fixes as one line that opens to the list. */
function ReleaseSection({ release: r }: { release: ChangelogRelease }) {
  const [showFixes, setShowFixes] = React.useState(false);
  return (
    <li className="flex flex-col gap-4" data-testid="whats-new-release">
      <p className="text-xs font-semibold tabular-nums">
        {r.version === '' ? 'Coming in the next release' : r.version === 'earlier' ? 'Earlier' : `Version ${r.version}`}
        {r.version !== '' && r.version !== 'earlier' && <span className="font-normal text-muted-foreground"> · {dateOnly(r.date)}</span>}
      </p>
      {r.changes.length > 0 && <ol className="flex flex-col gap-4">{r.changes.map((e) => <EntryRow key={e.id} entry={e} />)}</ol>}
      {r.fixes.length > 0 && (
        <div className="flex flex-col gap-4">
          <button
            type="button"
            className="self-start text-xs font-medium text-muted-foreground underline-offset-2 hover:underline"
            aria-expanded={showFixes}
            onClick={() => setShowFixes((v) => !v)}
            data-testid="whats-new-fixes-toggle"
          >
            {r.fixes.length === 1 ? '1 fix' : `${r.fixes.length} fixes`}
          </button>
          {showFixes && <ol className="flex flex-col gap-4">{r.fixes.map((e) => <EntryRow key={e.id} entry={e} />)}</ol>}
        </div>
      )}
    </li>
  );
}

/**
 * What's new: a button in the header beside notifications, on every console page, where it covers no page control
 * (a floating corner button sat over table Copy buttons and the chat's Send at phone width). Its popover opens downward
 * with a Coming next tab for the roadmap and the build's version in its header. A dot marks an entry this
 * person has not opened, and a ring pulses now and then while it is closed; opening the popover clears the dot. With
 * `panel` a menu item opens it, and it draws no button.
 */
export function WhatsNew({ panel }: { panel?: MenuPanel }) {
  const { entries, roadmap, unseen, markSeen, version } = useChangelog();
  const { open, setOpen, onCloseAutoFocus } = useMenuPanel(panel);
  const [pulsing, setPulsing] = React.useState(false);
  const releases = React.useMemo(() => groupByRelease(entries), [entries]);
  // An attention pulse: once after three seconds, then every eighteen, never while the popover is open.
  React.useEffect(() => {
    if (open || panel) return;
    const pulse = () => {
      setPulsing(true);
      window.setTimeout(() => setPulsing(false), 2000);
    };
    const first = window.setTimeout(pulse, 3000);
    const every = window.setInterval(pulse, 18000);
    return () => {
      window.clearTimeout(first);
      window.clearInterval(every);
    };
    // Only whether a menu holds it matters, and that does not change.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);
  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) markSeen();
      }}
    >
      {panel ? (
        <PopoverAnchor virtualRef={panel.anchor as React.RefObject<HTMLButtonElement>} />
      ) : (
      <PopoverTrigger asChild>
        <Button variant="ghost" size="icon" className="relative size-8" aria-label="What’s new" data-testid="whats-new-trigger">
          {pulsing && <span className="pointer-events-none absolute inset-0 animate-ping rounded-full border-2 border-primary/40" aria-hidden />}
          <WhatsNewMark />
          {unseen && <span className="absolute top-1 right-1 size-2 rounded-full bg-primary ring-2 ring-background" data-testid="whats-new-dot" role="img" aria-label="New changes" />}
        </Button>
      </PopoverTrigger>
      )}
        <PopoverContent onCloseAutoFocus={onCloseAutoFocus} side="bottom" align="end" sideOffset={8} className="w-80 max-w-[calc(100vw-2rem)] p-0" data-testid="whats-new-popup">
          <Tabs defaultValue="new" className="gap-0">
            <div className="flex items-center justify-between gap-2 p-3">
              <TabsList>
                <TabsTrigger value="new">What’s new</TabsTrigger>
                <TabsTrigger value="next">Coming next</TabsTrigger>
              </TabsList>
            </div>
            <TabsContent value="new" className="border-t">
              <ScrollArea className="h-80">
                <ol className="flex flex-col gap-4 p-4">
                  {entries.length === 0 ? (
                    <li className="py-4 text-center text-xs text-muted-foreground">Nothing new yet.</li>
                  ) : (
                    releases.map((r) => <ReleaseSection key={r.version} release={r} />)
                  )}
                </ol>
              </ScrollArea>
            </TabsContent>
            <TabsContent value="next" className="border-t">
              <ScrollArea className="h-80">
                <ol className="flex flex-col gap-4 p-4" data-testid="coming-next">
                  {roadmap.length === 0 ? (
                    <li className="py-4 text-center text-xs text-muted-foreground">The roadmap is being written.</li>
                  ) : (
                    roadmap.map((r) => (
                      <li key={r.title} className="flex flex-col gap-1">
                        <p className="text-sm font-medium leading-tight">{r.title}</p>
                        <p className="text-xs leading-relaxed text-muted-foreground">{r.line}</p>
                      </li>
                    ))
                  )}
                </ol>
              </ScrollArea>
            </TabsContent>
          </Tabs>
          {version && (
            <p className="truncate border-t px-4 py-2 text-xs text-muted-foreground tabular-nums" title="The version this console was built from" data-testid="whats-new-version">
              Version {version}
            </p>
          )}
        </PopoverContent>
    </Popover>
  );
}
