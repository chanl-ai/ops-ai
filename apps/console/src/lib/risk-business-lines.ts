/** The longest business line platform-service accepts. */
export const BUSINESS_LINE_MAX = 80;

/**
 * Why a typed business line is not added, or undefined. Names compare in any case here, so "Retail" and "retail" are
 * not both offered on a project; the server drops only exact repeats. The reason quotes the spelling already in the list.
 */
export function refuseBusinessLine(typed: string, lines: string[]): string | undefined {
  if (typed.length > BUSINESS_LINE_MAX) return `Use ${BUSINESS_LINE_MAX} characters or fewer.`;
  const same = lines.find((l) => l.toLowerCase() === typed.toLowerCase());
  return same ? `${same} is already in the list.` : undefined;
}

/** Whether the list on the page differs from the saved one: order counts, as a project's picker shows it in order. */
export const linesChanged = (draft: string[], saved: string[]) => draft.length !== saved.length || draft.some((l, i) => l !== saved[i]);
