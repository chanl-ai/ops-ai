'use client';

import { RecordActions } from '@/components/shared/record-actions';
import { useWorkspaceIdentity } from '@/hooks/me-queries';
import { ReviewNotice } from '@/components/shared/review-notice';
import { SaveState } from '@/components/shared/save-state';
import * as React from 'react';
import Link from 'next/link';

import { AgentHelpersTab } from './helpers-tab';
import { AgentLoopTab } from './loop-tab';
import { useParams, usePathname, useRouter } from 'next/navigation';
import { ArrowLeft, Bot, CircleAlert, FlaskConical, Hourglass, Info, MoreHorizontal, Pause, Play, RefreshCw, Rocket, Send, Sparkles, Star, Trash2, Users } from 'lucide-react';
import { toast } from 'sonner';

import {
  type AgentDraft,
  changedSections,
  limitErrors,
  draftOf,
  followLimits,
  followPins,
  GuardrailsSection,
  AgentJobField,
  InstructionsSection,
  KnowledgeSection,
  WidgetsSection,
  LimitsSection,
  RecentRunsCard,
  ToolsSection,
  UsedInCard,
} from '@/components/agents/agent-settings';
import { AgentBriefEditor, legacyBrief, MoveIntoBrief } from '@/components/agents/agent-brief-editor';
import { AgentGovernanceLine } from '@/components/agents/agent-governance';
import { AgentModelButton } from '@/components/agents/agent-model-dialog';
import { AgentModelLimitsSection } from '@/components/agents/agent-model-limits-section';
import { AgentCompareView } from '@/components/agents/test-compare';
import { AgentUsesLink } from '@/components/agents/agent-uses-line';
import { AgentVersionsView } from '@/components/agents/agent-versions-view';
import { ViewPromptDialog } from '@/components/agents/view-prompt-dialog';
import { EditableTitle } from '@/components/shared/editable-title';
import { PromptModeDialogs } from '@/components/agents/prompt-mode-dialogs';
import { MemorySection } from '@/components/agents/memory-section';
import { RequestAgentPublishDialog } from '@/components/agents/request-agent-publish-dialog';
import { useSendMessage } from '@/hooks/chat-queries';
import { useAddReference } from '@/hooks/references-queries';
import type { BriefBandsHandle } from '@/components/agents/brief-bands';
import { keptEdits, keptEditsByGroup } from '@/lib/kept-edits';
import { type ToolUseProblems, toolUseProblems } from '@/lib/tool-use';
import { LeaveGuard } from '@/components/shared/leave-guard';
import { sameValue } from '@/lib/autosave';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import type { AgentBrief, PromptMode } from '@/lib/types/domain';
import type { PublishBlocker } from '@/lib/types/references';
import { AgentTestPanel } from '@/components/agents/agent-test-panel';
import { LivePlacesPanel } from '@/components/channels/hub/live-places';
import { AgentChannels } from '@/components/agents/agent-channels';
import { SkillMenuSection } from '@/components/agents/skill-menu-section';
import { MakeDefaultAgentDialog } from '@/components/chat/make-default-agent';
import { AgentSkillsSection, type AttachFilter } from '@/components/skills/agent-skills-section';
import { useAgentSkills, useAttachSkill, useDetachSkill } from '@/hooks/skill-queries';
import { EvalsTab } from './evals-tab';
import { DraftBriefDialog } from '@/components/agents/draft-brief-dialog';

import { useInstructionsAssist } from './instructions-assist';
import { useAgentAutosave } from './use-agent-autosave';
import { GovernanceSheet } from './governance-sheet';
import { WidgetEmbeds } from '@/components/deployments/widget-embed';
import { PageLayout } from '@/components/page-layout';
import { PhoneIconTip, PhoneLabel } from '@/components/shared/phone-icon-tip';
import { RouteTabs } from '@/components/shared/route-tabs';
import { BuilderFieldset, ReadOnlyNotice } from '@/components/shared/builder-only';
import { DangerZone } from '@/components/shared/danger-zone';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { EmptyState } from '@/components/shared/empty-state';
import { QueryError } from '@/components/shared/query-states';
import { RecordSkeleton } from '@/components/shared/record-skeleton';
import { LockedReason } from '@/components/shared/locked-reason';
import { announcePublish } from '@/components/shared/publish-result';
import { AgentAvailabilityBadge, AgentVersionBadge } from '@/components/status-badges';
import { Button } from '@/components/ui/button';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import {
  useAgent,
  useAgentPaused,
  useAgentPublishCheck,
  useAgentPublishPreview,
  useAgentRuns,
  useAgentVersions,
  useDeleteAgent,
  useModelAliases,
  useRequestAgentPublish,
  useReview,
  useDiscardAgentDraft,
  useRestoreAgent,
  useChangeAgentKnowledge,
  useChangeAgentTools,
  useGrantableTools,
  useUpdateAgent,
} from '@/hooks/queries';
import { useCanSetDefaultAgent, useDefaultAgent } from '@/hooks/chat-queries';
import { useCanBuild } from '@/hooks/me-queries';
import { useWidgetDeployments, useWidgetScriptUrl } from '@/hooks/widget-deployment-queries';
import { deleteBlockers, workflowsRunning } from '@/lib/agent-use';
import { relativeTime } from '@/lib/format';
import { useTeamsNamed } from '@/hooks/use-team';
import { teamLabel } from '@/components/shared/team-name';
import type { Agent } from '@/lib/types/domain';
import { SplitView } from '@/components/shared/setting/split-view';
import { DraftPartButton } from '@/components/agents/draft-part-sheet';
import type { PartName } from '@/hooks/agent-draft-queries';

