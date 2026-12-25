'use client';

import { RecordActions } from '@/components/shared/record-actions';
import { PhoneIconTip, PhoneLabel } from '@/components/shared/phone-icon-tip';
import { SaveState } from '@/components/shared/save-state';
import { ReviewNotice } from '@/components/shared/review-notice';
import * as React from 'react';
import Link from 'next/link';
import { useParams, usePathname, useRouter } from 'next/navigation';
import { Activity, Archive, TriangleAlert, BookOpen, Copy, Download, FlaskConical, History, MoreHorizontal, Paperclip, Play, Send, Sparkles, Trash2, Users } from 'lucide-react';
import { toast } from 'sonner';

import { openLink } from '@/components/files/file-actions';
import { PageLayout } from '@/components/page-layout';
import { DeleteDialog } from '@/components/shared/delete-dialog';
import { DetailSheet } from '@/components/shared/detail-sheet';
import { DisabledReason } from '@/components/shared/disabled-reason';
import { FieldRow } from '@/components/shared/field-row';
import { SKILL_LOADING_LABEL } from '@/components/skills/skill-loading';
import { QueryError } from '@/components/shared/query-states';
import { AttributeCard } from '@/components/shared/record-layout';
import { PageTabPanel, PageTabs } from '@/components/shared/page-tabs';
import { RecordSkeleton } from '@/components/shared/record-skeleton';
import { DeprecateSkillDialog, RequestReviewDialog } from '@/components/skills/skill-dialogs';
import { EditClassBadge, ORIGIN, SkillStatusBadge } from '@/components/skills/skill-meta';
import { SkillUsedBySheet } from '@/components/skills/skill-used-by-sheet';
import { TryPanel } from '@/components/agents/try-panel';
import { Alert, AlertDescription, AlertTitle } from '@/components/ui/alert';
import { Button } from '@/components/ui/button';
import { BuilderFieldset, ReadOnlyNotice } from '@/components/shared/builder-only';
import { announcePublish } from '@/components/shared/publish-result';
import { TabsList, TabsTrigger } from '@/components/ui/tabs';
import { DropdownMenu, DropdownMenuContent, DropdownMenuItem, DropdownMenuSeparator, DropdownMenuTrigger } from '@/components/ui/dropdown-menu';
import { useDownloadFile } from '@/hooks/file-queries';
import { useCanBuild } from '@/hooks/me-queries';
import { useDeleteSkill, useDeprecateSkill, useDuplicateSkill, useExportSkills, useRequestSkillReview, useSkill } from '@/hooks/skill-queries';
import { useTabParam } from '@/hooks/use-tab-param';
import { plural, relativeTime } from '@/lib/format';
import type { Carried } from '@/lib/kept-edits';
import type { SkillDetail } from '@/lib/types/skills';

import { ActivityTab } from './activity-tab';
import { ResourcesTab } from './resources-tab';
import { type KeptText, type Form as SkillForm, SkillEditor, type SkillSaveState } from './skill-editor';
import { TestsTab } from './tests-tab';
import { VersionsTab } from './versions-tab';

// Instructions, Tests and Settings are addresses under /build/skills/[id]; one layout keeps the editor mounted across them.
const TABS = ['instructions', 'tests', 'settings'] as const;
type Tab = (typeof TABS)[number];
// What `?tab=` opens over the page, so links to a skill's versions, files and agents keep landing there. `?tab=tests`
// from older links opens the Tests tab.
const PANELS = ['instructions', 'resources', 'tests', 'used_by', 'versions', 'activity'] as const;
const SHEETS = {
  versions: { title: 'Versions', description: 'Every saved version, newest first.', width: 'sm:max-w-3xl' },
  activity: { title: 'Activity', description: 'How often agents load the skill, and recent turns that did.', width: 'sm:max-w-4xl' },
  resources: { title: 'Files and templates', description: 'Reference files and text templates the skill can read.', width: 'sm:max-w-2xl' },
} as const;

export function SkillPageRoot() {
  const { id } = useParams<{ id: string }>();
  const query = useSkill(id);
  if (query.isPending) return <RecordSkeleton />;
  if (query.isError)
    return (
      <PageLayout icon={Sparkles} title="Skill" backHref="/build/skills">
        <QueryError what="this skill" onRetry={() => query.refetch()} retrying={query.isFetching} error={query.error} back={{ label: 'Back to skills', href: '/build/skills' }} />
      </PageLayout>
    );
  return <SkillView skill={query.data} />;
}

