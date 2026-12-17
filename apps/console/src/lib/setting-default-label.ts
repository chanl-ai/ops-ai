/** One option of a choice setting, as the policy list serves it. */
export interface DefaultChoice {
  value: string;
  title: string;
}

/**
 * A setting's default as a person reads it. A default that is a per-team map has no single value to show (document
 * policies serve `{}` as the default of a choice), so it reads "Not set" instead of printing the object.
 */
export function settingDefaultLabel(value: unknown, choices?: readonly DefaultChoice[]): string {
  if (value === null || value === undefined) return 'None';
  if (typeof value === 'boolean') return value ? 'On' : 'Off';
  if (Array.isArray(value)) return value.length ? value.map(String).join(', ') : 'None';
  if (typeof value === 'object') return 'Not set';
  return choices?.find((c) => c.value === String(value))?.title ?? String(value);
}
