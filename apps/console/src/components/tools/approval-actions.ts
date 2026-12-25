import type { ApprovalStatus } from '@/lib/types/tool-modules';

/**
 * Whether a row offers Revoke: an open request, so one whose run ended without applying a decision can be withdrawn and
 * asked again, and a live grant; in both cases to the people the revoke route takes (the module's `canRevoke`).
 */
export function offersRevoke(a: { status: ApprovalStatus }, canRevoke: boolean | undefined): boolean {
  return canRevoke === true && (a.status === 'requested' || a.status === 'approved');
}
