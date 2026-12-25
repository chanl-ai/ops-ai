'use client';

import { Pencil, TriangleAlert } from 'lucide-react';

import { MEMBER_ROLES } from '@/components/access/roles';
import { SENSITIVITY_LABEL } from '@/components/files/file-meta';
import { LockedReason } from '@/components/shared/locked-reason';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import type { AgentGovernance, GovernancePerson } from '@/lib/types/domain';

const EDIT = 'Edit owner and class';

/**
 * A person as this viewer may read them: their name (or email), else what they are in the team, which is all the
 * service says to someone who may not read the team's people. A role id is never shown.
 */
export function personName(p: GovernancePerson): string {
  if (p.name ?? p.email) return (p.name ?? p.email)!;
  if (p.admin) return 'A team admin';
  const role = MEMBER_ROLES.find((r) => r.value === p.role)?.label;
  if (role) return `Any ${role}`;
  return p.inTeam === false ? 'Someone who left the team' : 'A team member';
}

const Value = ({ children }: { children: React.ReactNode }) => <span className="font-medium text-foreground">{children}</span>;
const Quiet = ({ children }: { children: React.ReactNode }) => <span className="font-normal text-muted-foreground">{children}</span>;
const Fact = ({ name, children }: { name: string; children: React.ReactNode }) => (
  <span className="max-w-full truncate">
    <span className="text-muted-foreground">{name}:</span> {children}
  </span>
);
const NotSet = () => <span className="text-muted-foreground">Not set</span>;

function DataClassValue({ dataClass }: { dataClass: AgentGovernance['dataClass'] }) {
  if (dataClass.value)
    return (
      <>
        <Value>{SENSITIVITY_LABEL[dataClass.value]}</Value>
        {dataClass.status === 'from_tools' && <Quiet>, from tools</Quiet>}
      </>
    );
  if (dataClass.status === 'unknown')
    return (
      <>
        <Value>Unknown</Value>
        <Quiet>{dataClass.toolsUnread ? ', tools could not be read' : ', no tool declares one'}</Quiet>
      </>
    );
  return <NotSet />;
}

/** The agent page header's line on who answers for the agent and the class of data it works with. */
export function AgentGovernanceLine({ governance, agentName, canEdit, onEdit }: { governance?: AgentGovernance; agentName: string; canEdit: boolean; onEdit: () => void }) {
  const loading = <Skeleton className="inline-block h-4 w-24 align-middle" />;
  const person = (p: GovernancePerson | null) => (p ? <Value>{personName(p)}</Value> : <NotSet />);
  return (
    <div className="flex basis-full flex-wrap items-center gap-x-4 gap-y-1 text-xs" data-testid="agent-governance">
      {governance?.owner?.inTeam === false ? (
        <span className="inline-flex items-center gap-1 font-medium text-destructive-text" data-testid="owner-left">
          <TriangleAlert className="size-3.5 shrink-0" aria-hidden /> Owner has left the team, set a new one
        </span>
      ) : (
        <Fact name="Owner">{governance ? person(governance.owner) : loading}</Fact>
      )}
      <Fact name="Sponsor">{governance ? person(governance.sponsor) : loading}</Fact>
      <Fact name="Data class">{governance ? <DataClassValue dataClass={governance.dataClass} /> : loading}</Fact>
      {canEdit ? (
        <Button variant="ghost" onClick={onEdit} disabled={!governance} aria-label={`${EDIT} of ${agentName}`}>
          <Pencil className="size-4" /> {EDIT}
        </Button>
      ) : (
        <LockedReason area="agents" action="edit" label={EDIT} />
      )}
    </div>
  );
}
