import type { OpsApi } from './contract';
import type { SignInPolicy } from '@/lib/types/sign-in';
import { DEFAULT_USER_ID, DEMO_PASSWORD, DEMO_TOTP, USERS } from './mock/auth/seed';
import { createCasesOnlyHttp, createChatOnlyHttp, createHttpApi, createKnowledgeOnlyHttp, createRegistryOnlyHttp,
  createRegistryPromptVariables, createRegistryToolsDirectory, createRegistryToolsList, createToolsOnlyHttp } from './http';
import { createMockApi } from './mock';
import { knowledgeAddress } from '@/lib/push-request';
import { createMockAuthProvider } from './mock/auth';
import { createNoNotifications } from './notifications-none';
import { recordMockReads } from './sample-reads';
import { type Install, showsOnlyRealRecords, withoutUnservedRecords } from './unserved';
import type { AuthProvider } from '@/lib/auth/provider';
import { createFirebaseProvider } from '@/lib/auth/providers/firebase';
import { createOidcProvider } from '@/lib/auth/providers/oidc';
import { createPlatformProvider } from '@/lib/auth/providers/platform';
import { createPlatformAccessHttp } from './platform-access-http';
import { createPlatformApiKeysHttp, createPlatformOAuthHttp, createPlatformPoliciesHttp, createPlatformSignInProvidersHttp, createPlatformTeamsHttp, createPlatformWorkspaceTeamsHttp } from './platform-http';
import { createJobsHttp } from './jobs-http';
import { createDocumentsHttp, createExtractionsHttp, createLayoutsHttp } from './documents-http';
import { createFilesServiceHttp } from './files-service-http';
import { createModelsHttp } from './models-http';
import { createStorageHttp } from './storage-http';
import { createNoWritten, createWrittenHttp } from './written-http';
import { MOCKED_ROUTE, WRITTEN_CALLS, type WrittenCall } from './written-contract';
import { address } from './address';
import { setIdentitySource } from './request-identity';
import { clearChosenTeam } from './team-context';

/** Demo sign-in is offered by development builds and by production builds made with NEXT_PUBLIC_OPS_DEMO_SIGNIN=1 (cloud boxes). */
export const demoSignInOffered = process.env.NODE_ENV !== 'production' || process.env.NEXT_PUBLIC_OPS_DEMO_SIGNIN === '1';
const baseUrl = process.env.NEXT_PUBLIC_OPS_API_URL;
const chatUrl = address(process.env.NEXT_PUBLIC_OPS_CHAT_API_URL);
const casesUrl = address(process.env.NEXT_PUBLIC_OPS_CASES_API_URL);
const registryUrl = address(process.env.NEXT_PUBLIC_OPS_REGISTRY_API_URL);
const platformUrl = address(process.env.NEXT_PUBLIC_OPS_PLATFORM_API_URL);
const toolsUrl = address(process.env.NEXT_PUBLIC_OPS_TOOLS_API_URL);
const knowledgeUrl = address(process.env.NEXT_PUBLIC_OPS_KNOWLEDGE_API_URL);
const filesUrl = address(process.env.NEXT_PUBLIC_OPS_FILES_API_URL);
const documentsUrl = address(process.env.NEXT_PUBLIC_OPS_DOCUMENTS_API_URL);
const modelsUrl = address(process.env.NEXT_PUBLIC_OPS_MODELS_API_URL);
const embedUrl = address(process.env.NEXT_PUBLIC_OPS_EMBED_URL);
const authProviderName = process.env.NEXT_PUBLIC_AUTH_PROVIDER ?? 'mock';
/** The agents service's public address (it ends in /v1), as the Channels tab's API snippets name it. */
export const agentsApiUrl = (registryUrl ?? chatUrl ?? baseUrl ?? 'https://ops.example.com/v1').replace(/\/$/, '');
/** The knowledge service's public address (it ends in /v1), as a push source's sample request names it. */
export const knowledgeApiUrl = knowledgeAddress(knowledgeUrl, baseUrl);
const onPlatform = authProviderName === 'platform' && Boolean(platformUrl);
const onRealService = Boolean(chatUrl || casesUrl || registryUrl || toolsUrl || knowledgeUrl || (authProviderName === 'platform' && platformUrl));

const install: Install = { platformSignIn: onPlatform, oneGateway: Boolean(baseUrl) };

