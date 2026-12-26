'use client';

import Link from 'next/link';

import type { PublishBlocker } from '@/lib/types/references';

export const isOwnerProblem = (kind: string) => kind.startsWith('owner_');
/** A problem that setting an owner fixes; any other owner problem, such as one the service could not read, has no action. */
export const setsOwner = (kind: string) => kind === 'owner_missing' || kind === 'owner_left';

/** What a reviewer does about an approval the owner rule refused: the builder sets an owner, or the service says why. */
export function OwnerRefusal({ problems, agentId }: { problems: PublishBlocker[]; agentId?: string }) {
  if (!problems.some((p) => setsOwner(p.kind))) return problems.map((p) => <p key={p.kind}>{p.message}</p>);
  return (
    <>
      <p>Ask the builder to set an owner, then approve again.</p>
      {agentId && (
        <Link href={`/build/agents/${agentId}`} className="inline-flex min-h-9 items-center self-start text-primary underline-offset-4 hover:underline">
          Open the agent
        </Link>
      )}
    </>
  );
}
