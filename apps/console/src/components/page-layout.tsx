import type React from 'react';
import type { ReactNode } from 'react';
import { createElement, isValidElement, useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { cn } from '@/lib/utils';
import { Skeleton } from '@/components/ui/skeleton';
import Link from 'next/link';
import { Icon } from '@/components/icon';
import type { LucideIcon } from 'lucide-react';
import { ArrowLeft, X } from 'lucide-react';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { PreviewBadge } from '@/components/shared/preview-badge';
import { FullTitle } from '@/components/shared/full-title';
import { SectionTabs, TitleSwitcher } from '@/components/shared/title-switcher';
import { SampleNoteOnPage, SampleOnPage } from '@/components/shared/sample-data';
import { SampleDataBanner } from '@/components/shared/sample-data-banner';
import { InPageLayout } from '@/components/shared/page-title-context';
import { useSetRecordCrumb } from '@/components/shared/record-crumb';
import { WholeTokens } from '@/components/shared/whole-tokens';
import { PageSaveSlot } from '@/components/shared/page-save-actions';
import { usePreview, useSampleReads } from '@/hooks/use-preview';
import {
  BulkSelectionContext,
  useBulkSelectionProvider,
} from '@/components/bulk-selection-context';

interface Breadcrumb {
  label: string;
  href?: string;
}

interface PageLayoutProps {
  // Icon - flexible rendering support (Lucide icons recommended)
  icon?: LucideIcon | React.ComponentType<{ className?: string }> | ReactNode;

  // Content hierarchy
  title: string | ReactNode;
  description?: string | ReactNode;

  // Actions area
  actions?: ReactNode;
  actionsLoading?: boolean;

  // Layout control
  contentClassName?: string;
  headerClassName?: string;

  // Feature flags
  showBreadcrumbs?: boolean;
  breadcrumbs?: Breadcrumb[];

  // Metadata
  badge?: ReactNode;
  tabs?: ReactNode;
  /**
   * With `compact`, a second header row, such as an editor's buttons. Given at all (null too), the header spans the
   * panel, has one line under it and stays in place while the page scrolls.
   */
  toolbar?: ReactNode;
  /** Overrides the page's own preview check, for a page that reads a real service where its area does not. */
  preview?: boolean;
  /**
   * A record page whose content needs the height (the workflow canvas): back arrow, name, badges, tabs and actions share
   * one row from 1024px and two below. The icon and description are not drawn, so the page shows them elsewhere.
   */
  compact?: boolean;
  /** List pages of a sidebar section: the title becomes a menu of the section's pages (TitleSwitcher). */
  switcher?: boolean;

  // Navigation
  backHref?: string;
  /** The record's name for the breadcrumb, when the title is not plain text (an editable name). */
  recordName?: string;

  // Interaction
  onTitleClick?: () => void;

  // Main content
  children: ReactNode;

  // Outer wrapper override — use className="px-0 py-0" when nested inside a
  // section layout that already provides its own outer padding (e.g. settings).
  className?: string;
}

/**
 * On a phone, actions that wrap leave a button alone on its row (Pause under Start run). When that would happen the row
 * becomes two equal columns so the buttons wrap as one group; an odd last one spans the row. Measured, because how many
 * actions there are depends on the page, the person and the record's state.
 */
function useGroupedActions(ref: React.RefObject<HTMLDivElement | null>) {
  useLayoutEffect(() => {
    const wrap = ref.current;
    if (!wrap) return;
    let busy = false;
    const items = () => [...wrap.children].flatMap((c) => (getComputedStyle(c).display === 'contents' ? [...c.children] : [c])).filter((c): c is HTMLElement => c instanceof HTMLElement && c.getBoundingClientRect().width > 0);
    const fit = () => {
      if (busy) return;
      busy = true;
      wrap.removeAttribute('data-grouped');
      items().forEach((i) => i.style.removeProperty('grid-column'));
      if (window.innerWidth < 640) {
        const els = items();
        // Items share a row when their vertical ranges overlap (a tall item beside a short one is one row).
        const rows: { top: number; bottom: number; n: number }[] = [];
        for (const el of els) {
          const r = el.getBoundingClientRect();
          const row = rows.find((q) => r.top < q.bottom - 4 && q.top < r.bottom - 4);
          if (row) (row.n++, (row.top = Math.min(row.top, r.top)), (row.bottom = Math.max(row.bottom, r.bottom)));
          else rows.push({ top: r.top, bottom: r.bottom, n: 1 });
        }
        if (rows.length > 1 && rows.some((q) => q.n === 1)) {
          wrap.setAttribute('data-grouped', 'yes');
          if (els.length % 2 === 1) els[els.length - 1].style.gridColumn = '1 / -1';
        }
      }
      busy = false;
    };
    fit();
    const resized = new ResizeObserver(fit);
    resized.observe(wrap);
    const changed = new MutationObserver(fit);
    changed.observe(wrap, { childList: true, subtree: true, characterData: true });
    return () => (resized.disconnect(), changed.disconnect());
  }, [ref]);
}

/** The page's tab row: scrolls sideways when the tabs outgrow it, and brings the current tab into view. */
function TabStrip({ children, className }: { children: ReactNode; className?: string }) {
  const row = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const el = row.current;
    if (!el) return;
    const show = () => el.querySelector<HTMLElement>('[aria-selected=true], [aria-current=page], [data-state=active]')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    show();
    // Only a change of the current tab moves the row, so scrolling it by hand is left alone.
    const watch = new MutationObserver(show);
    watch.observe(el, { subtree: true, attributes: true, attributeFilter: ['aria-selected', 'aria-current', 'data-state'] });
    return () => watch.disconnect();
  }, []);
  return (
    <div ref={row} className={cn('scroll-edge-x max-w-full shrink-0 overflow-x-auto pt-2 page-tabs-row', className)} data-testid="page-tabs-row">
      {children}
    </div>
  );
}