/**
 * Mock until a backend URL is configured; nothing outside this file knows which is in use.
 * NEXT_PUBLIC_OPS_API_URL: every area over HTTP. Each per-area URL points one area at the agents service and leaves
 * every other area as before, so the console can run against it before the rest of the backend exists:
 * NEXT_PUBLIC_OPS_CHAT_API_URL for chat, NEXT_PUBLIC_OPS_CASES_API_URL for the Cases runs and Reviews,
 * NEXT_PUBLIC_OPS_REGISTRY_API_URL for Agents and Workflows, NEXT_PUBLIC_OPS_TOOLS_API_URL for tool modules (tools-service),
 * NEXT_PUBLIC_OPS_KNOWLEDGE_API_URL for knowledge bases, sources and documents (kb-service),
 * NEXT_PUBLIC_OPS_FILES_API_URL for Files and storage settings (files-service),
 * NEXT_PUBLIC_OPS_DOCUMENTS_API_URL for document types (documents-service),
 * NEXT_PUBLIC_OPS_MODELS_API_URL for the account's model provider keys (models-service),
 * NEXT_PUBLIC_OPS_EMBED_URL for the embed app that serves the chat loader in snippets.
 */
function createApi(): OpsApi {
  const mock = baseUrl ? null : createMockApi();
  let api = mock ?? createHttpApi(baseUrl!);
  if (chatUrl) api = { ...api, chat: createChatOnlyHttp(chatUrl) };
  if (casesUrl) {
    const { runs, run, runState, startRun, startable, reviews } = createCasesOnlyHttp(casesUrl);
    api = { ...api, cases: { ...api.cases, runs, run, runState, startRun, startable }, reviews };
  }
  // The tool list is the registry's directory; tool writes have no route there and stay on the mock (createRegistryToolsList).
  if (registryUrl) api = { ...api, ...createRegistryOnlyHttp(registryUrl), tools: { ...api.tools, list: createRegistryToolsList(registryUrl), ...createRegistryToolsDirectory(registryUrl) } };
  // The instruction placeholders a run can fill come from agents-service; generation and lint stay on the mock.
  if (registryUrl) api = { ...api, prompts: { ...api.prompts, variables: createRegistryPromptVariables(registryUrl) } };
  // The chat loader and the iframe it opens are served by the embed app.
  if (embedUrl) api = { ...api, widgetDeployments: { ...api.widgetDeployments, scriptUrl: () => `${embedUrl.replace(/\/$/, '')}/embed/v1.js` } };
  if (toolsUrl) {
    // Activity (the tool-call log) is the gateway's own executions log; the audit log stays where it was.
    const { toolCalls, ...tools } = createToolsOnlyHttp(toolsUrl);
    api = { ...api, ...tools, governance: { ...api.governance, toolCalls } };
  }
  if (knowledgeUrl) api = { ...api, ...createKnowledgeOnlyHttp(knowledgeUrl) };
  if (filesUrl) api = { ...api, files: { ...api.files, ...createFilesServiceHttp(filesUrl), storage: createStorageHttp(filesUrl) } };
  if (filesUrl) api = { ...api, written: createWrittenHttp(filesUrl, documentsUrl) };
  else if (!baseUrl && onRealService) api = { ...api, written: createNoWritten() };
  if (modelsUrl) api = { ...api, ...createModelsHttp(modelsUrl) };
  if (documentsUrl) api = { ...api, files: { ...api.files, documentTypes: createDocumentsHttp(documentsUrl), extractions: createExtractionsHttp(documentsUrl), layouts: createLayoutsHttp(documentsUrl) } };
  // No service owns notifications yet: once any area is on a real service, the mock feed is not shown beside it.
  if (!baseUrl && onRealService) api = { ...api, notifications: createNoNotifications() };
  // Signed in through platform-service, the team switcher lists the person's own teams from it.
  if (onPlatform) {
    api = { ...api, jobs: createJobsHttp(), teams: createPlatformTeamsHttp(platformUrl!), workspacePolicies: createPlatformPoliciesHttp(platformUrl!), workspaceTeams: createPlatformWorkspaceTeamsHttp(platformUrl!), signInProviders: createPlatformSignInProvidersHttp(platformUrl!), oauth: createPlatformOAuthHttp(platformUrl!) };
    // Members, invitations and the audit log are platform-service's; accepting signs the person in there.
    const access = createPlatformAccessHttp(
      platformUrl!,
      (token, name, password) => {
        if (!authProvider.acceptInvite) throw new Error('This sign-in adapter cannot accept an invitation.');
        return authProvider.acceptInvite(token, name, password);
      },
      (email) => authProvider.signInOptions(email),
    );
    // The team's API keys are platform-service's, the one issuer of every key.
    api = { ...api, settings: { ...api.settings, members: access.members, apiKeys: createPlatformApiKeysHttp(platformUrl!) }, invites: access.invites, governance: { ...api.governance, audit: access.audit } };
  }
  // No service answers the pick lists or the records search yet: real people get none instead of the sample ones.
  api = withoutUnservedRecords(api, install);
  // Beside real services, every read still answered by the mock is recorded with the page it was made on, so the
  // page says it shows sample data even when the table below calls its prefix served (lib/api/sample-reads.ts).
  if (mock && onRealService) api = recordMockReads(api, mock);
  return api;
}
export const api: OpsApi = createApi();

