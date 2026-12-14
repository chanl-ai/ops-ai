/**
 * What a Risk page shows, as a plain function so a test can hold it. The area exists for a person only while the
 * install turns `risk_area` on and they hold access.manage in the team (the cell platform-service checks on every Risk
 * route). Without either, the page reads as absent: the same not-found page whichever is missing, never a 403.
 */
export type RiskAreaView = 'loading' | 'show' | 'missing';

export function riskAreaView(flag: 'loading' | 'on' | 'off', mayManageAccess: boolean | undefined): RiskAreaView {
  if (flag === 'off') return 'missing';
  if (flag === 'loading') return 'loading';
  if (mayManageAccess === undefined) return 'loading';
  return mayManageAccess ? 'show' : 'missing';
}
