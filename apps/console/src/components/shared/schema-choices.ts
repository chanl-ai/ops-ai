const upper = (v: string) => v.charAt(0).toUpperCase() + v.slice(1);

/**
 * A field's choices with the words to show for each: JSON Schema's `oneOf` of `{ const, title }` names each option,
 * and a plain `enum` value shows as written with a capital first letter. A setting that also takes a path (`anyOf`
 * of the choices and `$.…`) lists the choices.
 */
export function schemaChoices(schema: { enum?: unknown[]; oneOf?: { const?: unknown; title?: string }[]; anyOf?: { enum?: unknown[] }[] }): { value: string; label: string }[] {
  const titled = (schema.oneOf ?? []).filter((o) => o.const !== undefined);
  if (titled.length) return titled.map((o) => ({ value: String(o.const), label: o.title ?? upper(String(o.const)) }));
  return (schema.enum ?? schema.anyOf?.find((s) => s.enum)?.enum ?? []).map((v) => ({ value: String(v), label: upper(String(v)) }));
}