/** The sample console: development or a demo build, with no service behind any area. */
export const sampleConsole = demoSignInOffered && !baseUrl && !onRealService && !filesUrl;
/** A call with no route yet is made only on the sample console, so a screen on real services reads as it did. */
export const writtenCallOn = (call: WrittenCall) => sampleConsole || WRITTEN_CALLS[call] !== MOCKED_ROUTE;
/** Answered by sample data for want of a route, so the screen says so and a write says nothing was saved. */
export const writtenCallMocked = (call: WrittenCall) => sampleConsole && WRITTEN_CALLS[call] === MOCKED_ROUTE;

/**
 * The workspace sign-in policy the app shell reads (sign-in, sign-up, the MFA guard, re-authentication). No route on
 * platform-service serves one: it answers each email's methods itself (`authProvider.signInOptions`), offers no
 * self sign-up, and its adapter enrols no MFA, so on that stack the shell reads none and every reader falls back to
 * those answers, and Settings > Sign-in leaves out its sample sections (`onlyRealRecords`).
 */
export const readShellSignInPolicy = (): Promise<SignInPolicy | null> => (onPlatform ? Promise.resolve(null) : api.signInPolicy.get());

/**
 * Each area's pages and the service URL that serves them, so the console can mark the pages still on sample data as
 * Preview while real services answer beside them. A page is Preview when its longest matching prefix names an area
 * whose URL is unset; a path matching no prefix (dev pages, auth) is never marked. Nothing is marked on the all-mock
 * stack, where every page is sample data and a badge on a few would say the rest are not, nor when every area is over
 * HTTP. A new page belongs in this table with the URL that serves it, or it reads as real.
 */
