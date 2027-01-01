'use client';

import Link from 'next/link';

import { ChatToolCall, type ChatToolState } from '@/components/shared/chat-blocks';
import { JsonBlock } from '@/components/shared/json-block';
import { RunStatus } from '@/components/workflows/run-journal/run-status';
import { useChatAgents } from '@/hooks/chat-queries';
import { useChatRun } from '@/hooks/engine-queries';
import { type ChatRunView, startedRun, type StartedRun } from '@/lib/chat-run';
import { ms } from '@/lib/format';
import { INTERNAL_SERVERS, teamLoginLines } from '@/lib/login-words';
import { shown } from '@/lib/masked-values';
import type { ToolCall } from '@/lib/types/chat';

const SPECIALIST_PREFIX = 'agent__';

const stateOf = (call: ToolCall): ChatToolState => (call.status === 'running' ? 'running' : call.status === 'failed' ? 'failed' : call.status === 'waiting' ? 'gated' : 'success');

/** One tool call: collapsed to its name and state, open to show where it ran, its input and its output. `askedFirst`:
 * the call waits for the person who asked, who is the reader (`you`) or somebody else (`asker`). `login`: whose login
 * the call ran as is said here, for a row that stands alone in its reply. */
export function ToolCallCard({ call, askedFirst, login }: { call: ToolCall; askedFirst?: 'you' | 'asker'; login?: boolean }) {
  const run = startedRun(call);
  return run ? <RunCallCard call={call} run={run} /> : <PlainCallCard call={call} askedFirst={askedFirst} login={login} />;
}

/** A call that started a workflow run: the run's own state, read with the person's rights and followed to its end. */
function RunCallCard({ call, run }: { call: ToolCall; run: StartedRun }) {
  const now = useChatRun(run);
  return (
    <ChatToolCall
      name={call.label ?? call.name}
      state={now.state}
      input={call.input}
      // The run's own result; what the call recorded is drawn only while it is still how the run ended.
      output={now.result ? <RunResult result={now.result} /> : now.recordedHolds ? call.output : undefined}
      badge={<RunStatus status={now.tone} label={now.label} testId="chat-run-status" />}
      summary={
        <span data-testid="chat-run-state">
          <span role="status">{[shown(now.text), now.note, now.stopped && 'Reload the page to check it again.'].filter(Boolean).join(' ')}</span>
          {now.reviewHref && (
            <>
              {' · '}
              <Link href={now.reviewHref} className="underline-offset-4 hover:underline" data-testid="chat-run-review">
                Open in Human Tasks
              </Link>
            </>
          )}
          {now.openRun && (
            <>
              {' · '}
              <Link href={`/build/runs/${encodeURIComponent(run.runId)}`} className="underline-offset-4 hover:underline">
                Open run
              </Link>
            </>
          )}
        </span>
      }
    />
  );
}

/** What a run ended with. A long value scrolls inside its block, so the card stays short. */
function RunResult({ result }: { result: NonNullable<ChatRunView['result']> }) {
  return (
    <div className="flex flex-col gap-2" data-testid="chat-run-result">
      {result.outcome && <p className="px-3 pt-3">{shown(result.outcome)}</p>}
      {result.output !== null && <JsonBlock value={result.output} wrap />}
    </div>
  );
}

function PlainCallCard({ call, askedFirst, login }: { call: ToolCall; askedFirst?: 'you' | 'asker'; login?: boolean }) {
  const specialist = call.name.startsWith(SPECIALIST_PREFIX);
  // A specialist call is named for the agent asked; the reply carries its name, the chat agents list covers the
  // call while it runs.
  const agents = useChatAgents();
  const asked = specialist
    ? ((call.output as { agentName?: string } | undefined)?.agentName ?? agents.data?.find((a) => a.id === call.name.slice(SPECIALIST_PREFIX.length))?.name ?? 'another agent')
    : undefined;
  // A registry tool's server is its app's name: the row reads `Get a record · Salesforce`, never the slug. The
  // platform's own servers are never named to people.
  const app = call.server && !INTERNAL_SERVERS.has(call.server) ? call.server : null;
  const detail = (
    <>
      {app}
      {call.status === 'success' && `${app ? ' · ' : ''}${ms(call.durationMs)}`}
      {call.status === 'waiting' && call.gated && ` · Waiting for ${call.gated.reviewers} to approve it at ${call.gated.gate}. Nothing changes in ${app ?? 'the app'} until then.`}
      {call.status === 'waiting' && askedFirst && `${app ? ' · ' : ''}${askedFirst === 'you' ? 'Waiting for your approval' : 'Waiting for the person who asked to approve'}. Nothing changes in ${app ?? 'the app'} until then.`}
      {login && teamLoginLines([call]).map((line) => <span key={line} className="block" data-testid="team-login-line">{line}</span>)}
    </>
  );
  const named = call.label ?? call.name;
  return <ChatToolCall name={asked ? `Asking ${asked}` : app ? `${named} · ${app}` : named} state={stateOf(call)} input={call.input} output={call.output} detail={detail} />;
}
