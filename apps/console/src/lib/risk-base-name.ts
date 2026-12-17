/** Whether a knowledge base is a risk base by its name: a project's own ("Risk: <name>") or the team's Policy library. */
export const isRiskBaseName = (name: string): boolean => name.startsWith('Risk: ') || name === 'Policy library';
