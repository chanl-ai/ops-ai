import { redirect } from 'next/navigation';

/** Limits moved onto the Settings tab; an old link lands there. */
export default async function Page({ params }: { params: Promise<{ id: string }> }) {
  redirect(`/build/agents/${(await params).id}/settings`);
}
