import type { Lookups, OpsApi } from './contract';

/** What decides it, both read in index.ts: whether people sign in on platform-service, and whether one gateway answers every area. */
export interface Install {
  platformSignIn: boolean;
  oneGateway: boolean;
}

const NO_LOOKUPS: Lookups = {
  owners: [],
  models: [],
  reviewerGroups: [],
  reviewers: [],
  slaOptions: [],
  collections: [],
  systems: [],
  workflows: [],
  currentUser: { name: '', email: '' },
  workspace: { name: '', environment: '' },
};

/** True where real people sign in and no gateway answers the areas below, so a sample person or record would read as theirs. */
export const showsOnlyRealRecords = ({ platformSignIn, oneGateway }: Install): boolean => platformSignIn && !oneGateway;

/**
 * `api` with the pick lists and the records search answered empty where no service answers them for real people. Every
 * other install keeps what it had: a gateway's own answers, or the sample data of a console with no services.
 */
export function withoutUnservedRecords<T extends Pick<OpsApi, 'lookups' | 'search'>>(api: T, install: Install): T {
  if (!showsOnlyRealRecords(install)) return api;
  return {
    ...api,
    lookups: { get: async () => NO_LOOKUPS },
    search: { query: async (query: string) => ({ query, groups: [] }), recent: async () => [], visit: async () => undefined },
  };
}
