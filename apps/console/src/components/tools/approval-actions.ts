import type { ApprovalStatus } from '@/lib/types/tool-modules';

/** What the console knows of the person and the module, to offer only what the revoke route would take. */
export interface Revoker {
  /** Whether their role decides tool approvals in the team the console acts in. */
  decides: boolean | undefined;
  /** That team's name. */
  team: string | undefined;
  ownerTeam: string;
  /** True only for the owning team's editors; an approver of that team decides without editing. */
  canEdit?: boolean;
}

/**
 * Whether a row offers Revoke: every live grant, and an open request for the people who may revoke it, so one whose
 * run ended without applying a decision can be withdrawn and asked again.
 */
export function offersRevoke(a: { status: ApprovalStatus }, who: Revoker): boolean {
  if (a.status === 'approved') return true;
  return a.status === 'requested' && who.decides === true && (who.canEdit === true || who.ownerTeam === who.team);
}
