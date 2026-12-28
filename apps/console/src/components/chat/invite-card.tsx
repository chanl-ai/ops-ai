'use client';

import { ToolCallCard } from '@/components/chat/tool-call-card';
import { KindView } from '@/components/chat/widgets/kind-view';
import { FieldRow } from '@/components/shared/field-row';
import { Skeleton } from '@/components/ui/skeleton';
import { useMemberAddresses } from '@/hooks/member-addresses';
import { type InviteAnswer, invitees, inviteFields } from '@/lib/invite-answer';
import type { ToolCall } from '@/lib/types/chat';

/**
 * An invite made from chat: who was invited as what, who was not and why, and where a link is had; the opened step
 * says the same. The answer names people by member id with their email masked. The person who asked (`asker`) reads
 * the addresses from the team's people with their own rights; any other reader reads that they are hidden.
 */
export function InviteCard({ call, answer, asker }: { call: ToolCall; answer: InviteAnswer; asker: boolean }) {
  const people = useMemberAddresses(invitees(answer, asker));
  if (people.isLoading) return <Skeleton className="h-32 w-full rounded-xl" data-testid="invite-card-loading" />;
  const fields = inviteFields(answer, people.data ?? new Map());
  return (
    <div className="flex flex-col gap-2" data-testid="invite-card">
      <KindView node={{ type: 'entity', title: call.label ?? 'Invite people', fields }} />
      <ToolCallCard
        call={{
          ...call,
          output: (
            <div className="p-3">
              {fields.map((f) => (
                <FieldRow key={f.label} label={f.label} value={f.value} wrap />
              ))}
            </div>
          ),
        }}
      />
    </div>
  );
}
