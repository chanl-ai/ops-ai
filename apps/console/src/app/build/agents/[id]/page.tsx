import { redirect } from 'next/navigation';

const TABS = ['instructions', 'tools', 'knowledge', 'loop', 'helpers', 'evals', 'channels', 'versions', 'settings', 'usage'];

/** The bare address opens Instructions; an older `?tab=` link opens its tab's own address, and Limits is now on Settings. */
export default async function AgentIndex({ params, searchParams }: { params: Promise<{ id: string }>; searchParams: Promise<{ tab?: string }> }) {
  const { id } = await params;
  const { tab } = await searchParams;
  const to = tab === 'limits' ? 'settings' : tab && TABS.includes(tab) ? tab : 'instructions';
  redirect(`/build/agents/${id}/${to}`);
}
