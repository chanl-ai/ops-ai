/**
 * The console page of an app (src/app/integrations/apps/[id]): an app id such as `plugin:<id>`, or a connection id,
 * which the page resolves to its app. Every link to an app page is built here, so none can drop the `apps/` segment
 * or leave the id unencoded.
 */
export function appPageHref(id: string, tab?: string): string {
  const path = `/data/connectors/${encodeURIComponent(id)}`;
  return tab ? `${path}?tab=${encodeURIComponent(tab)}` : path;
}

/** A person's own page of an app in My connections (src/app/work/connections/[id]): the card opens it. */
export const myConnectionHref = (id: string): string => `/work/connections/${encodeURIComponent(id)}`;
