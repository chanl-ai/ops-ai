'use client';

import { rolesWhere } from '@/hooks/me-queries';

import { RoleSelect } from './role-select';

/** Roles that hold the `reviews.decide` cell; platform-service filters them. */
const REVIEWER_ROLES = rolesWhere('role-reviewer-options', [], { canDecideReviews: ['true'] });

/** The role whose people answer when a reviewer is asked. platform-service refuses a reviewer answer that names none. */
export function ReviewerRoleSelect({ value, onChange, disabled, ariaLabel = 'Reviewer role', testId, className }: { value: string | null; onChange: (role: string) => void; disabled?: boolean; ariaLabel?: string; testId?: string; className?: string }) {
  return <RoleSelect source={REVIEWER_ROLES} value={value ?? ''} onChange={onChange} disabled={disabled} placeholder="Choose a role" ariaLabel={ariaLabel} testId={testId} className={className} />;
}