function SkillView({ skill: s }: { skill: SkillDetail }) {
  const router = useRouter();
  const [panel, setPanel] = useTabParam(PANELS, 'instructions');
  const [trying, setTrying] = React.useState(false);
  const seg = usePathname().split('/')[4];
  const tab: Tab = panel === 'tests' ? 'tests' : (TABS as readonly string[]).includes(seg) ? (seg as Tab) : 'instructions';
  const setTab = (t: Tab) => router.push(`/build/skills/${s.id}${t === 'instructions' ? '' : `/${t}`}`, { scroll: false });
  const sheet = panel in SHEETS ? SHEETS[panel as keyof typeof SHEETS] : null;
  const close = (open: boolean) => !open && setPanel('instructions');
  // Adding a file or restoring a version saves a draft, and the form is drawn again from it: unsaved text would go.
  const [unsaved, setUnsaved] = React.useState(false);
  // The editor owns the autosave; the header shows its state and a Save that sends the waiting change now.
  const saveCtl = React.useRef<SkillSaveState | null>(null);
  const [saveView, setSaveView] = React.useState<Pick<SkillSaveState, 'status' | 'detail' | 'canSave'> | null>(null);
  const onSaveState = React.useCallback((st: SkillSaveState) => {
    saveCtl.current = st;
    setSaveView((v) => (v && v.status === st.status && v.detail === st.detail && v.canSave === st.canSave ? v : { status: st.status, detail: st.detail, canSave: st.canSave }));
  }, []);
  // The editor is drawn again for a copy it did not save itself; after a save someone else made first, it hands its
  // unsaved text here so the form drawn on their version starts with it.
  const carried = React.useRef<Carried<SkillForm> | null>(null);
  // The person's own text after that reload, kept read-only beside theirs.
  const keptText = React.useRef<KeptText | null>(null);
  const waits = unsaved && (panel === 'resources' || panel === 'versions');
  const request = useRequestSkillReview(s.id);
  const deprecate = useDeprecateSkill(s.id);
  const duplicate = useDuplicateSkill();
  const remove = useDeleteSkill();
  const exportSkills = useExportSkills();
  const download = useDownloadFile();
  // The service checks skills: edit on every save, publish request and pin (routers/skills.py).
  const canBuild = useCanBuild('skills');
  const [dialog, setDialog] = React.useState<'review' | 'deprecate' | 'delete' | null>(null);
  const newest = s.versions[0];
  // The editor's own save keeps it as it is, so a dialog or menu opened while the save was on its way stays open.
  const ownSave = React.useRef<string | null>(null);
  const onStored = React.useCallback((digest: string) => void (ownSave.current = digest), []);
  const copy = `${newest.version}-${newest.savedAt}`;
  const [drawn, setDrawn] = React.useState({ copy, key: copy });
  if (drawn.copy !== copy) setDrawn({ copy, key: s.digest === ownSave.current ? drawn.key : copy });
  const live = s.usage.filter((u) => u.agentAvailability === 'published');
  const reviewReason = s.publishCheck.canRequest ? undefined : s.publishCheck.blockers.map((b) => b.message).join(' ');

  const runExport = async (version?: number) => {
    try {
      const f = await exportSkills.mutateAsync({ ids: [s.id], version });
      toast.success(`Exported ${f.name}`, { description: 'Stored in Files.', action: { label: 'Download', onClick: async () => openLink(await download.mutateAsync(f.id), f.name) } });
    } catch (e) {
      toast.error('Couldn’t export', { description: (e as Error).message });
    }
  };

  return (
    <PageTabs value={tab} onValueChange={(t) => setTab(t as Tab)}>
      <PageLayout
        icon={Sparkles}
        backHref="/build/skills"
        title={s.name}
        description={s.loading === 'always' ? 'Always on: added to every turn of every agent that pins it, after the agent’s own instructions' : s.useWhen}
        badge={
          <>
            <SkillStatusBadge status={s.status} />
            <span className="text-xs text-muted-foreground">
              {s.publishedVersion ? `v${s.publishedVersion} published` : 'Not published'}
              {s.draftVersion && s.draftVersion !== s.publishedVersion ? ` · draft v${s.draftVersion}` : ''} · {s.ownerTeamName ?? s.ownerTeam} ·{' '}
              {/* Nothing to open when no agent uses it, so it reads as text. */}
              {s.usedBy > 0 ? (
                <Button variant="link" size="sm" onClick={() => setPanel('used_by')} data-testid="skill-used-by-link">
                  Used by {plural(s.usedBy, 'agent')}
                </Button>
              ) : (
                <span data-testid="skill-used-by-none">Used by {plural(s.usedBy, 'agent')}</span>
              )}
            </span>
          </>
        }
        tabs={
          <TabsList>
            <TabsTrigger value="instructions">Instructions</TabsTrigger>
            <TabsTrigger value="tests" data-testid="skill-tests-tab-trigger">
              Tests · {s.tests.length}
            </TabsTrigger>
            <TabsTrigger value="settings" data-testid="skill-settings-tab-trigger">
              Settings
            </TabsTrigger>
          </TabsList>
        }
        actions={
          <RecordActions
            status={canBuild && saveView ? <SaveState status={saveView.status} detail={saveView.detail} onRetry={() => saveCtl.current?.retry()} /> : undefined}
            save={canBuild && saveView ? { onSave: () => void saveCtl.current?.saveNow(), disabled: !saveView.canSave, saving: saveView.status === 'saving', testId: 'save-skill-draft' } : undefined}
            test={
              <>
                {canBuild && ((newest.content.steps ?? []).length > 0 || !!newest.content.source) && (
                  <PhoneIconTip label="Try" hint="Run one path with sample values; writes wait for your confirm">
                    <Button variant="outline" onClick={() => setTrying(true)} data-testid="skill-open-try">
                      <Play className="size-4" /> <PhoneLabel>Try</PhoneLabel>
                    </Button>
                  </PhoneIconTip>
                )}
                <PhoneIconTip label="Test" hint={plural(s.tests.length, 'test')}>
                  <Button variant="outline" onClick={() => setTab('tests')} data-testid="skill-open-tests">
                    <FlaskConical className="size-4" /> <PhoneLabel>Test</PhoneLabel>
                  </Button>
                </PhoneIconTip>
              </>
            }
            primary={
              canBuild && (
                <DisabledReason reason={reviewReason}>
                  <Button onClick={() => setDialog('review')} disabled={!s.publishCheck.canRequest} title="Goes to a reviewer first" data-testid="request-review-button">
                    <Send className="size-4" /> Publish
                  </Button>
                </DisabledReason>
              )
            }
            menu={
            <DropdownMenu>
              <DropdownMenuTrigger asChild>
                <Button variant="outline" size="icon" aria-label="More actions" data-testid="skill-more">
                  <MoreHorizontal className="size-4" />
                </Button>
              </DropdownMenuTrigger>
              <DropdownMenuContent align="end">
                <DropdownMenuItem onClick={() => setPanel('versions')} data-testid="skill-open-versions">
                  <History className="size-4" /> Versions · {s.versions.length}
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => setPanel('activity')} data-testid="skill-open-activity">
                  <Activity className="size-4" /> Activity
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => setPanel('used_by')} data-testid="skill-open-used-by">
                  <Users className="size-4" /> Used by {plural(s.usedBy, 'agent')}
                </DropdownMenuItem>
                <DropdownMenuItem onClick={() => setPanel('resources')} data-testid="skill-open-resources">
                  <Paperclip className="size-4" /> Files · {newest.content.resources.length}
                </DropdownMenuItem>
                {canBuild && (
                <>
                <DropdownMenuSeparator />
                <DropdownMenuItem onClick={() => void runExport()}>
                  <Download className="size-4" /> Export SKILL.md
                </DropdownMenuItem>
                <DropdownMenuItem
                  onClick={() =>
                    duplicate.mutate(s.id, {
                      onSuccess: (d) => {
                        toast.success(`Created ${d.name}`, { description: 'A draft copy with the same tests.' });
                        router.push(`/build/skills/${d.id}`);
                      },
                      onError: (e) => toast.error('Couldn’t duplicate', { description: e.message }),
                    })
                  }
                >
                  <Copy className="size-4" /> Duplicate
                </DropdownMenuItem>
                <DropdownMenuSeparator />
                <DropdownMenuItem disabled={s.status === 'deprecated' || !s.publishedVersion} onClick={() => setDialog('deprecate')}>
                  <Archive className="size-4" /> Deprecate
                </DropdownMenuItem>
                <DropdownMenuItem className="flex-col items-start text-destructive-text" disabled={live.length > 0} onClick={() => setDialog('delete')}>
                  <span className="flex items-center gap-2">
                    <Trash2 className="size-4" /> Delete skill
                  </span>
                  {live.length > 0 && <span className="pl-6 text-xs text-muted-foreground">Pinned by a live agent</span>}
                </DropdownMenuItem>
                </>
                )}
              </DropdownMenuContent>
            </DropdownMenu>
            }
          />
        }
      >
          <div className="flex flex-col gap-4">
            <ReadOnlyNotice noun="skills" area="skills" />
            <ReviewNotice
              testId="skill-pending-review"
              reviewId={s.pendingReview?.id ?? null}
              version={s.pendingReview?.version ?? newest.version}
              detail={s.pendingReview ? `${s.pendingReview.approvals} of ${plural(s.pendingReview.needed, 'approval')}` : undefined}
              canWithdraw={canBuild}
              onSendAgain={() => request.mutateAsync(newest.note ?? 'Sent again')}
              sendingAgain={request.isPending}
            />
            {s.status === 'deprecated' && (
              <Alert>
                <Archive />
                <AlertTitle>Deprecated</AlertTitle>
                <AlertDescription>No agent can attach it. {s.usage.length ? `${plural(s.usage.length, 'agent')} still pin a version; detach or replace it there.` : ''}</AlertDescription>
              </Alert>
            )}
            {s.usedBy > 0 && s.status !== 'deprecated' && (
              <Alert data-testid="skill-shared-banner">
                <Users />
                <AlertTitle>Used by {plural(s.usedBy, 'agent')}</AlertTitle>
                <AlertDescription>
                  <span>
                    {s.usedBy === 1 ? 'It keeps the version it uses until it is moved to a newer one.' : 'They keep the version they use until each one is moved to a newer one.'}{' '}
                    <Button variant="link" size="sm" onClick={() => setPanel('used_by')}>
                      See {s.usedBy === 1 ? 'the agent' : 'the agents'}
                    </Button>
                  </span>
                </AlertDescription>
              </Alert>
            )}
            <BuilderFieldset area="skills">
            <SkillEditor
              key={drawn.key}
              onStored={onStored}
              skill={s}
              tab={tab === 'settings' ? 'settings' : 'instructions'}
              hidden={tab === 'tests'}
              rail={
                <>
                  <AttributeCard title="Details" icon={Sparkles}>
                    <FieldRow label="Owner team" value={s.ownerTeamName ?? s.ownerTeam} />
                    <FieldRow label="Loading" value={SKILL_LOADING_LABEL[s.loading]} />
                    <FieldRow label="Identifier" value={s.slug} mono />
                    <FieldRow label="Published" value={s.publishedVersion ? `v${s.publishedVersion}` : undefined} />
                    <FieldRow label="Newest" value={`v${newest.version} · ${newest.state.replace('_', ' ')}`} />
                    <FieldRow label="When loaded" value={`${s.tokens.toLocaleString('en-CA')} tokens`} />
                    <FieldRow label="Origin" value={`${ORIGIN[s.origin].label} · ${s.provenance.detail}`} />
                    <FieldRow label="Updated" value={`${relativeTime(s.updatedAt)} by ${s.updatedBy}`} />
                    <div className="flex items-center justify-between gap-2 pt-2 text-sm">
                      <span className="text-muted-foreground">Next publish</span>
                      <EditClassBadge editClass={s.publishCheck.editClass} />
                    </div>
                  </AttributeCard>
                  {s.provenance.citations.length > 0 && (
                    <AttributeCard title="Sources" icon={BookOpen}>
                      <ul className="flex flex-col gap-1.5 text-xs">
                        {s.provenance.citations.map((c) => (
                          <li key={c.id}>
                            {c.href ? (
                              <Link href={c.href} className="font-medium underline-offset-2 hover:underline">
                                {c.label}
                              </Link>
                            ) : (
                              <span className="font-medium">{c.label}</span>
                            )}
                            {c.detail && <span className="text-muted-foreground"> · {c.detail}</span>}
                          </li>
                        ))}
                      </ul>
                    </AttributeCard>
                  )}
                </>
              }
              canEdit={canBuild}
              onDirtyChange={setUnsaved}
              onSaveState={onSaveState}
              carried={carried}
              keptText={keptText}
            />
            <PageTabPanel value="tests">
              <TestsTab skill={s} />
            </PageTabPanel>
            </BuilderFieldset>
          </div>

          <SkillUsedBySheet skill={s} open={panel === 'used_by'} onOpenChange={close} canEdit={canBuild} />
          <DetailSheet
            open={trying}
            onOpenChange={setTrying}
            title={`Try ${s.name}`}
            description={unsaved ? 'Tries the saved draft; save first to try your changes.' : 'Tries the newest saved draft, one path at a time.'}
            widthClass="sm:max-w-xl"
            testId="skill-try-sheet"
          >
            {trying && <TryPanel target={{ kind: 'skill', skillId: s.id }} canTry={canBuild} />}
          </DetailSheet>
          <DetailSheet
            open={!!sheet}
            onOpenChange={close}
            title={sheet?.title ?? ''}
            description={sheet?.description}
            widthClass={sheet?.width}
            testId="skill-panel-sheet"
            footerActions={
              <Button variant="outline" size="sm" onClick={() => close(false)}>
                Close
              </Button>
            }
          >
            {/* A sheet is drawn outside the page's fieldset, so it gets its own. */}
            <BuilderFieldset area="skills">
              <div className="flex flex-col gap-4">
                {waits && (
                  <Alert data-testid="skill-sheet-unsaved">
                    <TriangleAlert />
                    <AlertTitle>Save your changes first</AlertTitle>
                    <AlertDescription>The skill has changes that are not saved. A change here saves a draft and would drop them, so these controls wait until you save or discard.</AlertDescription>
                  </Alert>
                )}
                <fieldset disabled={waits} className="contents">
                  {panel === 'versions' && <VersionsTab skill={s} onExport={runExport} />}
                  {panel === 'activity' && <ActivityTab skill={s} />}
                  {panel === 'resources' && <ResourcesTab skill={s} />}
                </fieldset>
              </div>
            </BuilderFieldset>
          </DetailSheet>

          <RequestReviewDialog
            onJump={() => setDialog(null)}
            open={dialog === 'review'}
            onOpenChange={(o) => !o && setDialog(null)}
            skill={s}
            isPending={request.isPending}
            onSubmit={async (note) => {
              const d = await request.mutateAsync(note);
              announcePublish({ name: s.name, version: newest.version, live: !d.pendingReview, liveNote: 'Agents can attach it now.', decidedBy: `${plural(d.pendingReview?.needed ?? 1, 'approver')} from ${s.ownerTeamName ?? s.ownerTeam}`, reviewId: d.pendingReview?.id, openReview: (id) => router.push(`/work/tasks?review=${id}`) });
            }}
          />
          <DeprecateSkillDialog
            open={dialog === 'deprecate'}
            onOpenChange={(o) => !o && setDialog(null)}
            names={[s.name]}
            pinnedBy={s.usage.length}
            isPending={deprecate.isPending}
            onSubmit={async (reason) => {
              await deprecate.mutateAsync(reason);
              toast.success(`Deprecated ${s.name}`, { description: 'Recorded in the audit log.' });
            }}
          />
          <DeleteDialog
            open={dialog === 'delete'}
            onOpenChange={(o) => !o && setDialog(null)}
            entityType="skill"
            entityName={s.name}
            requireNameConfirmation={s.usage.length > 0}
            description={s.usage.length ? `${s.usage.map((u) => u.agentName).join(', ')} pin${s.usage.length === 1 ? 's' : ''} a version. Deleting detaches it from ${s.usage.length === 1 ? 'that agent' : 'those agents'}.` : 'No agent uses it. Its versions and tests are deleted.'}
            isLoading={remove.isPending}
            onConfirm={async () => {
              try {
                await remove.mutateAsync(s.id);
                toast.success(`Deleted ${s.name}`);
                router.push('/build/skills');
              } catch (e) {
                toast.error('Couldn’t delete the skill', { description: (e as Error).message });
              }
            }}
          />
      </PageLayout>
    </PageTabs>
  );
}