/**
 * Each tab is its own address under /build/agents/[id], one part of the spec each; Compare is a page under Versions.
 * Usage is a page linked from Settings, not a tab, and the limits address redirects to Settings.
 */
const TABS = ['instructions', 'tools', 'knowledge', 'loop', 'helpers', 'evals', 'channels', 'versions', 'settings', 'usage'] as const;
type Tab = (typeof TABS)[number];
const TAB_LABELS: [Exclude<Tab, 'usage'>, string][] = [
  ['instructions', 'Instructions'],
  ['tools', 'Tools'],
  ['knowledge', 'Knowledge'],
  ['loop', 'Loop'],
  ['helpers', 'Helpers'],
  ['evals', 'Evals'],
  ['channels', 'Channels'],
  ['versions', 'Versions'],
  ['settings', 'Settings'],
];
const tabOf = (pathname: string): { tab: Tab; compare: boolean } => {
  const [, , , , seg, sub] = pathname.split('/');
  return { tab: (TABS as readonly string[]).includes(seg) ? (seg as Tab) : 'instructions', compare: seg === 'versions' && sub === 'compare' };
};

function AgentErrorState({ onRetry, retrying, error }: { onRetry: () => void; retrying: boolean; error: unknown }) {
  return (
    <div className="flex flex-col gap-6 px-6 py-6 lg:px-8">
      <Button variant="ghost" size="sm" className="self-start" asChild>
        <a href="/build/agents">
          <ArrowLeft className="size-4" /> Agents
        </a>
      </Button>
      <QueryError what="this agent" onRetry={onRetry} retrying={retrying} error={error} back={{ label: 'Back to agents', href: '/build/agents' }} />
    </div>
  );
}

/**
 * Agent settings. An agent is configuration that workflows borrow, so the page is one form: every section
 * edits a shared draft and Save records it as a new version. Workflows keep the version they were published with.
 */
/** The workflows that use the agent besides its own one-step workflow, which publishes with it. */
const others = (a: Agent) => a.usedIn.filter((u) => !u.own);

export function AgentPageRoot() {
  const { id } = useParams<{ id: string }>();
  const query = useAgent(id);
  if (query.isPending) return <RecordSkeleton railSide="right" />;
  if (query.isError)
    return <AgentErrorState onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} />;
  // Keyed by id only: a save can open a new draft version, and a remount then would drop edits made while it was in flight.
  return <AgentSettingsPage key={query.data.id} agent={query.data} />;
}

const NO_TOOL_PROBLEMS: ToolUseProblems = { pins: {} };

const DRAFTABLE: Partial<Record<Tab, { part: PartName; label: string }>> = {
  tools: { part: 'tools', label: 'Tools' },
  knowledge: { part: 'knowledge', label: 'Knowledge' },
  helpers: { part: 'helpers', label: 'Helpers' },
  evals: { part: 'tests', label: 'Evals' },
};

