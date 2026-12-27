'use client';

import * as React from 'react';
import { useQueryClient } from '@tanstack/react-query';

import { useSaveWorkingCopy } from '@/hooks/engine-queries';
import { useAutosave } from '@/hooks/use-autosave';
import { useReloadToRead } from '@/hooks/use-reload-to-read';
import { sameValue } from '@/lib/autosave';
import { baseOf, staleNote, staleSave } from '@/lib/save-base';
import type { DefinitionCheck, DefinitionView, EngineDefinition } from '@/lib/types/engine';

/**
 * The workflow editor's working copy saves itself (`useAutosave`) and never makes a version. A change put back to what
 * is stored is not sent. The page may open on a copy read earlier in the visit and read the newest one
 * after: with nothing changed here the editor moves onto it, and with a change waiting the save is refused as stale.
 * So each save names the copy on screen, never one that was only read (`saveBase`). One refused because that copy is
 * old is never sent again, even after the person's own save from another tab: the canvas is one field, so a re-sent
 * save would replace that tab's whole canvas (the agent page re-sends because its saves merge field by field). `stale`
 * says who saved and when, and nothing more is sent until `reload`, which shows the newest copy and drops this page's
 * unsaved change.
 *
 * A save that fails is not sent again until the definition changes or `retry` is pressed. `replacing` names an outdated
 * copy's digest (one made on an older version) the person chose to start over from: the server keeps another person's
 * outdated copy until a save names it, so the saves name it until the view holds a working copy again.
 */
export function useWorkingCopy(view: DefinitionView, enabled: boolean, replacing?: string | null) {
  const qc = useQueryClient();
  const save = useSaveWorkingCopy(view.workflowId);
  // What the server holds, as last read or sent; null when a save failed, since it may have landed all the same.
  const [stored, setStored] = React.useState<EngineDefinition | null>(view.workingCopy?.definition ?? view.definition);
  // The definition as last changed here; null once a save has stored it.
  const [edited, setEdited] = React.useState<EngineDefinition | null>(null);
  const [checks, setChecks] = React.useState<DefinitionCheck[] | null>(view.workingCopy?.checks ?? null);
  const [savedAt, setSavedAt] = React.useState<string | null>(view.workingCopy?.updatedAt ?? null);
  // The copy on screen, and those this page's saves replaced, which a read sent before a save may still bring back.
  const [shown, setShown] = React.useState(view.saveBase);
  const [replaced, setReplaced] = React.useState<readonly string[]>([]);
  // The editor is mounted again on a reload, so it opens on the copy just read.
  const [revision, setRevision] = React.useState(0);
  // Compared with the stored copy, never with the one a save in flight holds: a change put back meanwhile must still go.
  const editing = React.useMemo(() => (edited && !(stored && sameValue(edited, stored)) ? JSON.stringify(edited) : null), [edited, stored]);

  // Reload shows the newest copy: `reading` pauses autosave until `view` carries the digest that was read, then the
  // editor is mounted again on it. A failed read throws, so the refused save's notice stays and nothing is dropped.
  const readNewest = React.useCallback(async () => {
    const key = ['engine', 'definition', view.workflowId, 'latest'];
    await qc.refetchQueries({ queryKey: key }, { throwOnError: true });
    return qc.getQueriesData<DefinitionView>({ queryKey: key }).find(([, v]) => v)?.[1]?.saveBase.digest;
  }, [qc, view.workflowId]);
  const openNewest = () => {
    setEdited(null);
    setShown(view.saveBase);
    setStored(view.workingCopy?.definition ?? view.definition);
    setSavedAt(view.workingCopy?.updatedAt ?? null);
    setChecks(null);
  };
  const { reload, reading } = useReloadToRead(view.saveBase.digest, readNewest, () => {
    openNewest();
    auto.clearStale();
    setRevision((r) => r + 1);
  });

  const auto = useAutosave({
    waiting: editing,
    enabled,
    paused: reading,
    settledOn: shown.digest,
    send: () =>
      save.mutateAsync({ definition: edited as EngineDefinition, base: { ...baseOf(shown), ...(replacing && !view.workingCopy ? { replacesDigest: replacing } : {}) } }),
    onSaved: (r, sent) => {
      setReplaced((was) => [...was.filter((d) => d !== r.saveBase.digest), shown.digest]);
      setShown(r.saveBase);
      setChecks(r.workingCopy.checks);
      setSavedAt(r.workingCopy.updatedAt);
      setStored(JSON.parse(sent) as EngineDefinition);
      // A change made while this save was in flight stays waiting for the next one.
      setEdited((cur) => (cur && JSON.stringify(cur) === sent ? null : cur));
    },
    onError: () => setStored(null),
    // The canvas is one field, so a re-sent save would replace another tab's whole canvas: it only ever waits for Reload.
    refusal: (e) => {
      const refused = staleSave(e);
      return refused ? { stale: staleNote(refused) } : null;
    },
  });

  const behind = (view.saveBase.digest !== shown.digest || view.saveBase.version !== shown.version) && !replaced.includes(view.saveBase.digest);
  const follow = behind && !editing && !auto.saving && !auto.stale && !reading;
  React.useEffect(() => {
    if (!follow) return;
    // The same steps under a new version (a publish) keep the editor as it is: its open dialog and undo stay.
    if (!(stored && sameValue(stored, view.workingCopy?.definition ?? view.definition))) setRevision((r) => r + 1);
    openNewest();
    // Runs when a newer copy arrives or the change that held it back has gone.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [follow, view.saveBase.digest, view.saveBase.version]);

  return {
    onChange: setEdited,
    saveNow: auto.saveNow,
    state: auto.status,
    checks,
    savedAt,
    stale: auto.stale,
    error: auto.error,
    retry: auto.retry,
    reload,
    reading,
    revision,
    /** True while something on screen is not stored, which the leave guard holds the page for. */
    unsaved: !!editing || auto.saving,
    leave: auto.leave,
  };
}
