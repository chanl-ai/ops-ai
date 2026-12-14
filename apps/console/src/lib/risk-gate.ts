/**
 * What a Risk page shows, as a plain function so a test can hold it. With the install's `risk_area` off the area does
 * not exist, so the page is not found. With it on, a person who does not hold access.manage in the team (the cell
 * platform-service checks on every Risk route) gets the standard no-access page, which says what they lack.
 */
export type RiskAreaView = 'loading' | 'show' | 'missing' | 'forbidden';

export function riskAreaView(flag: 'loading' | 'on' | 'off', mayManageAccess: boolean | undefined): RiskAreaView {
  if (flag === 'off') return 'missing';
  if (flag === 'loading') return 'loading';
  if (mayManageAccess === undefined) return 'loading';
  return mayManageAccess ? 'show' : 'forbidden';
}