const AREAS: { prefix: string; served: boolean }[] = [
  { prefix: '/build/agents', served: Boolean(registryUrl) },
  { prefix: '/build/workflows', served: Boolean(registryUrl) },
  // A members-only hosted form reads agents-service's /v1/forms/{slug}/members.
  { prefix: '/forms', served: Boolean(registryUrl) },
  // The run list (moved from Cases) reads the runs service.
  { prefix: '/build/runs', served: Boolean(casesUrl) },
  // Cases are agents-service's /v1/cases.
  { prefix: '/work/cases', served: Boolean(registryUrl) },
  // Written documents are files-service's /v1/files/written.
  { prefix: '/work/library', served: Boolean(filesUrl) },
  { prefix: '/build/channels', served: Boolean(registryUrl) },
  // MCP links are tools-service's /v1/mcp-links.
  { prefix: '/build/channels/mcp', served: Boolean(toolsUrl) },
  { prefix: '/build/skills', served: Boolean(registryUrl) },
  { prefix: '/build/guardrails', served: Boolean(registryUrl) },
  { prefix: '/build/widgets', served: Boolean(registryUrl) },
  // Activity is agents-service's one list (/v1/activity).
  { prefix: '/govern/activity', served: Boolean(registryUrl) },
  // Background processes are agents-service's /v1/background.
  { prefix: '/govern/activity/background', served: Boolean(registryUrl) },
  // Jobs are platform-service's one list (/v1/jobs).
  { prefix: '/work/jobs', served: onPlatform },
  { prefix: '/data/tools', served: Boolean(toolsUrl) },
  { prefix: '/settings/egress', served: Boolean(toolsUrl) },
  { prefix: '/settings/security/egress', served: Boolean(toolsUrl) },
  { prefix: '/settings/secrets', served: Boolean(toolsUrl) },
  { prefix: '/data/secrets', served: Boolean(toolsUrl) },
  { prefix: '/data/knowledge', served: Boolean(knowledgeUrl) },
  // A source's page sits under Connections but its data and settings are kb-service's.
  { prefix: '/data/sources', served: Boolean(knowledgeUrl) },
  { prefix: '/chat', served: Boolean(chatUrl) },
  { prefix: '/work/tasks', served: Boolean(casesUrl) },
  // Gate policies are not part of the cases service's routes: they stay on the mock while the queue is real.
  { prefix: '/settings/policies/gates', served: false },
  { prefix: '/settings/storage', served: Boolean(filesUrl) },
  { prefix: '/settings/workspace/storage', served: Boolean(filesUrl) },
  { prefix: '/settings/workspace/storage', served: Boolean(filesUrl) },
  { prefix: '/settings/workspace/model-providers', served: Boolean(modelsUrl) },
  // Only the single gateway answers usage; the per-service stack reads it from the mock.
  { prefix: '/settings/workspace/usage', served: Boolean(baseUrl) },
  { prefix: '/data/files', served: Boolean(filesUrl) },
  { prefix: '/data/document-types', served: Boolean(documentsUrl) },
  { prefix: '/govern/access', served: onPlatform },
  // The Risk area reads platform-service's /v1/risk routes; its own badge says when their answer is sample data.
  { prefix: '/risk', served: Boolean(platformUrl) },
  // Tool access lists tools-service's grants.
  { prefix: '/govern/access/tool-access', served: Boolean(toolsUrl) },
  { prefix: '/govern/activity/audit', served: onPlatform },
  // My account is GET /v1/me on platform-service; its security and connections pages are still sample data.
  { prefix: '/settings/account', served: onPlatform },
  { prefix: '/settings/account/security', served: false },
  { prefix: '/settings/account/connections', served: false },
  { prefix: '/settings/account/memory', served: Boolean(chatUrl) },
  // A person's own sign-ins, a connection's sign-in setting and the sign-in pages are tools-service's.
  { prefix: '/work/connections', served: Boolean(toolsUrl) },
  { prefix: '/connections', served: Boolean(toolsUrl) },
  { prefix: '/settings/members', served: onPlatform },
  { prefix: '/settings/policies', served: onPlatform },
  { prefix: '/govern/policies', served: onPlatform },
  { prefix: '/settings/security/sign-in', served: onPlatform },
  // The home page's counts are agents-service's /v1/overview; matched exactly, so it marks no other page.
  { prefix: '/', served: Boolean(registryUrl) },
  // No service owns these yet.
  { prefix: '/deployments', served: false },
  // The govern evals page reads agents-service's /v1/assurance.
  { prefix: '/govern/evals', served: Boolean(registryUrl) },
  // The AI inventory is platform-service's risk projects.
  { prefix: '/govern/models', served: Boolean(platformUrl) },
  { prefix: '/data/connectors', served: false },
  { prefix: '/sources', served: false },
  { prefix: '/connect', served: false },
  { prefix: '/data/wiki', served: false },
  { prefix: '/prompt-blocks', served: false },
  { prefix: '/account', served: false },
  { prefix: '/settings', served: false },
];
/** The team's API keys are platform-service's; without it the keys page draws sample ones and says so. */
export const apiKeysOnService = onPlatform || Boolean(baseUrl);
/** Workspace policies are platform-service's; without it the page draws sample ones and says so. */
export const policiesOnService = onPlatform || Boolean(baseUrl);
/** Sources and their settings are kb-service's once its URL (or the all-HTTP URL) is set; otherwise the mock's. */
export const knowledgeOnService = Boolean(knowledgeUrl || baseUrl);
/** Files on files-service, which does not set retention or export evidence yet; the Files page hides those actions. */
export const filesOnService = Boolean(filesUrl) && !baseUrl;
/** A signed form link opens on the embed app; without its origin Share as a form is members-only. */
export const publicFormPage = Boolean(embedUrl);
/** The embed app's origin, where a link form's page is served; undefined when the install has none. */
export const embedPageOrigin = embedUrl?.replace(/\/$/, '');
/** What's new and Coming next as the build read them (next.config.ts); lib/changelog.ts parses them. */
export const changelogSource = process.env.OPS_CHANGELOG ?? '[]';
export const roadmapSource = process.env.OPS_ROADMAP ?? '[]';
// The commit this console was built from and its release tag, if it has one (next.config.ts; lib/version.ts words them).
export const buildTag = process.env.NEXT_PUBLIC_OPS_VERSION;
export const buildCommit = process.env.NEXT_PUBLIC_OPS_COMMIT;
export const buildBranch = process.env.NEXT_PUBLIC_OPS_BRANCH;
/** NEXT_PUBLIC_OPS_CACHE=off: the console saves nothing to the browser (lib/query-cache.ts). */
export const cacheSetting = process.env.NEXT_PUBLIC_OPS_CACHE;
/** Every console call is answered for a team, so its queries wait for one (hooks/team-query.ts); the embed has none. */
export const queriesNeedTeam = true;
/** Invitations on platform-service go to the team in the request header and take no team of their own. */
export const invitesToCurrentTeam = onPlatform;
/** People sign in for real and no gateway answers every area: a control or section with only sample data behind it is not drawn. */
export const onlyRealRecords = showsOnlyRealRecords(install);

