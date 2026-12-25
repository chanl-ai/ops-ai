'use client';

import { RouteTabs } from '@/components/shared/route-tabs';
import type { DefinitionView } from '@/lib/types/engine';

import { WorkflowBadges, WorkflowMenu } from './lifecycle';

/**
 * The tabs of one workflow's editor. Each tab is a route, and each tab page renders its own PageLayout with this
 * compact header, so the standards check finds PageLayout from every routed page. The description is in the menu's About. Runs, Tests and Settings join when their
 * routes exist.
 */
export function workflowHeader(id: string, view: DefinitionView | undefined) {
  const base = `/build/workflows/definitions/${encodeURIComponent(id)}`;
  return {
    compact: true,
    title: view?.name || view?.definition.name || id,
    backHref: '/build/workflows',
    badge: view && <WorkflowBadges view={view} changed={!!view.workingCopy} />,
    // The canvas page passes its own actions, which end with the same menu.
    actions: view && <WorkflowMenu lifecycle={view} />,
    tabs: (
      <RouteTabs
        tabs={[
          { href: base, label: 'Canvas', testId: 'workflow-tab-canvas' },
          { href: `${base}/batches`, label: 'Batches', testId: 'workflow-tab-batches' },
          { href: `${base}/versions`, label: 'Versions', testId: 'workflow-tab-versions' },
        ]}
      />
    ),
  };
}