function AgentSettingsPage({ agent }: { agent: Agent }) {
  const router = useRouter();
  const tools = useGrantableTools();
  const modelAliases = useModelAliases();
  const teamName = teamLabel(agent.teamId, useTeamsNamed([agent.teamId]));
  const versions = useAgentVersions(agent.id);
  const runs = useAgentRuns(agent.id);
  const update = useUpdateAgent(agent.id);
  const changeTools = useChangeAgentTools(agent.id);
  const changeKnowledge = useChangeAgentKnowledge(agent.id);
  const setPaused = useAgentPaused(agent.id);
  const restore = useRestoreAgent(agent.id);
  const discard = useDiscardAgentDraft(agent.id);
  const requestPublish = useRequestAgentPublish(agent.id);
  const me = useWorkspaceIdentity()?.user.email;
  const [publishOpen, setPublishOpen] = React.useState(false);
  const [deployOpen, setDeployOpen] = React.useState(false);
  const [governanceOpen, setGovernanceOpen] = React.useState(false);
  // The control that opened the owner sheet, which takes focus back when it closes.
  const governanceOpener = React.useRef<HTMLElement | null>(null);
  const editGovernance = () => {
    governanceOpener.current = document.activeElement as HTMLElement | null;
    setGovernanceOpen(true);
  };
  const widgetScriptUrl = useWidgetScriptUrl();
  const embeds = useWidgetDeployments(agent.id);
  // The newest version's state decides the header: a draft offers Request publish, one in review links to it.
  const newest = versions.data?.find((v) => v.version === agent.version);
  const remove = useDeleteAgent();
  const skills = useAgentSkills(agent.id);
  const attachSkill = useAttachSkill(agent.id);
  const detachSkill = useDetachSkill(agent.id);
  const pathname = usePathname();
  const { tab, compare } = tabOf(pathname);
  const specTab = tab === 'loop' || tab === 'helpers';
  const setTab = (t: Tab) => router.push(`/build/agents/${agent.id}/${t}`, { scroll: false });

  const saved = React.useMemo(() => draftOf(agent), [agent]);
  const [draft, setDraft] = React.useState<AgentDraft>(saved);
  // A newer copy of the agent (a refetch after a cached first paint, a change made elsewhere, another person's save
  // read again) moves every field the draft has not edited. Left stale, those fields differ from `saved`, and autosave
  // would write the old values back over the newer copy.
  const savedBefore = React.useRef(saved);
  React.useEffect(() => {
    const before = savedBefore.current;
    savedBefore.current = saved;
    // Limits, guardrails and the other grouped settings move setting by setting. A grant removed elsewhere takes its pin
    // with it, so an edit that still pins it cannot make the next save refused.
    if (before !== saved) setDraft((d) => followPins(keptEditsByGroup(before, d, saved), agent.toolIds));
  }, [saved, agent.toolIds]);
  const set =<K extends keyof AgentDraft>(k: K, v: AgentDraft[K]) => setDraft((d) => followLimits({ ...d, [k]: v }, agent.toolIds, agent.collections));
  // The prompt is a brief unless the builder switched to plain text. A legacy agent (no brief) shows its job line as
  // Purpose and its instructions as How to answer, and stays as it is until a brief field is edited.
  const mode: PromptMode = agent.promptMode === 'full' ? 'full' : 'brief';
  const [briefEdit, setBriefEdit] = React.useState<AgentBrief | null>(null);
  const briefSaved = React.useMemo(() => agent.brief ?? legacyBrief(agent), [agent]);
  // The brief is saved whole, so an edited brief is moved onto a newer copy the same way: the fields this person
  // changed keep their text and the rest take the newer copy's. Left whole, the next save would send the other
  // person's fields back as they were before their edit.
  const briefBefore = React.useRef(briefSaved);
  React.useEffect(() => {
    const before = briefBefore.current;
    briefBefore.current = briefSaved;
    if (!sameValue(before, briefSaved)) setBriefEdit((b) => b && keptEdits(before, b, briefSaved));
  }, [briefSaved]);
  const brief = briefEdit ?? briefSaved;
  const [draftOpen, setDraftOpen] = React.useState(false);
  const briefDirty = briefEdit !== null && !sameValue(briefEdit, agent.brief ?? null);
  const purposeMissing = mode === 'brief' && briefDirty && !briefEdit!.purpose.trim();
  const errors = { name: draft.name.trim() ? undefined : 'The agent needs a name.', role: mode === 'full' && !draft.role.trim() ? 'Describe the job in one line.' : undefined };
  // A limit number left empty is a field error under its field, and nothing saves until it holds a number.
  const valid = !errors.name && !errors.role && !purposeMissing && Object.keys(limitErrors(draft)).length === 0;
  const sections = changedSections(saved, draft);
  const dirty = sections.length > 0 || briefDirty;
  const [attach, setAttach] = React.useState<AttachFilter | null>(null);
  const [modeAsked, setModeAsked] = React.useState<PromptMode | null>(null);
  const docControls = React.useRef<BriefBandsHandle>(null);
  const addReference = useAddReference(agent.id);
  const assist = useInstructionsAssist({
    agent,
    dirty,
    alwaysOn: (skills.data?.pins ?? []).filter((p) => p.loading === 'always'),
    onAttachAlways: () => (setAttach('always'), requestAnimationFrame(() => document.getElementById('agent-skills')?.scrollIntoView({ block: 'center' }))),
  });

  const [deleteOpen, setDeleteOpen] = React.useState(false);
  // Test in the header brings the side panel into view on a narrow screen.
  const [testThreadId, setTestThreadId] = React.useState<string>();
  const chat = useSendMessage();
  // A test reply streams for this page only: leaving the page stops it rather than leaving it running unseen. The
  // effect lives here, not in the panel, which remounts when the layout stacks.
  React.useEffect(() => {
    return () => {
      if (testThreadId) chat.stop(testThreadId);
    };
  }, [testThreadId, chat]);
  const panelRef = React.useRef<HTMLDivElement>(null);
  // Test from another tab first moves to Instructions, a new route whose content changes the page's height, so the
  // panel is scrolled to once that tab has rendered rather than on the click.
  const [panelWanted, setPanelWanted] = React.useState(false);
  React.useEffect(() => {
    if (!panelWanted || tab !== 'instructions') return;
    setPanelWanted(false);
    requestAnimationFrame(() => panelRef.current?.scrollIntoView({ behavior: 'smooth', block: 'start' }));
  }, [panelWanted, tab]);

  // Pausing only means something once a version is published; before that no run can use the agent.
  const pausable = agent.publishedVersion !== null;
  const teamCanBuild = useCanBuild();
  // The agent's own flags (the detail response asks the routes' checks); the team's permission until they load.
  const canBuild = agent.canEdit ?? teamCanBuild;
  // A version waiting in Reviews is read-only: a change goes in after it is decided.
  const locked = newest?.state === 'in_review';
  const waitingId = locked ? (newest?.reviewId ?? null) : null;
  const waiting = useReview(waitingId);
  const editable = canBuild && !locked;
  const check = useAgentPublishCheck(agent.id, agent.version, canBuild && newest?.state === 'draft');
  const preview = useAgentPublishPreview(agent.id, agent.version, canBuild && newest?.state === 'draft');
  const purposeProblem: PublishBlocker[] = purposeMissing ? [{ kind: 'missing_field', id: null, position: { field: 'brief.purpose', step: null, index: null }, message: 'Job is empty. Say what this agent is for.' }] : [];
  const problems = [...purposeProblem, ...(check.data?.problems ?? [])];
  const goTo = (field: string) => {
    setTab('instructions');
    requestAnimationFrame(() => docControls.current?.focus({ field }));
  };
  const insertReference = async (ref: { kind: 'tool' | 'knowledge' | 'skill' | 'agent' | 'workflow'; id: string }) => {
    try {
      const r = await addReference.mutateAsync(ref);
      toast.success(r.added.length ? `Added ${r.added.map((a) => a.label).join(', ')} to ${agent.name}` : `${agent.name} already has it`, { description: `Saved as v${r.agentVersion}.` });
    } catch (e) {
      toast.error('Couldn’t add it to this agent', { description: (e as Error).message });
    }
  };
  const isAdmin = useCanSetDefaultAgent();
  const defaultId = useDefaultAgent().data?.agentId;
  const mayMakeDefault = isAdmin && agent.availability === 'published' && agent.id !== defaultId;
  const [makeDefaultOpen, setMakeDefaultOpen] = React.useState(false);
  // The agent's own one-step workflow goes with it on delete (agents-service agent_users), so it never blocks one.
  const liveUse = workflowsRunning(agent).filter((u) => u.status === 'live');
  const blockers = deleteBlockers(liveUse, embeds.data ?? []);
  const { saveNow, saveError, stale, reload, reading, leave } = useAgentAutosave({
    agent,
    update,
    draft,
    saved,
    brief: briefDirty ? briefEdit : null,
    mode,
    ready: editable && dirty && valid,
    onBriefSaved: (sent) => setBriefEdit((b) => (b && sameValue(b, sent) ? null : b)),
  });
  // What the service refused about the tool settings in the last save, shown beside each field. `saveError` clears as
  // soon as the draft changes, so while it is set the pins are the list that save sent, which a refusal names by place.
  const toolProblems = saveError ? toolUseProblems(update.error, draft.toolUse.pinned) : NO_TOOL_PROBLEMS;
  // A grant or a removal is its own save on the stored list, never part of the draft the page autosaves.
  const setTools = (change: { add?: string[]; remove?: string[] }) =>
    changeTools.mutate(change, { onError: (e) => toast.error('Couldn’t change the tools', { description: e.message }) });
  // So is a knowledge base picked or removed, which an @ insert changes too.
  const setKnowledge = (change: { add: string[]; remove: string[] }) =>
    changeKnowledge.mutate(change, { onError: (e) => toast.error('Couldn’t change the knowledge bases', { description: e.message }) });
  // Plain text is never turned on from here (one prompt text); an agent already in it can move into the brief.
  const switchMode = () =>
    // The plain text goes under How to answer whole, so nothing the builder typed is dropped by the move.
    update.mutate({ promptMode: 'brief', brief: { ...(agent.brief ?? legacyBrief(agent)), howToAnswer: agent.instructions }, base: agent }, {
      onSuccess: () => (setModeAsked(null), toast.success('Moved into the brief', { description: 'The next version uses the prompt written from the brief.' })),
      onError: (e) => (setModeAsked(null), toast.error('Couldn’t switch', { description: e.message })),
    });
  const togglePaused = () =>
    setPaused.mutate(!agent.paused, {
      onSuccess: (a) => toast.success(a.paused ? `Paused ${a.name}` : `Resumed ${a.name}`, { description: a.paused ? 'New runs stop using it until you resume it. Its versions and pins are unchanged.' : `New runs use v${a.publishedVersion} again.` }),
      onError: (e) => toast.error(agent.paused ? 'Couldn’t resume the agent' : 'Couldn’t pause the agent', { description: e.message }),
    });


  // The tabs whose part the chat builder can draft again; Instructions has its own Draft in the editor's header.
  const draftPart = DRAFTABLE[tab];
  const draftRow = draftPart && editable ? (
    <div className="flex justify-end">
      <DraftPartButton agentId={agent.id} part={draftPart.part} label={draftPart.label} blockedReason={dirty ? 'Your changes are still saving; draft once they are saved.' : undefined} />
    </div>
  ) : null;

  // What every editing tab shows above its form: who may change it, a waiting review, a newer copy
  // saved by someone else and a failed save.
  const notices = (
    <>
              <ReadOnlyNotice noun="agents" canEdit={agent.canEdit} teamId={agent.teamId} teamName={agent.teamName} />
              <ReviewNotice
                testId="agent-locked"
                reviewId={waitingId}
                version={agent.version}
                canWithdraw={!!me && waiting.data?.agentPublish?.requestedBy === me}
                onSendAgain={(follows) => requestPublish.mutateAsync({ version: agent.version, note: newest?.note ?? 'Sent again', follows })}
                sendingAgain={requestPublish.isPending}
              />
              {stale && (
                <Alert data-testid="agent-stale-base">
                  <Users />
                  <AlertTitle>Someone else saved this agent</AlertTitle>
                  <AlertDescription>
                    <p>{stale} Your unsaved changes are kept on this page and nothing more is saved until you reload. Reloading shows their version with your changes on top, and saves them.</p>
                    <Button variant="outline" size="sm" onClick={() => void reload()} disabled={reading} data-testid="agent-stale-reload">
                      <RefreshCw className="size-3.5" /> Reload
                    </Button>
                  </AlertDescription>
                </Alert>
              )}
              {saveError && !update.isPending && (
                <Alert data-testid="agent-save-failed">
                  <CircleAlert />
                  <AlertTitle>Your last change didn’t save</AlertTitle>
                  <AlertDescription>
                    {toolProblems.summary ? (
                      <p>{toolProblems.summary} It is kept on this page, and saves once the marked settings are fixed.</p>
                    ) : (
                      <>
                        <p>It is kept on this page. Check your connection, then retry.</p>
                        <p className="text-xs">{saveError}</p>
                      </>
                    )}
                    <Button variant="outline" size="sm" onClick={saveNow} data-testid="agent-save-retry">
                      <RefreshCw className="size-3.5" /> Retry
                    </Button>
                  </AlertDescription>
                </Alert>
              )}
    </>
  );

  return (
    <>
      {/* On every tab, Versions and Channels included: the draft lives across tabs, so leaving from any of them asks. */}
      <LeaveGuard unsaved={dirty && editable} failed={!!saveError} within={`/build/agents/${agent.id}`} autosave={leave} />
      <PageLayout
        icon={Bot}
        backHref="/build/agents"
        recordName={agent.name}
        title={editable ? <EditableTitle value={draft.name} onChange={(v) => set('name', v)} label="Agent name" error={errors.name} /> : draft.name}
        description={agent.role}
        badge={
          <>
            <AgentAvailabilityBadge availability={agent.availability} />
            {/* The availability badge already says whether it is published; this adds only which version is live. */}
            {agent.publishedVersion !== null && (
              <span className="text-xs text-muted-foreground" data-testid="agent-published-version">
                v{agent.publishedVersion} live
              </span>
            )}
            {newest && newest.state !== 'published' && newest.state !== 'superseded' && (
              <span className="flex items-center gap-1.5 text-xs" data-testid="agent-draft-version">
                <span className="font-medium">v{newest.version}</span>
                <AgentVersionBadge state={newest.state} />
              </span>
            )}
            <span className="text-xs text-muted-foreground">
              {teamName} · used in {agent.usedIn.length} workflow{agent.usedIn.length === 1 ? '' : 's'} · updated {relativeTime(agent.updatedAt)}
            </span>
            <AgentGovernanceLine governance={agent.governance} agentName={agent.name} canEdit={canBuild} onEdit={editGovernance} />
          </>
        }
        tabs={
          <RouteTabs
            tabs={TAB_LABELS.filter(([t]) => t !== 'evals' || agent.controls.evals).map(([t, label]) => ({
              href: `/build/agents/${agent.id}/${t}`,
              label,
              testId: `agent-${t}-tab-trigger`,
            }))}
          />
        }
        actions={
          // A draft the person may not publish says why and who can, rather than offering nothing.
          !canBuild ? (
            newest?.state === 'draft' && agent.canPublish === false ? <LockedReason area="agents" action="publish" label="Request publish" /> : undefined
          ) : (
            <RecordActions
              // Loop and Helpers save the spec themselves and draw their own Save in this header, so the draft's is left out there.
              status={specTab ? undefined : <SaveState status={stale ? 'stale' : update.isPending ? 'saving' : saveError ? 'failed' : dirty ? 'unsaved' : 'saved'} detail={stale ?? toolProblems.summary ?? saveError ?? (dirty && !valid ? 'Fix the highlighted fields to save' : null)} onRetry={saveNow} />}
              save={specTab ? undefined : { onSave: saveNow, disabled: !dirty || !valid || !editable || !!stale, saving: update.isPending, testId: 'agent-save' }}
              test={
                <PhoneIconTip label="Test">
                  <Button
                    variant="outline"
                    onClick={() => {
                      if (tab !== 'instructions') setTab('instructions');
                      setPanelWanted(true);
                    }}
                    data-testid="test-agent-button"
                  >
                    {/* At phone width Test, Publish and In review show their icons alone, which keeps the actions on one row. */}
                    <FlaskConical className="size-4" /> <PhoneLabel>Test</PhoneLabel>
                  </Button>
                </PhoneIconTip>
              }
              primary={
                <>
                  {newest?.state === 'draft' && agent.canPublish !== false && (
                    <PhoneIconTip label="Publish" hint={dirty && !purposeMissing ? 'Saving your changes first' : preview.data?.reviewRequired ? 'Goes to a reviewer first' : undefined}>
                      <Button onClick={() => (purposeMissing ? goTo('brief.purpose') : setPublishOpen(true))} disabled={dirty && !purposeMissing} data-testid="request-agent-publish">
                        <Rocket className="size-4" /> <PhoneLabel>Publish</PhoneLabel>
                      </Button>
                    </PhoneIconTip>
                  )}
                  {newest?.state === 'in_review' && newest.reviewId && (
                    <PhoneIconTip label="In review" hint="Opens the request">
                      <Button variant="outline" asChild data-testid="agent-publish-in-review">
                        <Link href={`/work/tasks?review=${newest.reviewId}`}>
                          <Hourglass className="size-4" /> <PhoneLabel>In review</PhoneLabel>
                        </Link>
                      </Button>
                    </PhoneIconTip>
                  )}
                </>
              }
              menu={
                <DropdownMenu>
                  <DropdownMenuTrigger asChild>
                    <Button variant="outline" size="icon" aria-label="More actions">
                      <MoreHorizontal className="size-4" />
                    </Button>
                  </DropdownMenuTrigger>
                  <DropdownMenuContent align="end">
                    {pausable && (
                      <DropdownMenuItem onClick={togglePaused}>
                        {agent.paused ? <Play className="size-4" /> : <Pause className="size-4" />} {agent.paused ? 'Resume agent' : 'Pause agent'}
                      </DropdownMenuItem>
                    )}
                    {mayMakeDefault && (
                      <DropdownMenuItem onClick={() => setMakeDefaultOpen(true)} data-testid="agent-make-default">
                        <Star className="size-4" /> Make default
                      </DropdownMenuItem>
                    )}
                    {assist.menuItem}
                    {(pausable || mayMakeDefault || assist.menuItem) && <DropdownMenuSeparator />}
                    <DropdownMenuItem className="flex-col items-start text-destructive-text" disabled={blockers.blocked || agent.canDelete === false} onClick={() => setDeleteOpen(true)}>
                      <span className="flex items-center gap-2">
                        <Trash2 className="size-4" /> Delete agent
                      </span>
                      {blockers.blocked && <span className="pl-6 text-xs text-muted-foreground">{liveUse.length > 0 ? 'Used by a live workflow' : 'Answers a chat embed'}</span>}
                    </DropdownMenuItem>
                  </DropdownMenuContent>
                </DropdownMenu>
              }
            />
          )
        }
      >
        <div data-testid={`agent-tab-${tab}`}>
          {tab === 'evals' && agent.controls.evals ? (
            <div className="flex min-w-0 flex-col gap-4">
              {draftRow}
              <EvalsTab agent={agent} />
            </div>
          ) : compare ? (
            <AgentCompareView agentId={agent.id} agentName={agent.name} newest={agent.version} versions={versions.data ?? []} />
          ) : tab === 'versions' ? (
            <div data-testid="agent-versions">
              <AgentVersionsView
                agentId={agent.id}
                newest={agent.version}
                versions={versions.data}
                isPending={versions.isPending}
                isError={versions.isError}
                onRetry={() => versions.refetch()}
                restoring={restore.isPending}
                discarding={discard.isPending}
                onDiscard={
                  agent.canEdit === false
                    ? undefined
                    : async () => {
                        const a = await discard.mutateAsync();
                        setDraft(draftOf(a));
                        toast.success(`Discarded the draft. v${a.version} is live.`);
                      }
                }
                onPublish={agent.canPublish !== false && !(dirty && !purposeMissing) ? () => (purposeMissing ? goTo('brief.purpose') : setPublishOpen(true)) : undefined}
                onRestore={async (v) => {
                  try {
                    const a = await restore.mutateAsync(v);
                    // The draft is local state and no longer remounts on a new version, so a restore replaces it here.
                    setDraft(draftOf(a));
                    toast.success(`Restored v${v} as v${a.version}`);
                  } catch (e) {
                    toast.error('Restore failed', { description: (e as Error).message });
                  }
                }}
              />
            </div>
          ) : tab === 'usage' ? (
            <div className="grid gap-4 lg:grid-cols-2" data-testid="agent-usage">
              <UsedInCard agent={agent} />
              <RecentRunsCard runs={runs.data} loading={runs.isPending} />
            </div>
          ) : tab === 'channels' ? (
            agent.wrapperWorkflowId ? (
              <div className="flex flex-col gap-4">
                {/* Where each version is live, then the embeds' own snippets and keys, which are made here. */}
                <AgentChannels agent={agent} onNewEmbed={() => setDeployOpen(true)} />
                <LivePlacesPanel kind="agent" id={agent.id} name={agent.name} />
                <WidgetEmbeds agentId={agent.id} publishedVersion={agent.publishedVersion} scriptUrl={widgetScriptUrl} createOpen={deployOpen} onCreateOpenChange={setDeployOpen} canEdit={agent.canEdit} />
              </div>
            ) : (
              <EmptyState icon={Send} title="Publish the agent to put it in channels" description="Chat, embeds and workflows use a published version. Request publish from the header, then come back here." />
            )
          ) : (
          <SplitView id="agent-settings" bare defaultLeft={62} leftMin="40" rightMin="30" left={
    <div className="flex min-w-0 flex-col gap-4">
              {notices}
              {draftRow}
              {tab === 'tools' ? (
                <>
                  {/* Outside the read-only fieldset, so a viewer can open an app to read which tools are always offered. */}
                  <ToolsSection
                    agentId={agent.id}
                    agentName={agent.name}
                    draft={draft}
                    set={set}
                    toolIds={agent.toolIds}
                    onChange={setTools}
                    stale={agent.staleToolIds}
                    canEdit={editable}
                    knowledge={agent}
                    defaultCap={agent.tools?.discoveryCapDefault ?? null}
                    problems={toolProblems}
                  />
                <BuilderFieldset canEdit={locked ? false : agent.canEdit}>
                  <AgentSkillsSection
                    agentName={agent.name}
                    data={skills.data}
                    isPending={skills.isPending}
                    isError={skills.isError}
                    onRetry={() => skills.refetch()}
                    blockedReason={dirty ? 'Your changes are still saving; skills change once they are saved.' : undefined}
                    busy={attachSkill.isPending || detachSkill.isPending}
                    attach={attach}
                    onAttachChange={setAttach}
                    onAttach={async (skillId, version, name, moving) => {
                      const after = await attachSkill.mutateAsync({ skillId, version });
                      const pinned = after.pins.find((p) => p.skillId === skillId);
                      const label = pinned ? `${pinned.name} v${pinned.pinnedVersion}` : name;
                      toast.success(moving ? `Moved ${name} to v${version}` : `Attached ${label}`, { description: `Saved ${agent.name} as v${agent.version + 1}. Workflows adopt it on their next publish.` });
                    }}
                    onDetach={async (pin) => {
                      try {
                        await detachSkill.mutateAsync(pin.skillId);
                        toast.success(`Detached ${pin.name}`, { description: `Saved ${agent.name} as v${agent.version + 1}.` });
                      } catch (e) {
                        toast.error('Couldn’t detach the skill', { description: (e as Error).message });
                      }
                    }}
                  />
                </BuilderFieldset>
                </>
              ) : tab === 'knowledge' ? (
                <BuilderFieldset canEdit={locked ? false : agent.canEdit}>
                  <KnowledgeSection collections={agent.collections} onChange={setKnowledge} />
                </BuilderFieldset>
              ) : tab === 'loop' ? (
                <AgentLoopTab agentId={agent.id} blockedReason={dirty ? 'Your other changes are still saving; the loop saves once they are saved.' : undefined} />
              ) : tab === 'helpers' ? (
                <AgentHelpersTab agentId={agent.id} agentName={agent.name} blockedReason={dirty ? 'Your other changes are still saving; helpers change once they are saved.' : undefined} />
              ) : tab === 'settings' ? (
                <div className="flex flex-col gap-4" data-testid="agent-settings-sections">
              <BuilderFieldset canEdit={locked ? false : agent.canEdit}>
                <WidgetsSection draft={draft} set={set} toolIds={agent.toolIds} />
              </BuilderFieldset>
              <AgentModelLimitsSection
                model={draft.model}
                patterns={draft.patterns}
                onChange={(v) => (set('model', v.model), set('patterns', v.patterns))}
                disabled={!editable}
              >
                <BuilderFieldset canEdit={locked ? false : agent.canEdit}>
                <MemorySection draft={draft} set={set} />
                <SkillMenuSection draft={draft} set={set} attached={skills.data?.pins.length ?? 0} />
                <GuardrailsSection draft={draft} set={set} shown={agent.controls.guardrails} />
                <LimitsSection draft={draft} set={set} models={modelAliases.data ?? []} tools={tools.data ?? []} toolIds={agent.toolIds} collections={agent.collections} />
                </BuilderFieldset>
              </AgentModelLimitsSection>
                  <p className="text-sm text-muted-foreground">
                    Where this agent is used and its recent runs are on{' '}
                    <Link href={`/build/agents/${agent.id}/usage`} className="underline underline-offset-4 hover:text-foreground" data-testid="agent-usage-link">
                      Usage
                    </Link>
                    .
                  </p>
              {canBuild && (
              <DangerZone
                items={[
                  ...(pausable
                    ? [
                        {
                          title: agent.paused ? 'Resume this agent' : 'Pause this agent',
                          description: agent.paused ? `New runs use v${agent.publishedVersion} again.` : 'New runs stop using it until you resume it. Runs already started finish. Versions, pins and open publish requests are unchanged.',
                          action: agent.paused ? 'Resume' : 'Pause',
                          onClick: togglePaused,
                          disabled: setPaused.isPending,
                        },
                      ]
                    : []),
                  {
                    title: 'Delete this agent',
                    description: blockers.description,
                    action: 'Delete',
                    destructive: true,
                    disabled: blockers.blocked,
                    onClick: () => setDeleteOpen(true),
                  },
                ]}
              />
              )}
                </div>
              ) : (
                <>
              {/* No read-only fieldset here: the editor takes readOnly, and View prompt in its header stays usable. */}
              {briefEdit !== null && agent.brief === null && (
                <Alert data-testid="agent-brief-notice">
                  <Info />
                  <AlertTitle>This agent is now written as a brief</AlertTitle>
                  <AlertDescription>
                    <p>The next version uses the prompt written from these headings. Its job line is the Purpose and its instructions are How to answer.</p>
                  </AlertDescription>
                </Alert>
              )}
              <AgentBriefEditor
                agentId={agent.id}
                name={agent.name}
                brief={brief}
                onBrief={setBriefEdit}
                cardHeader={
                  // One row: the model on the left, what the agent uses as quiet text, the actions on the right. What opens
                  // something to read (View prompt, the uses links) stays outside the read-only fieldset.
                  <>
                    <AgentModelButton model={draft.model} settings={draft.modelSettings} aliases={modelAliases.data ?? []} aliasesReady={!modelAliases.isPending && !modelAliases.isError} editable={editable} onApply={(m, ms) => (set('model', m), set('modelSettings', ms))} />
                    <span data-testid="agent-brief-footer" className="min-w-0 max-sm:order-last max-sm:basis-full">
                      <AgentUsesLink uses={agent.uses} />
                    </span>
                    <div className="ml-auto flex items-center gap-1">
                      {editable && mode === 'full' && <MoveIntoBrief onChoose={() => setModeAsked('brief')} disabled={dirty || update.isPending} />}
                      {editable && mode !== 'full' && (
                        <Button variant="ghost" size="sm" onClick={() => setDraftOpen(true)} title="Propose a brief from a description of the job" data-testid="agent-brief-draft">
                          <Sparkles className="size-3.5" /> Draft
                        </Button>
                      )}
                      <ViewPromptDialog agentId={agent.id} version={agent.version} name={agent.name} />
                    </div>
                  </>
                }
                mode={mode}
                instructions={draft.instructions}
                onInstructions={(t) => set('instructions', t)}
                readOnly={!editable}
                problems={problems}
                onInsert={insertReference}
                controls={docControls}
                toolbar={assist.toolbar}
                footer={assist.footer}
                textareaRef={assist.textareaRef}
              />
              <BuilderFieldset canEdit={locked ? false : agent.canEdit}>
              {mode === 'full' && <AgentJobField draft={draft} set={set} error={errors.role} />}
              </BuilderFieldset>
              <PromptModeDialogs to={modeAsked} onCancel={() => setModeAsked(null)} onConfirm={switchMode} pending={update.isPending} />
                </>
              )}
            </div>
    } right={
    <aside ref={panelRef} className="h-full scroll-mt-4" aria-label="Test and agent details">
              <AgentTestPanel
                agentId={agent.id}
                agentName={agent.name}
                held={(tools.data ?? []).filter((t) => agent.toolIds.includes(t.id)).map((t) => ({ name: t.name, approval: t.requiresApproval ? (t.approval ?? 'a review') : null }))}
                threadId={testThreadId}
                onThreadIdChange={setTestThreadId}
                canTest={canBuild}
              />
            </aside>
    } />
          )}

          <RequestAgentPublishDialog
            agentId={agent.id}
            onGoTo={goTo}
            onAddBack={(ref) => void insertReference(ref)}
            adding={addReference.isPending}
            open={publishOpen}
            onOpenChange={setPublishOpen}
            version={agent.version}
            publishedVersion={agent.publishedVersion}
            owner={teamName}
            onOpenEvals={() => setTab('evals')}
            onSetOwner={editGovernance}
            isPending={requestPublish.isPending}
            onSubmit={async (note) => {
              const r = await requestPublish.mutateAsync({ version: agent.version, note });
              announcePublish({ name: agent.name, version: agent.version, live: r.status === 'approved', liveNote: 'New conversations use it.', decidedBy: `Another publisher in ${teamName}`, reviewId: r.id, openReview: (id) => router.push(`/work/tasks?review=${id}`) });
            }}
          />
          <GovernanceSheet agent={agent} teamName={teamName} open={governanceOpen} onOpenChange={setGovernanceOpen}
            // Set owner's row is gone once an owner is set; the publish dialog under the sheet then takes its note.
            onClosedFocus={() => (governanceOpener.current?.isConnected ? governanceOpener.current : document.getElementById('publish-note'))?.focus()}
          />
          {assist.dialogs}
          <DraftBriefDialog agentId={agent.id} brief={brief} onBrief={setBriefEdit} open={draftOpen} onOpenChange={setDraftOpen} />
          <MakeDefaultAgentDialog agent={agent} open={makeDefaultOpen} onOpenChange={setMakeDefaultOpen} />
          <DeleteDialog
            open={deleteOpen}
            onOpenChange={setDeleteOpen}
            entityType="agent"
            entityName={agent.name}
            requireNameConfirmation
            description={others(agent).length ? `${agent.name} is used in ${others(agent).map((u) => u.workflowName).join(', ')}. Those steps fail until another agent is chosen.` : 'No other workflow uses this agent.'}
            isLoading={remove.isPending}
            onConfirm={async () => {
              try {
                await remove.mutateAsync(agent.id);
                toast.success(`Deleted ${agent.name}`);
                router.push('/build/agents');
              } catch (e) {
                toast.error('Couldn’t delete the agent', { description: (e as Error).message });
              }
            }}
          />
        </div>
      </PageLayout>
    </>
  );
}
