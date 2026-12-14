'use client';

import { BusinessLinesCard } from '@/components/risk/business-lines-card';
import { TeamCorpusCard } from '@/components/risk/team-corpus-card';
import { SettingsPageLayout } from '@/components/settings/settings-page-layout';
import { FlagGate } from '@/components/shared/flag-gate';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { NoAccess } from '@/components/shared/query-states';
import { useCan } from '@/hooks/me-queries';

/** The page exists while the install turns risk_area on; its settings are the team's, so team.manage opens it. */
export default function AiRiskSettingsPage() {
  return (
    <FlagGate flag="risk_area">
      <AiRiskSettings />
    </FlagGate>
  );
}

function AiRiskSettings() {
  // useCan reads the cell in the team the console acts in. useCanInTeam holds only Security-team cells, so a team admin fails it.
  const manage = useCan('team', 'manage');
  // Business lines are a policy, and platform-service reads policies to whoever holds access.view.
  const read = useCan('access', 'view');
  return (
    <SettingsPageLayout sample={false} section="AI Risk" description="Choices that apply to AI Risk in this team.">
      {manage === undefined || read === undefined ? (
        <PageSkeleton statCards={0} tableRows={3} showToolbar={false} />
      ) : manage === false ? (
        <NoAccess what="AI Risk settings" needs={{ area: 'team', action: 'manage' }} />
      ) : read === false ? (
        <NoAccess what="this team’s policies" needs={{ area: 'access', action: 'view' }} />
      ) : (
        <div className="space-y-6">
          <TeamCorpusCard />
          <BusinessLinesCard />
        </div>
      )}
    </SettingsPageLayout>
  );
}
