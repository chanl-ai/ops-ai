const same = (a: unknown, b: unknown) => JSON.stringify(a) === JSON.stringify(b);
/** A list input as it is saved: each row trimmed, and a row left blank dropped. */
const rows = (v: unknown) => (Array.isArray(v) ? v.map((x) => (typeof x === 'string' ? x.trim() : x)).filter((x) => x !== '') : v);

/**
 * The plugin source values a Settings save sends: only the inputs that differ from what is saved, with the blank rows
 * of a list (a cleared pattern) dropped first. Undefined when nothing differs, so a blank row alone saves nothing.
 */
export function changedValues(values: Record<string, unknown>, saved: Record<string, unknown>): Record<string, unknown> | undefined {
  const out = Object.fromEntries(
    Object.entries(values)
      .map(([k, v]) => [k, rows(v)] as const)
      .filter(([k, v]) => !same(v, rows(saved[k]))),
  );
  return Object.keys(out).length ? out : undefined;
}