export function PageLayout({
  icon,
  title,
  description,
  actions,
  actionsLoading,
  contentClassName,
  headerClassName,
  showBreadcrumbs,
  breadcrumbs,
  badge,
  tabs,
  toolbar,
  preview: previewProp,
  switcher,
  compact = false,
  backHref,
  recordName,
  onTitleClick,
  children,
  className,
}: PageLayoutProps) {
  const { bulkState, ctxValue } = useBulkSelectionProvider();
  const actionsRef = useRef<HTMLDivElement>(null);
  useGroupedActions(actionsRef);
  // A record page (it has a way back) names its record in the breadcrumb.
  useSetRecordCrumb(backHref ? recordName ?? (typeof title === 'string' ? title : null) : null);
  const previewOfArea = usePreview();
  // A sample section anywhere on the page counts too: its area may be live while that section is not.
  const [samples, setSamples] = useState(0);
  const reportSample = useCallback((change: 1 | -1) => setSamples((n) => n + change), []);
  // A sample note on the page says why already; the header then keeps only its badge, so the words appear once.
  const [notes, setNotes] = useState(0);
  const reportNote = useCallback((change: 1 | -1) => setNotes((n) => n + change), []);
  // A read the mock answered on this page counts whatever the area table says: a page under a served prefix can
  // still call an area no service serves.
  const mockReads = useSampleReads();
  const preview = (previewProp ?? (previewOfArea || samples > 0)) || mockReads.length > 0;

  const renderIcon = () => {
    if (!icon) return null;

    // If it's already a valid React element, return as-is
    if (isValidElement(icon)) {
      return icon;
    }

    // If it's a Lucide icon (function component), use our Icon component
    if (typeof icon === 'function') {
      return <Icon icon={icon as LucideIcon} size="lg" />;
    }

    // If it's a component with $$typeof (React component type)
    if (typeof icon === 'object' && icon !== null && '$$typeof' in icon) {
      return createElement(icon as unknown as React.ComponentType<{ className?: string }>, {
        className: 'h-6 w-6',
      });
    }

    // Otherwise, render as-is
    return icon;
  };

  // Save and Discard of a form on the page (PageSaveActions) are drawn here.
  const [saveSlot, setSaveSlot] = useState<HTMLElement | null>(null);

  // Bulk selection UI replaces normal actions when rows are selected
  const renderActions = () => {
    if (actionsLoading) {
      return (
        <div className="flex items-center gap-2">
          <Skeleton className="h-9 w-24" />
          <Skeleton className="h-9 w-24" />
        </div>
      );
    }

    if (bulkState) {
      return (
        <div className="flex flex-wrap items-center gap-2" data-testid="bulk-selection-bar">
          <Badge
            variant="secondary"
            className="h-8 px-3 rounded-md font-normal"
            data-testid="selected-count-badge"
          >
            {bulkState.count} selected
          </Badge>
          {bulkState.actions.map((action, i) => {
            const ActionIcon = action.icon;
            return (
              <Button
                key={i}
                variant={action.variant || 'outline'}
                size="sm"
                className="h-8"
                onClick={action.onClick}
                data-testid={`bulk-action-${action.label.toLowerCase().replace(/\s+/g, '-')}`}
              >
                {ActionIcon && <ActionIcon className="mr-2 h-4 w-4" />}
                {action.label}
              </Button>
            );
          })}
          <Button
            variant="ghost"
            size="sm"
            className="h-8"
            onClick={bulkState.onClear}
            data-testid="clear-selection-button"
          >
            Clear
            <X className="ml-1 h-4 w-4" />
          </Button>
        </div>
      );
    }

    return actions ? <>{actions}</> : null;
  };

  // One wrapper: the save state, Save, the page's actions and a bulk selection bar are its direct children (the inner
  // wrapper is `contents`), so they wrap as one group and never leave a button alone.
  const actionsArea = (
    <div
      ref={actionsRef}
      className={compact ? 'ml-auto flex shrink-0 items-center gap-2 max-sm:gap-1.5' : 'flex w-full max-w-full flex-wrap items-center gap-2 sm:w-auto sm:shrink-0 sm:justify-end'}
      data-testid="page-actions"
    >
      <span ref={setSaveSlot} className="contents" data-testid="page-save-actions" />
      {renderActions()}
    </div>
  );
  // Below 1024px the tabs and the badges share the second row; from there up `contents` puts them in the one row.
  const compactHeader = (
    <div className={cn('flex flex-wrap items-center gap-x-3 gap-y-2 lg:flex-nowrap', headerClassName)} data-testid="page-header">
      {backHref && (
        <Button asChild variant="ghost" size="sm" className="-ml-2">
          <Link href={backHref} aria-label="Back" data-testid="page-back-icon">
            <ArrowLeft />
          </Link>
        </Button>
      )}
      <h1 className="min-w-16 text-base font-semibold max-lg:flex-1" data-testid="page-title">
        {typeof title === 'string' ? <FullTitle text={title} /> : title}
      </h1>
      {(badge || preview || tabs) && (
        <div className="flex min-w-0 items-center gap-2 max-lg:order-last max-lg:basis-full lg:contents">
          {(badge || preview) && (
            <div className="flex shrink-0 items-center gap-1.5 max-lg:order-last" data-testid="page-badges">
              {preview && <PreviewBadge />}
              {badge}
            </div>
          )}
          {tabs && <TabStrip className="pt-0 max-lg:min-w-0 max-lg:shrink">{tabs}</TabStrip>}
        </div>
      )}
      {actionsArea}
    </div>
  );

  return (
    <InPageLayout.Provider value={true}>
    <PageSaveSlot.Provider value={saveSlot}>
    <SampleOnPage.Provider value={reportSample}>
    <SampleNoteOnPage.Provider value={reportNote}>
    <BulkSelectionContext.Provider value={ctxValue}>
      {/* A header that stays needs a page as tall as its content, or it leaves with the first screenful. */}
      <div className={cn('flex flex-col h-full space-y-4 px-6 lg:px-8 py-6', compact && 'space-y-3 px-4 pt-3 pb-4 lg:px-6', toolbar !== undefined && 'h-auto min-h-full shrink-0', className)}>
        {/* Breadcrumbs */}
        {showBreadcrumbs && breadcrumbs && breadcrumbs.length > 0 && (
          <nav className="flex items-center gap-2 text-sm text-muted-foreground">
            {breadcrumbs.map((crumb, i) => (
              <div key={i} className="flex items-center gap-2">
                {crumb.href ? (
                  <Link href={crumb.href} className="hover:text-foreground transition-colors">
                    {crumb.label}
                  </Link>
                ) : (
                  <span className="text-foreground">{crumb.label}</span>
                )}
                {i < breadcrumbs.length - 1 && <span className="text-muted-foreground">/</span>}
              </div>
            ))}
          </nav>
        )}

        {/* Header: the title group starts at its own width (its title on one line), so when the title and the actions
            do not fit on one row the actions wrap under it instead of squeezing the title. The description and badges
            add nothing to that width ([contain:inline-size]); they fill whatever the title takes. */}
        {compact ? (toolbar === undefined ? compactHeader : (
          <div className="sticky top-0 z-10 -mx-4 -mt-3 shrink-0 border-b bg-card px-4 pt-2 pb-1 lg:-mx-6 lg:px-6" data-testid="page-header-block">
            {compactHeader}
            {toolbar}
          </div>
        )) : (
        <div
          className={cn(
            'flex flex-wrap items-center justify-between gap-x-4 gap-y-3',
            headerClassName
          )}
          data-testid="page-header"
        >
          <div className="flex items-start gap-3 min-w-0 basis-full sm:flex-1 sm:basis-auto">
            {icon &&
              (backHref ? (
                <Link
                  href={backHref}
                  aria-label="Back"
                  className="group relative flex h-14 w-14 shrink-0 items-center justify-center rounded-lg shadow-sm border text-muted-foreground bg-card transition-colors hover:border-primary/30 hover:text-primary"
                  data-testid="page-back-icon"
                >
                  <span className="transition-opacity duration-150 group-hover:opacity-0 pointer-coarse:opacity-0">
                    {renderIcon()}
                  </span>
                  <ArrowLeft className="absolute h-6 w-6 opacity-0 transition-opacity duration-150 group-hover:opacity-100 pointer-coarse:opacity-100" />
                </Link>
              ) : (
                <div className="flex h-14 w-14 shrink-0 items-center justify-center rounded-lg shadow-sm border text-muted-foreground bg-card">
                  {renderIcon()}
                </div>
              ))}
            {/* Record pages without an icon (error and loading states) still need a way back. */}
            {!icon && backHref && (
              <Link
                href={backHref}
                aria-label="Back"
                className="flex h-9 w-9 shrink-0 items-center justify-center rounded-md border bg-card text-muted-foreground transition-colors hover:border-primary/30 hover:text-primary"
                data-testid="page-back-icon"
              >
                <ArrowLeft className="h-4 w-4" />
              </Link>
            )}
            <div className="min-w-0 flex-1">
              {typeof title === 'string' ? (
                <h1
                  className={cn(
                    // Balanced lines, and a reference in the title (NS-2026-GN-01187) is never split across them.
                    'text-xl font-semibold line-clamp-2 wrap-break-word text-balance sm:text-2xl',
                    onTitleClick && 'cursor-pointer hover:text-primary transition-colors'
                  )}
                  data-testid="page-title"
                  onClick={onTitleClick}
                  title={switcher ? undefined : title}
                >
                  {switcher ? <TitleSwitcher title={title} /> : <WholeTokens text={title} />}
                </h1>
              ) : (
                <h1 className="text-xl font-semibold min-w-0 wrap-break-word line-clamp-2 sm:text-2xl" data-testid="page-title">
                  {title}
                </h1>
              )}
              {description && (
                <div
                  className="text-sm text-muted-foreground wrap-break-word mt-0.5 [contain:inline-size]"
                  title={typeof description === 'string' ? description : undefined}
                  data-testid="page-description"
                >
                  {description}
                </div>
              )}
              {(badge || preview) && (
                <div
                  className="flex flex-wrap items-center gap-2 gap-y-1 mt-2 [contain:inline-size]"
                  data-testid="page-badges"
                >
                  {preview && <PreviewBadge />}
                  {badge}
                </div>
              )}
            </div>
          </div>

          {/* Actions area — bulk selection overrides normal actions; wraps to own row on narrow */}
          {actionsArea}
        </div>
        )}

        {/* Tabs (if provided). shrink-0: the layout is a full-height column, and a scroll container may shrink to its
            padding in one, so on a page taller than the window the tab row collapsed to 8px and its tabs were clipped. */}
        {/* A page's sibling pages as tabs when the one sidebar lists only the page itself; drawn nothing otherwise. */}
        {/* One tab slot: a page that brings its own tabs (a record's Canvas | Versions) never also shows the section's
            sibling pages, and a record page has its back link instead. */}
        {!tabs && !backHref && (
          <div className="scroll-edge-x max-w-full shrink-0 overflow-x-auto pt-2 empty:hidden page-tabs-row">
            <SectionTabs />
          </div>
        )}
        {tabs && !compact && <TabStrip>{tabs}</TabStrip>}

        {/* The reason in words, not only on the badge's hover: a touch screen never shows a title. A sample note in the
            page names its own section, so the page's banner is not drawn twice. */}
        {preview && notes === 0 && (
          <div className="shrink-0 pt-4">
            <SampleDataBanner />
          </div>
        )}

        {/* Content */}
        {/* px-1 / -mx-1 gives cards breathing room so borders & focus rings
            aren't clipped by the dashboard layout's overflow-x-hidden.
            No overflow here — the dashboard layout handles scrolling. */}
        {/* A column with a gap, so boxes a page stacks directly here never touch; a page that wraps its content in its
            own element is unaffected, and one that needs another gap passes it in `contentClassName`. */}
        <div className={cn('flex flex-1 flex-col gap-4 px-1 -mx-1', contentClassName)} data-testid="page-content">{children}</div>
      </div>
    </BulkSelectionContext.Provider>
    </SampleNoteOnPage.Provider>
    </SampleOnPage.Provider>
    </PageSaveSlot.Provider>
    </InPageLayout.Provider>
  );
}
