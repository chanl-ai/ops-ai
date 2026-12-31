'use client';

import * as React from 'react';
import type { Editor } from '@tiptap/core';
import { Sparkles } from 'lucide-react';

import { CaretMenu, type MenuSection } from '@/components/shared/caret-menu';
import type { MenuBridge } from '@/components/shared/rich-text-editor/extensions';

import { ASKS, type Asking } from './ask-box';
import { columnChoices } from '@/lib/written/commands';

import { BLOCK_ACTIONS, COLUMN_ACTIONS,LISTS,PART_ACTIONS, standing, STYLES, TABLE_ADDS, TABLE_DELETES, type Action, type Adding } from './document-actions';

type Open = Parameters<MenuBridge['show']>[1];

const matches = (a: Action, typed: string) => `${a.label} ${a.also ?? ''}`.toLowerCase().split(' ').some((word, i, all) => all.slice(i).join(' ').startsWith(typed));

/** The menu a typed `/` opens at the cursor. The text keeps the cursor and hands the keys over through `bridge`. */
export function SlashMenu({ editor, bridge, asking, onAdd }: { editor: Editor; asking?: Asking; bridge: React.RefObject<MenuBridge | null>; onAdd: (what: Adding) => void }) {
  const [open, setOpen] = React.useState<Open | null>(null);
  const [picked, setPicked] = React.useState('');
  const id = React.useId();

  const sections = React.useMemo<MenuSection<Action>[]>(() => {
    if (!open) return [];
    // Columns are judged without the `/` and its words, which leave the line before the action runs.
    const on = { ...standing(editor), ...columnChoices(editor.state, editor.state.selection.from - open.query.length - 1) };
    const typed = open.query.toLowerCase();
    // An empty line has nothing to shorten or rewrite, only something to ask for.
    const empty = editor.state.selection.$from.parent.content.size <= open.query.length + 1;
    const ask: Action[] = !asking || asking.busy ? [] : [{ key: 'ask', label: empty ? 'Ask to write…' : 'Ask for a change…', icon: Sparkles, also: 'ai write', run: asking.open }, ...(empty ? [] : ASKS.map((a) => ({ key: a.key, label: a.label, run: () => asking.send(a.request) })))];
    const section = (label: string, actions: Action[]) => ({
      label,
      rows: actions.filter((a) => !a.disabled?.(on) && matches(a, typed)).map((a) => ({ key: a.key, label: a.label, icon: a.icon, pick: a })),
    });
    const inside = on.table ? section('Table', [...TABLE_ADDS, ...TABLE_DELETES]) : on.part ? section(PART_ACTIONS[on.part].name, PART_ACTIONS[on.part].actions) : null;
    return [section('Ask', ask), ...(inside ? [inside, section('Add below', BLOCK_ACTIONS)] : [section('Add', BLOCK_ACTIONS), section('Turn into', [...STYLES, ...LISTS])]), section('Columns', COLUMN_ACTIONS)].filter((s) => s.rows.length);
  }, [open, editor, asking]);
  const rows = sections.flatMap((s) => s.rows);
  const active = rows.find((r) => r.key === picked)?.key ?? rows[0]?.key ?? '';

  // The typed `/` and its words go first, so what is added takes the place of a line that held nothing else.
  const pick = (action: Action) =>
    open?.run((e, range) => {
      e.chain().focus().deleteRange(range).run();
      action.run(e, onAdd);
    });

  React.useEffect(() => {
    bridge.current = {
      show: (_trigger, at) => setOpen(at),
      hide: () => {
        setOpen(null);
        setPicked('');
      },
      key: (event) => {
        if (!open || !rows.length) return false;
        const at = rows.findIndex((r) => r.key === active);
        if (event.key === 'ArrowDown') setPicked(rows[(at + 1) % rows.length].key);
        else if (event.key === 'ArrowUp') setPicked(rows[(at + rows.length - 1) % rows.length].key);
        else if (event.key === 'Enter' || event.key === 'Tab') pick(rows[at].pick);
        else return false;
        return true;
      },
    };
  });

  // The cursor stays in the text, so a screen reader is pointed at the list and its highlighted row.
  React.useEffect(() => {
    const dom = editor.view.dom;
    if (!open) return;
    const frame = requestAnimationFrame(() => {
      const list = document.getElementById(id)?.querySelector('[cmdk-list]');
      const row = list?.querySelector('[cmdk-item][data-selected="true"]');
      if (list?.id) dom.setAttribute('aria-controls', list.id);
      if (row?.id) dom.setAttribute('aria-activedescendant', row.id);
      else dom.removeAttribute('aria-activedescendant');
    });
    return () => {
      cancelAnimationFrame(frame);
      dom.removeAttribute('aria-controls');
      dom.removeAttribute('aria-activedescendant');
    };
  }, [editor, open, active, id]);

  // A slash in plain writing ("and / or") is no question to the menu once nothing matches it.
  if (!open || !rows.length) return null;
  return <CaretMenu id={id} rect={() => open.rect?.() ?? null} label="Add to the document" status="ready" sections={sections} active={active} onActive={setPicked} onPick={(row) => pick(row.pick)} onDismiss={() => setOpen(null)} empty="" error="" />;
}
