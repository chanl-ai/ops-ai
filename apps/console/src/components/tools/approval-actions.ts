import type { ApprovalStatus } from '@/lib/types/tool-modules';

/** What the console knows of the person, to offer only what the revoke route would take. */
export interface Revoker {
  /** Whether their role decides tool approvals in the team the console acts in. */
  decides: boolean | undefined;
  /** That team. */
  teamId: string | undefined;
  /** True only for the owning team's editors; an approver of that team decides without editing. */
  canEdit?: boolean;
}

/**
 * Whether a row offers Revoke: every live grant, and an open request for the people who may revoke it, so one whose
 * run ended without applying a decision can be withdrawn and asked again. An approver has no edit right to tell the
 * owning team by, so the request's deciding team stands for it: the module's team, unless an operation names its own.
 */
export function offersRevoke(a: { status: ApprovalStatus; deciderTeam?: string }, who: Revoker): boolean {
  if (a.status === 'approved') return true;
  return a.status === 'requested' && who.decides === true && (who.canEdit === true || a.deciderTeam === who.teamId);
}
