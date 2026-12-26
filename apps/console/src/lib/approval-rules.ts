import type { WorkspacePolicy } from './types/workspace-policies';

/**
 * Whether Governance › Policies lists a policy: the server says which page draws each one (`shownOn`). The approval
 * rules and their floor are set on Approvals, and the AI Risk settings under Settings, AI Risk. Who approves their own
 * request is the Approvals · decide cell on the Roles page, not a policy.
 */
export const listedOnPolicies = (p: Pick<WorkspacePolicy, 'shownOn'>) => p.shownOn === 'policies';
