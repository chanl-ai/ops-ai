import type { Ref } from '@/lib/types/references';

/** The brief stores a list heading (Hand off when, Never) as strings; the text editor writes it as bullet lines. */
export const listToText = (items: string[]): string => items.map((i) => `- ${i}`).join('\n');

/** Each non-empty line is one item; a bullet or number the editor wrote in front of it is not part of the item. */
export const textToList = (text: string): string[] =>
  text
    .split('\n')
    .map((line) => line.trim().replace(/^(?:[-*+]|\d+[.)])\s+/, ''))
    .filter((line) => line !== '');

/** Every band reports the mentions the team lacks on its own; the page needs them all, each once. */
export function mergeMissing(reports: Record<string, Ref[]>): Ref[] {
  const found = new Map<string, Ref>();
  for (const refs of Object.values(reports)) for (const r of refs) found.set(`${r.kind}:${r.id}`, r);
  return [...found.values()];
}

/** What Add section shows of the workspace's list query. `isLoading`, not `isPending`: a query held back for a person without agents.view stays pending for good. */
export function addSectionState(q: { isLoading: boolean; isError: boolean; refetch: () => unknown }): { loading: boolean; error: boolean; retry: () => void } {
  return { loading: q.isLoading, error: q.isError, retry: () => void q.refetch() };
}
