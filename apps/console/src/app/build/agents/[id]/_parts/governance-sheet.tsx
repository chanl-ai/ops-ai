'use client';

import * as React from 'react';
import { UserRound } from 'lucide-react';
import { useForm, useWatch } from 'react-hook-form';

import { personName } from '@/components/agents/agent-governance';
import { SENSITIVITY_LABEL } from '@/components/files/file-meta';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { EntityPicker } from '@/components/shared/entity-picker';
import { FormField, FormFieldGroup } from '@/components/shared/form-field';
import { LoadingButton } from '@/components/shared/loading-button';
import { LockNote } from '@/components/shared/locked-reason';
import { SaveProblem } from '@/components/shared/save-problem';
import { Button } from '@/components/ui/button';
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select';
import { useCan, useWorkspaceIdentity } from '@/hooks/me-queries';
import { heldPersonOptions, peopleOptions, useOptionLabels } from '@/hooks/options-queries';
import { useSetAgentGovernance } from '@/hooks/queries';
import { ApiError } from '@/lib/api/contract';
import { governanceChange, governanceForm, type GovernanceForm, HELD } from '@/lib/governance-form';
import { SENSITIVITIES } from '@/lib/model-forms';
import type { Agent, AgentGovernance, DataClass, GovernancePerson } from '@/lib/types/domain';

const HIGHEST = SENSITIVITIES[SENSITIVITIES.length - 1];

type Field = 'owner' | 'sponsor';

function classHint(dataClass: AgentGovernance['dataClass'], tools: number): string {
  if (dataClass.fromTools === HIGHEST) return `${SENSITIVITY_LABEL[HIGHEST]} is the highest class, and this agent’s tools already need it.`;
  if (dataClass.fromTools) return `From tools: ${SENSITIVITY_LABEL[dataClass.fromTools]}. You can raise it, not lower it.`;
  if (dataClass.toolsUnread) return 'The classes of this agent’s tools could not be read just now.';
  if (dataClass.status === 'unknown') return 'No tool declares a class, so it reads Unknown. There is no minimum: any class can be chosen.';
  return tools ? 'No tool declares a class, so there is no minimum and any class can be chosen.' : 'This agent has no tools yet, so there is no minimum and any class can be chosen.';
}

/** The people picker of one field: the person the form holds is labelled with the name already known for them. */
function usePerson(value: string | null, held: GovernancePerson | null | undefined, me: { email: string; name: string } | undefined) {
  const name = value === null ? null : value === me?.email.toLowerCase() ? me.name : held && value === (held.email ?? HELD) ? personName(held) : null;
  const source = value !== null && name ? heldPersonOptions({ value, name }) : peopleOptions;
  const labels = useOptionLabels(source, value === null ? [] : [value]);
  return { source, label: labels.data?.data[0]?.label };
}

