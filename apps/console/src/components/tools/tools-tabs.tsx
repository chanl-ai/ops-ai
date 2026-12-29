'use client';

import { RouteTabs } from '@/components/shared/route-tabs';
import { useNavAllows } from '@/hooks/me-queries';
import { TOOL_CALL_LOG } from '@/lib/nav';

/** The Tools page's tabs: every tool, then app tools or the team's own, and, with the call log's cell, every call. */
export function ToolsTabs() {
  const logs = useNavAllows()(TOOL_CALL_LOG) === true;
  return (
    <RouteTabs
      tabs={[
        { href: '/data/tools', label: 'All tools', testId: 'tools-tab-all' },
        { href: '/data/tools?kind=app', label: 'App tools', testId: 'tools-tab-app' },
        { href: '/data/tools?kind=custom', label: 'Custom tools', testId: 'tools-tab-custom' },
        ...(logs ? [{ href: '/govern/activity/tool-calls', label: 'Logs', testId: 'tools-tab-logs' }] : []),
      ]}
    />
  );
}
