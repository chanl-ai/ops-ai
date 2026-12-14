/** The longest business line platform-service accepts. */
export const BUSINESS_LINE_MAX = 80;

/**
 * Why a typed business line is not added, or undefined. Names compare in any case, as the server keeps one spelling of
 * a line, and the reason quotes the spelling already in the list so the person sees what it clashes with.
 */
export function refuseBusinessLine(typed: string, lines: string[]): string | undefined {
  if (typed.length > BUSINESS_LINE_MAX) return `Use ${BUSINESS_LINE_MAX} characters or fewer.`;
  const same = lines.find((l) => l.toLowerCase() === typed.toLowerCase());
  return same ? `${same} is already in the list.` : undefined;
}

/** Whether the list on the page differs from the saved one: order counts, as a project's picker shows it in order. */
export const linesChanged = (draft: string[], saved: string[]) => draft.length !== saved.length || draft.some((l, i) => l !== saved[i]);