/** The one place the owner, sponsor and declared data class are changed. Only what was changed is sent. */
export function GovernanceSheet({
  agent,
  teamName,
  open,
  onOpenChange,
  onClosedFocus,
}: {
  agent: Agent;
  teamName: string;
  open: boolean;
  onOpenChange: (open: boolean) => void;
  onClosedFocus: () => void;
}) {
  const governance = agent.governance;
  const me = useWorkspaceIdentity()?.user;
  // The people route asks for this cell; without it the pickers cannot search, and Take ownership still works.
  const noPeople = useCan('reviews', 'decide') === false;
  const save = useSetAgentGovernance(agent.id);
  const form = useForm<GovernanceForm>({ defaultValues: governanceForm(governance) });
  const values = useWatch({ control: form.control }) as GovernanceForm;
  React.useEffect(() => {
    if (!open) return;
    form.reset(governanceForm(governance));
    save.reset();
    // Only on opening: a later read of the agent must not replace what the person has chosen.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const owner = usePerson(values.owner, governance?.owner, me);
  const sponsor = usePerson(values.sponsor, governance?.sponsor, me);
  const change = <K extends keyof GovernanceForm>(key: K, value: GovernanceForm[K]) => {
    save.reset();
    form.setValue(key, value as never);
  };

  const refused = save.error instanceof ApiError && save.error.status === 422 ? save.error : null;
  const outside = refused?.code === 'not_in_team' ? (refused.details?.people as { field: Field; email: string }[] | undefined) : undefined;
  const minimum = refused?.code === 'class_below_tools' ? (refused.details?.minimum as DataClass | undefined) : undefined;
  const notInTeam = (field: Field) => {
    const who = outside?.find((p) => p.field === field);
    const label = { owner: owner.label, sponsor: sponsor.label }[field];
    return who ? `${label ?? who.email} isn’t in ${teamName}. Pick someone in the team.` : undefined;
  };
  const classError = minimum ? `Can’t be lower than ${SENSITIVITY_LABEL[minimum]}, the highest class among this agent’s tools.` : undefined;

  const submit = () => {
    const changed = governanceChange(governanceForm(governance), form.getValues());
    if (!Object.keys(changed).length) return onOpenChange(false);
    save.mutate(changed, { onSuccess: () => onOpenChange(false) });
  };

  const picker = (field: Field, person: { source: typeof peopleOptions }) => (
    <EntityPicker
      source={person.source}
      multiple={false}
      value={values[field] === null ? [] : [values[field]]}
      onChange={(next) => change(field, next[0] ?? null)}
      addLabel={`Choose ${field}`}
      searchPlaceholder="Search people"
      emptyText={`No one in ${teamName} matches.`}
      disabled={noPeople}
      testId={`${field}-picker`}
    />
  );
  const ownerLeft = governance?.owner?.inTeam === false;
  const dataClass = governance?.dataClass;
  const fromTools = dataClass?.fromTools ?? null;
  const floor = fromTools ? SENSITIVITIES.indexOf(fromTools) : 0;
  // What the field reads once a declared class is cleared, or when none was ever set.
  const emptyClass = fromTools ? `${SENSITIVITY_LABEL[fromTools]}, from tools` : dataClass?.toolsUnread || agent.toolIds.length ? 'Unknown' : 'Not set';
  const mine = me?.email.toLowerCase();

  return (
    <DetailSheet
      open={open}
      onOpenChange={onOpenChange}
      onClosedFocus={onClosedFocus}
      title="Owner, sponsor and data class"
      description={`${agent.name} · ${teamName}`}
      footerActions={
        <>
          <LoadingButton type="button" onClick={submit} isLoading={save.isPending}>
            Save
          </LoadingButton>
          <Button type="button" variant="outline" onClick={() => onOpenChange(false)}>
            Cancel
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-5">
        {!outside && !minimum && <SaveProblem error={save.error} />}
        <FormFieldGroup
          label="Owner"
          hint={ownerLeft ? `The previous owner left ${teamName}. Choose someone who is in the team.` : `Answers for this agent day to day. Must be in ${teamName}.`}
          error={notInTeam('owner')}
        >
          <div className="flex flex-wrap items-start gap-2">
            <div className="flex flex-col gap-2">
              {picker('owner', owner)}
              {noPeople && <LockNote area="reviews" action="decide" />}
            </div>
            <Button type="button" variant="outline" disabled={!mine || values.owner === mine} onClick={() => mine && change('owner', mine)}>
              <UserRound className="size-4" /> Take ownership
            </Button>
          </div>
        </FormFieldGroup>
        <FormFieldGroup label="Sponsor" hint={`Approved this agent for the business. Must be in ${teamName}.`} error={notInTeam('sponsor')}>
          {picker('sponsor', sponsor)}
        </FormFieldGroup>
        {dataClass && (
          <div className="flex flex-col items-start gap-2">
            <div className="w-full">
              <FormField id="governance-data-class" label="Data class" hint={classHint(dataClass, agent.toolIds.length)} error={classError}>
                <Select value={values.dataClass ?? ''} onValueChange={(v) => change('dataClass', v as DataClass)} disabled={fromTools === HIGHEST}>
                  <SelectTrigger id="governance-data-class" className="w-full" aria-invalid={!!classError}>
                    <SelectValue placeholder={emptyClass}>{fromTools === HIGHEST ? `${SENSITIVITY_LABEL[HIGHEST]}, from tools` : undefined}</SelectValue>
                  </SelectTrigger>
                  <SelectContent>
                    {SENSITIVITIES.map((c, i) => (
                      <SelectItem key={c} value={c} disabled={i < floor}>
                        {SENSITIVITY_LABEL[c]}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </FormField>
            </div>
            {dataClass.declared && values.dataClass && (
              <Button type="button" variant="ghost" onClick={() => change('dataClass', null)}>
                Clear class
              </Button>
            )}
          </div>
        )}
      </div>
    </DetailSheet>
  );
}
