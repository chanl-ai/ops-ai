'use client';

import Link from 'next/link';

import type { PublishBlocker } from '@/lib/types/references';

const OWNER_KINDS: ReadonlySet<string> = new Set(['owner_missing', 'owner_left', 'owner_setting_unread']);
export const isOwnerProblem = (kind: string) => OWNER_KINDS.has(kind);
/** A problem that setting an owner fixes; an unread setting has nothing to fix. */
export const setsOwner = (kind: string) => kind === 'owner_missing' || kind === 'owner_left';

/** What a reviewer does about an approval the owner rule refused: the builder sets an owner, or they try again. */
export function OwnerRefusal({ problems, agentId }: { problems: PublishBlocker[]; agentId?: string }) {
  if (!problems.some((p) => setsOwner(p.kind))) return problems.length ? <p>The team’s owner setting could not be read just now; try approving again in a moment.</p> : null;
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
