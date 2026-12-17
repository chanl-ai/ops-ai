'use client';

import { BusinessLinesCard } from '@/components/risk/business-lines-card';
import { RiskNoAccess } from '@/components/risk/risk-parts';
import { TeamCorpusCard } from '@/components/risk/team-corpus-card';
import { SettingsPageLayout } from '@/components/settings/settings-page-layout';
import { FlagGate } from '@/components/shared/flag-gate';
import { PageSkeleton } from '@/components/shared/page-skeleton';
import { NoAccess } from '@/components/shared/query-states';
import { useCan } from '@/hooks/me-queries';

/** The page exists while the install turns risk_area on. */
export default function AiRiskSettingsPage() {
  return (
    <FlagGate flag="risk_area">
      <AiRiskSettings />
    </FlagGate>
  );
}

/**
 * One gate, checked before any card loads: every AI Risk route needs access.manage (which also reads the team's
 * policies), and these settings are the team's, so changing them needs team.manage. A person missing either sees one
 * no-access message, never a card whose read or Retry cannot succeed.
 */
function AiRiskSettings() {
  // useCan reads the cell in the team the console acts in. useCanInTeam holds only Security-team cells, so a team admin fails it.
  const risk = useCan('access', 'manage');
  const manage = useCan('team', 'manage');
  return (
    <SettingsPageLayout sample={false} section="AI Risk" description="Choices that apply to AI Risk in this team.">
      {risk === undefined || manage === undefined ? (
        <PageSkeleton statCards={0} tableRows={3} showToolbar={false} />
      ) : risk === false ? (
        <RiskNoAccess what="AI Risk settings" />
      ) : manage === false ? (
        <NoAccess what="AI Risk settings" needs={{ area: 'team', action: 'manage' }} />
      ) : (
        <div className="space-y-6">
          <TeamCorpusCard />
          <BusinessLinesCard />
        </div>
      )}
    </SettingsPageLayout>
  );
}