export function isPreviewPath(pathname: string): boolean {
  if (baseUrl || !onRealService) return false;
  // The Connections catalog and each app's page read tools-service; a connection's older pages under it
  // stay sample data until they move.
  if (pathname === '/data/connectors' || pathname.startsWith('/data/connectors/')) return false;
  const under = (prefix: string) => (prefix === '/' ? pathname === '/' : pathname === prefix || pathname.startsWith(`${prefix}/`));
  const area = AREAS.filter((a) => under(a.prefix)).sort((x, y) => y.prefix.length - x.prefix.length)[0];
  return !!area && !area.served;
}


/**
 * The default demo sign-in when the mock adapter is in use: the default account's email and password plus the
 * authenticator code, so a local session needs no typing. Real adapters get null; the values never leave the mock.
 */
export function demoAccount(): { name: string; email: string; password: string; code: string } | null {
  if (authProviderName !== 'mock') return null;
  const account = USERS.find((u) => u.id === DEFAULT_USER_ID);
  return account ? { name: account.name, email: account.email, password: DEMO_PASSWORD, code: DEMO_TOTP } : null;
}

function createAuthProvider(): AuthProvider {
  if (authProviderName === 'platform') {
    if (!platformUrl) throw new Error('NEXT_PUBLIC_AUTH_PROVIDER=platform needs NEXT_PUBLIC_OPS_PLATFORM_API_URL, the platform-service URL.');
    const platform = createPlatformProvider(platformUrl);
    // Every service call then carries the signed-in person's access token and one of their teams.
    setIdentitySource({ current: platform.identity, renew: platform.renew });
    // A team picked by the last person in this tab is not the next person's.
    platform.onSessionChange((s) => s === null && clearChosenTeam());
    return platform;
  }
  if (authProviderName === 'oidc') return createOidcProvider();
  if (authProviderName === 'firebase') return createFirebaseProvider();
  return createMockAuthProvider({ stepUpUrl: casesUrl ?? chatUrl });
}

/**
 * How people sign in: one adapter picked by NEXT_PUBLIC_AUTH_PROVIDER (mock, platform, oidc or firebase; mock by
 * default). Read here because this is the only file that reads env; the console reaches it through `@/lib/auth`.
 * platform signs in against platform-service (NEXT_PUBLIC_OPS_PLATFORM_API_URL) and is the only adapter whose calls
 * carry a bearer token. The mock adapter mints step-ups from the agents service when chat or cases point at it,
 * since that service verifies them.
 */
export const authProvider: AuthProvider = createAuthProvider();

export { ApiError, type Lookups, type OpsApi, SOMEONE_ELSES } from './contract';
export { currentTeamId, DEFAULT_TEAM_ID, ownTeamId, setCurrentTeamId, teamStore } from './team-context';

/** A demo can show another organisation's name and mark without a code change: both come from the console's own
 * env (gitignored .env.local), never from the repo. Unset, the workspace's own name and the team icon are shown. */
export const brand = {
  name: process.env.NEXT_PUBLIC_BRAND_NAME || undefined,
  logo: process.env.NEXT_PUBLIC_BRAND_LOGO || undefined,
};

/** The Feedback button in development: `1` when `make up` found the ui-feedback collector running. */
export const uiFeedback = process.env.NEXT_PUBLIC_UI_FEEDBACK;
/** Each service's address as the console is told it, for the generated SDK client (lib/api/ops-sdk.ts). */
export const serviceUrls = {
  platform: platformUrl,
  agents: registryUrl,
  tools: toolsUrl,
  kb: knowledgeUrl,
  files: filesUrl,
  documents: documentsUrl,
} as const;

/**
 * The release switches a changelog entry may name (lib/changelog.ts): an entry for a feature behind one shows in What's
 * new only while it is on. Each is read by its full name, as Next inlines only a literal `process.env.NEXT_PUBLIC_*`
 * reference; scripts/changelog-check.mjs keeps the same names. Empty: a shipped feature has no switch.
 */
export const releaseSwitches: Readonly<Record<string, boolean>> = {};

/** The colours this environment sets, read at each call: one build serves every environment (app/theme.css/route.ts). */
export const colourSettings = () => ({ theme: process.env.OPS_THEME, primary: process.env.OPS_BRAND_PRIMARY, primaryDark: process.env.OPS_BRAND_PRIMARY_DARK });
