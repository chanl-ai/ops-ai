'use client';

import * as React from 'react';
import {
  Background,
  BackgroundVariant,
  type Connection,
  type Edge,
  MiniMap,
  type NodeChange,
  type OnDelete,
  Panel,
  ReactFlow,
  ReactFlowProvider,
  useEdgesState,
  useNodesInitialized,
  useNodesState,
  useReactFlow,
} from '@xyflow/react';
import '@xyflow/react/dist/style.css';
import { Keyboard, Play } from 'lucide-react';
import { toast } from 'sonner';

import { LockedReason } from '@/components/shared/locked-reason';
import { Row, Rows } from '@/components/shared/surface';
import { Badge } from '@/components/ui/badge';
import { Button } from '@/components/ui/button';
import { Skeleton } from '@/components/ui/skeleton';
import { Popover, PopoverContent, PopoverTrigger } from '@/components/ui/popover';
import { emptyHistory, recorded, redone, revised, undone, type UndoHistory } from '@/lib/undo-history';
import { cn } from '@/lib/utils';
import type { DefinitionValidation, EngineDefinition, EngineNode, EngineNodeType } from '@/lib/types/engine';

import { CanvasControls } from '../canvas-controls';
import { MIN_ZOOM, readableFit, wholeFit } from './canvas-view';
import { type DefinitionFlowNode, definitionNodeTypes } from './definition-node';
import { attachAfter, connectionId, definitionNodeData, inPorts, indexTypes, outPorts, typeKey, uniqueNodeId } from './graph';
import { RoutedLines, routedEdgeTypes } from './routed-edge';
import { useLayout } from '../layout/use-layout';
import { applyLayout, layoutDefinition } from '../layout/definition-layout';
import { LifecycleActions, ViewOnlyBadge, WorkflowMenu, type Lifecycle } from './lifecycle';
import type { StepRef, StepRefs } from './node-form';
import { ProblemsChip } from './problems-chip';
import { RecordActions, SAVE_COMBO } from '@/components/shared/record-actions';
import { useShortcut } from '@/hooks/use-shortcut';
import { PublishDefinitionDialog } from './publish-dialog';
import { type RunMode, StartDefinitionRunDialog } from '@/components/workflows/start-run-dialog';
import { StepList } from './step-list';
import { StepSheet } from './step-sheet';

export interface DefinitionEditorProps {
  definition: EngineDefinition;
  /** Every registered node type at every version, from the server. */
  types: EngineNodeType[];
  /** The server's checks of the working copy as last saved (or of the stored version before any change); null while they load. */
  validation: DefinitionValidation | null;
  /** Why the checks could not be read; null when they were. */
  validateError?: string | null;
  /** Each change to the steps, for the working copy to save; positions filled in on open are not a change. */
  onChange?: (definition: EngineDefinition) => void;
  /** Where the working copy's save stands, shown beside the problems in the header. */
  saveState?: React.ReactNode;
  /** Save now, for the More actions menu and Cmd/Ctrl+S; the copy still saves itself after a pause. */
  save?: { onSave: () => void; disabled?: boolean; saving?: boolean; failed?: boolean };
  /** True while the working copy differs from the newest version, so there is something to publish. */
  changed?: boolean;
  /** True while a change on screen is not saved yet: Publish waits, so the version is made from what is on screen. */
  saving?: boolean;
  /** Starts a live run on the live version, or a test run of the latest saved one; the page navigates to it. */
  startRun: (input: Record<string, unknown>, mode: RunMode) => Promise<void>;
  /** Starts a run from the start form the saved trigger declares; the page navigates to it. */
  startByHand?: (values: Record<string, unknown>, mode: RunMode) => Promise<void>;
  /** Where the saved versions stand: the latest one's stage, the live version, an open publish request. */
  lifecycle: Lifecycle;
  /** The digest of the working copy as last saved, so the step sheet reads its fields again after each save. */
  savedDigest?: string;
  /** Makes a version from the working copy and sends it to Reviews (goes live at once where no review is needed). */
  requestPublish: (note: string) => Promise<{ status: string }>;
  setPaused: (paused: boolean) => Promise<unknown>;
  pausing: boolean;
  /** For a person who may not change the workflow: the graph shows, with no palette, editing, save, publish or pause. */
  readOnly?: boolean;
  /** Whether the person may publish workflows; false shows Publish locked with the reason, read-only or not. */
  canPublish?: boolean;
  /**
   * Lays out the editor's actions (save state, problems, lifecycle, Test run) and its canvas, so the page can put the actions
   * in its own header. Without it the actions sit in a row above the canvas.
   */
  frame?: (parts: { actions: React.ReactNode; canvas: React.ReactNode }) => React.ReactNode;
}

const SHORTCUTS: [string, string][] = [
  ['Add a step', 'N'],
  ['Open the selected step', 'Enter'],
  ['Remove the selected step', 'Delete'],
  ['Select several steps', '⌘ click / Ctrl click'],
  ['Select steps in a box', 'Shift + drag'],
  ['Go to the trigger', 'S'],
  ['Fit the workflow', '1'],
  ['Tidy up the steps', 'T'],
  ['Save now', '⌘S / Ctrl+S'],
  ['Undo a change to the steps', '⌘Z / Ctrl+Z'],
  ['Redo it', '⇧⌘Z / Ctrl+Shift+Z'],
  ['Reset the zoom', '0'],
  ['Zoom in or out', '+ / −'],
  ['Fullscreen', 'F'],
  ['Close the sheet or leave fullscreen', 'Esc'],
];

/**
 * How far, in pixels, a press may slip and still be a click on the step rather than a move. The browser's click is dropped
 * past this distance too (`nodeClickDistance`), so it sits just under 4 for a drag of exactly 4 px to move the step.
 */
const SLIP = 3.99;

/** Where the pointer or the first finger is. */
const pointOf = (e: MouseEvent | TouchEvent | React.MouseEvent) => ('touches' in e ? (e.touches[0] ?? e.changedTouches[0]) : e);

/** True while the person types in a field or works in a dialog, when a canvas key must not act. */
function typing(e: KeyboardEvent): boolean {
  const el = e.target as HTMLElement | null;
  if (el && (el.tagName === 'INPUT' || el.tagName === 'TEXTAREA' || el.tagName === 'SELECT' || el.isContentEditable)) return true;
  // A key pressed on a control in the step sheet is the control's: Enter on a button presses it and a letter is not a canvas key.
  if (el?.closest('[data-testid="step-sheet"]')) return true;
  // Enter on any button or link presses it, wherever it sits (a notice above the canvas has them too).
  if (e.key === 'Enter' && el?.closest('button, a, [role="button"]')) return true;
  // The step sheet is not modal and leaves the canvas keys on; any other open dialog or menu owns the keyboard.
  return !!document.querySelector('[role="dialog"][data-state="open"]:not([data-testid="step-sheet"]), [role="menu"][data-state="open"], [role="listbox"]');
}

/** Steps upstream of `id` along the connections: the only ones whose output exists when it runs. */
function upstream(def: EngineDefinition, id: string): Set<string> {
  const seen = new Set<string>();
  const queue = [id];
  while (queue.length) {
    const at = queue.shift() as string;
    for (const c of def.connections) {
      if (c.to.node === at && !seen.has(c.from.node)) {
        seen.add(c.from.node);
        queue.push(c.from.node);
      }
    }
  }
  seen.delete(id);
  return seen;
}

/**
 * Applies an inspector edit. When the edit changes an `outputsFrom` list, connections leaving a port that no longer
 * exists are dropped: the canvas cannot draw them, so they could not be selected and deleted.
 */
function patchNode(d: EngineDefinition, id: string, patch: Partial<Pick<EngineNode, 'name' | 'parameters'>>, type: EngineNodeType | undefined): EngineDefinition {
  const nodes = d.nodes.map((n) => (n.id === id ? { ...n, ...patch } : n));
  if (!type?.outputsFrom || !patch.parameters) return { ...d, nodes };
  const before = new Set(outPorts(type, d.nodes.find((n) => n.id === id)?.parameters).map((p) => p.name));
  const after = new Set(outPorts(type, patch.parameters).map((p) => p.name));
  const connections = d.connections.filter((c) => c.from.node !== id || !before.has(c.from.port) || after.has(c.from.port));
  return { ...d, nodes, connections };
}

/**
 * The editor opens on a definition with every step placed (layout/use-layout.ts): at once when the definition places
 * them, after the skeleton when some are laid out first. Positions filled in on open are not a change.
 */
function EditorInner(props: DefinitionEditorProps) {
  const placed = useLayout(props.definition, props.types);
  if (!placed) return <Skeleton className="min-h-[28rem] flex-1 rounded-xl" data-testid="definition-canvas-loading" />;
  return <EditorBody {...props} definition={placed} />;
}

function EditorBody({ definition: initial, types, validation, validateError = null, onChange, saveState, save, changed = false, saving = false, startRun, startByHand, lifecycle, requestPublish, setPaused, pausing, readOnly = false, canPublish, frame, savedDigest }: DefinitionEditorProps) {
  const [def, setDef] = React.useState<EngineDefinition>(initial);
  const [dirty, setDirty] = React.useState(false);
  const [selectedId, setSelectedId] = React.useState<string | null>(null);
  // The step whose sheet is open; clicking another step while it is open moves the sheet there.
  const [sheetId, setSheetId] = React.useState<string | null>(null);
  const [runOpen, setRunOpen] = React.useState(false);
  const [publishOpen, setPublishOpen] = React.useState(false);
  const [paletteOpen, setPaletteOpen] = React.useState(() => initial.nodes.length === 0);
  const [fullscreen, setFullscreen] = React.useState(false);
  const canvasRef = React.useRef<HTMLDivElement>(null);
  const flow = useReactFlow();

  const typeIndex = React.useMemo(() => indexTypes(types), [types]);
  const typeOf = React.useCallback((n: EngineNode) => typeIndex.get(typeKey(n.type, n.typeVersion)), [typeIndex]);

  // One history for what a person does to the steps: add, delete, move, connect and Tidy up. A setting typed in the step
  // sheet has its field's own undo, so it is written into the history instead and stays when a step change is undone.
  const history = React.useRef<UndoHistory<EngineDefinition>>(emptyHistory());
  const defNow = React.useRef(def);
  const show = React.useCallback((next: EngineDefinition) => {
    defNow.current = next;
    setDef(next);
    setDirty(true);
  }, []);
  const change = React.useCallback(
    (next: (d: EngineDefinition) => EngineDefinition, refits = false) => {
      const before = defNow.current;
      const after = next(before);
      if (after === before) return;
      history.current = recorded(history.current, before, refits);
      show(after);
    },
    [show],
  );
  const changeSettings = React.useCallback(
    (edit: (d: EngineDefinition) => EngineDefinition) => {
      history.current = revised(history.current, edit);
      show(edit(defNow.current));
    },
    [show],
  );

  // Each change goes to the working copy, which saves it and answers with its checks.
  const onChangeRef = React.useRef(onChange);
  onChangeRef.current = onChange;
  React.useEffect(() => {
    if (dirty) onChangeRef.current?.(def);
  }, [def, dirty]);
  const checking = !validation && !validateError;

  const errorNodes = React.useMemo(() => new Set((validation?.checks ?? []).filter((c) => c.level === 'error' && c.node).map((c) => c.node as string)), [validation]);
  // A warning (a fork with no Join, a mapping to a field the step never outputs) marks its step but never blocks a save.
  const warnNodes = React.useMemo(() => new Set((validation?.checks ?? []).filter((c) => c.level === 'warning' && c.node).map((c) => c.node as string)), [validation]);

  // Drawn ports per node, from the server type; edges are only drawn between ports that exist.
  const ports = React.useMemo(() => {
    const m = new Map<string, { inputs: Set<string>; outputs: Set<string> }>();
    for (const n of def.nodes) {
      const t = typeOf(n);
      m.set(n.id, { inputs: new Set(t ? inPorts(t).map((p) => p.name) : []), outputs: new Set(t ? outPorts(t, n.parameters).map((p) => p.name) : []) });
    }
    return m;
  }, [def.nodes, typeOf]);

  const [nodes, setNodes, onNodesChange] = useNodesState<DefinitionFlowNode>([]);
  const [edges, setEdges, onEdgesChange] = useEdgesState<Edge>([]);

  /** Selects one step, or none. React Flow holds which steps are selected, so a group stays selected when it moves. */
  const select = React.useCallback(
    (id: string | null) => {
      setSelectedId(id);
      setNodes((prev) => prev.map((n) => (!!n.selected === (n.id === id) ? n : { ...n, selected: n.id === id })));
    },
    [setNodes],
  );

  // React Flow keeps measurements, selection and drag state on its node objects, so the definition is mapped onto the
  // previous objects instead of replacing them.
  React.useEffect(() => {
    setNodes((prev) => {
      const byId = new Map(prev.map((p) => [p.id, p]));
      return def.nodes.map((n) => {
        const t = typeOf(n);
        const old = byId.get(n.id);
        return {
          ...old,
          id: n.id,
          type: 'definition' as const,
          // The checks can answer while a step is held; it stays under the pointer until the drag ends and is written back.
          position: (old?.dragging ? old.position : n.position) ?? old?.position ?? { x: 0, y: 0 },
          selected: old ? !!old.selected : n.id === selectedId,
          data: { ...definitionNodeData(n, t, def.nodes), hasError: errorNodes.has(n.id), hasWarning: warnNodes.has(n.id) },
        };
      });
    });
  }, [def.nodes, typeOf, selectedId, errorNodes, warnNodes, setNodes]);

  React.useEffect(() => {
    setEdges((prev) => {
      const selected = new Set(prev.filter((e) => e.selected).map((e) => e.id));
      return def.connections
        .filter((c) => ports.get(c.from.node)?.outputs.has(c.from.port) && ports.get(c.to.node)?.inputs.has(c.to.port))
        .map((c) => {
          const id = connectionId(c);
          return { id, source: c.from.node, sourceHandle: c.from.port, target: c.to.node, targetHandle: c.to.port, type: 'routed', selected: selected.has(id) };
        });
    });
  }, [def.connections, ports, setEdges]);

  // A step follows the pointer from the first pixel. Whether that was a move is settled on release, by the furthest point
  // the press reached: under SLIP it was a click, so the steps go back and nothing is stored.
  const press = React.useRef({ x: 0, y: 0, moved: false });
  // The canvas pans by itself at its edges only for a move; a click near an edge must not shift the view.
  const [moving, setMoving] = React.useState(false);
  const onNodeDragStart = React.useCallback((e: MouseEvent | TouchEvent | React.MouseEvent) => {
    const at = pointOf(e);
    press.current = { x: at.clientX, y: at.clientY, moved: false };
  }, []);
  const onNodeDrag = React.useCallback((e: MouseEvent | TouchEvent | React.MouseEvent) => {
    const at = pointOf(e);
    if (press.current.moved || Math.hypot(at.clientX - press.current.x, at.clientY - press.current.y) <= SLIP) return;
    press.current.moved = true;
    setMoving(true);
  }, []);

  // Positions are written back once a drag ends, for every node the drag moved (a selection drag moves several).
  const onNodeDragStop = React.useCallback(
    (e: MouseEvent | TouchEvent | React.MouseEvent, node: DefinitionFlowNode, dragged: DefinitionFlowNode[]) => {
      setMoving(false);
      const placed = new Map(defNow.current.nodes.map((n) => [n.id, n.position]));
      if (!press.current.moved) {
        const back = new Set(dragged.map((n) => n.id));
        setNodes((prev) => prev.map((n) => (back.has(n.id) ? { ...n, position: placed.get(n.id) ?? n.position } : n)));
        return;
      }
      const moved = new Map(dragged.map((n) => [n.id, n.position]));
      const still = (n: EngineNode) => {
        const to = moved.get(n.id);
        return !to || (to.x === n.position?.x && to.y === n.position?.y);
      };
      change((d) => (d.nodes.every(still) ? d : { ...d, nodes: d.nodes.map((n) => (still(n) ? n : { ...n, position: moved.get(n.id) })) }));
      // Dragging a step outside the selection drops the selection, so the step moved becomes the selected one.
      if (dragged.length === 1 && !node.selected && !e.metaKey && !e.ctrlKey) select(node.id);
    },
    [change, select, setNodes],
  );

  const onConnect = React.useCallback(
    (c: Connection) => {
      if (!c.sourceHandle || !c.targetHandle) return;
      const next = { from: { node: c.source, port: c.sourceHandle }, to: { node: c.target, port: c.targetHandle } };
      change((d) => (d.connections.some((x) => connectionId(x) === connectionId(next)) ? d : { ...d, connections: [...d.connections, next] }));
    },
    [change],
  );

  const removeNodes = React.useCallback(
    (ids: Set<string>, edgeIds: Set<string> = new Set()) => {
      if (!ids.size && !edgeIds.size) return;
      change((d) => ({ ...d, nodes: d.nodes.filter((n) => !ids.has(n.id)), connections: d.connections.filter((c) => !edgeIds.has(connectionId(c)) && !ids.has(c.from.node) && !ids.has(c.to.node)) }));
      setSelectedId((cur) => (cur && ids.has(cur) ? null : cur));
      setSheetId((cur) => (cur && ids.has(cur) ? null : cur));
    },
    [change],
  );

  const onDelete: OnDelete<DefinitionFlowNode, Edge> = React.useCallback(
    // A step goes with its connections in one change, so one undo brings all of it back.
    ({ nodes: gone, edges: goneEdges }) => removeNodes(new Set(gone.map((n) => n.id)), new Set(goneEdges.map((e) => e.id))),
    [removeNodes],
  );

  // With a step's panel open, the delete key acts only from the canvas or the panel itself. A control that is replaced
  // under the person drops focus to the page, where React Flow would take their next Backspace for the step.
  const onBeforeDelete = React.useCallback(async () => {
    const at = document.activeElement;
    return !sheetId || !!canvasRef.current?.contains(at) || !!at?.matches('[data-testid="step-sheet"]');
  }, [sheetId]);

  const addNode = (type: EngineNodeType) => {
    const rect = canvasRef.current?.getBoundingClientRect();
    const centre = rect ? flow.screenToFlowPosition({ x: rect.left + rect.width / 2, y: rect.top + rect.height / 2 }) : { x: 0, y: 0 };
    const offset = (def.nodes.length % 5) * 24;
    const id = uniqueNodeId(type.id, def.nodes);
    const node: EngineNode = { id, type: type.id, typeVersion: type.version, name: type.label };
    const fallback = { x: Math.round(centre.x - 120 + offset), y: Math.round(centre.y - 40 + offset) };
    const picked = def.nodes.find((n) => n.id === selectedId);
    const pickedType = picked ? typeOf(picked) : undefined;
    change((d) => attachAfter(d, node, type, picked && pickedType ? { node: picked, type: pickedType } : null, fallback));
    select(id);
    setSheetId(id);
  };

  const opened = def.nodes.find((n) => n.id === sheetId) ?? null;
  const steps: StepRefs = React.useMemo(() => {
    if (!opened) return { all: [], earlier: [] };
    const ref = (n: EngineNode): StepRef => ({ id: n.id, label: n.name || typeOf(n)?.label || n.id, type: n.type, typeLabel: typeOf(n)?.label ?? 'Step' });
    const before = upstream(def, opened.id);
    const others = def.nodes.filter((n) => n.id !== opened.id);
    return { all: others.map(ref), earlier: others.filter((n) => before.has(n.id)).map(ref) };
  }, [def, opened, typeOf]);
  // Steps in the order they run, left to right then top to bottom; the sheet's previous and next follow it.
  const runOrder = React.useMemo(() => [...def.nodes].sort((a, b) => (a.position?.x ?? 0) - (b.position?.x ?? 0) || (a.position?.y ?? 0) - (b.position?.y ?? 0)).map((n) => n.id), [def.nodes]);
  // A step as the problems list names it: its own name, else its type's, never its id.
  const nodeName = React.useCallback(
    (id: string) => {
      const n = def.nodes.find((x) => x.id === id);
      return n?.name || (n ? typeOf(n)?.label : undefined) || id;
    },
    [def.nodes, typeOf],
  );

  const selectNode = (id: string) => {
    select(id);
    setSheetId((cur) => (cur ? id : cur));
    const n = def.nodes.find((x) => x.id === id);
    if (!n?.position) return;
    const zoom = Math.max(flow.getZoom(), 0.8);
    // With the sheet open the step is centred in the part of the canvas the sheet leaves visible, so it is not hidden.
    const sheet = sheetId ? (document.querySelector('[data-testid="step-sheet"]')?.getBoundingClientRect().width ?? 0) : 0;
    flow.setCenter(n.position.x + 120 + sheet / 2 / zoom, n.position.y + 40, { zoom, duration: 300 });
  };

  // The step sheet sits over the canvas only, leaving the page header uncovered. The canvas moves when the header wraps or a
  // notice comes or goes, which changes its height, so its own size is watched as well as the window's.
  React.useEffect(() => {
    const root = document.documentElement;
    const place = () => root.style.setProperty('--step-sheet-top', `${Math.max(0, Math.round(canvasRef.current?.getBoundingClientRect().top ?? 0))}px`);
    place();
    const watch = new ResizeObserver(place);
    if (canvasRef.current) watch.observe(canvasRef.current);
    window.addEventListener('resize', place);
    return () => {
      watch.disconnect();
      window.removeEventListener('resize', place);
      root.style.removeProperty('--step-sheet-top');
    };
  }, [fullscreen, sheetId]);

  const triggerId = React.useMemo(() => def.nodes.find((n) => typeOf(n)?.group === 'trigger')?.id, [def.nodes, typeOf]);
  const fit = React.useCallback(() => wholeFit(flow), [flow]);

  // After a Tidy up or its Undo the view fits again once React Flow has the new positions.
  const refit = React.useCallback(() => window.setTimeout(() => readableFit(flow, canvasRef.current, triggerId), 50), [flow, triggerId]);
  /** Takes the last step change back, or puts it again; false when there is none. */
  const travel = React.useCallback(
    (go: typeof undone | typeof redone): boolean => {
      const to = go(history.current, defNow.current);
      if (!to) return false;
      history.current = to.history;
      show(to.value);
      const held = (id: string | null) => (id && to.value.nodes.some((n) => n.id === id) ? id : null);
      setSelectedId(held);
      setSheetId(held);
      if (to.refit) refit();
      return true;
    },
    [show, refit],
  );
  const tidy = React.useCallback(async () => {
    if (readOnly || def.nodes.length === 0) return;
    const layout = await layoutDefinition(def, types);
    change((d) => applyLayout(d, layout), true);
    refit();
    // The note outlives the next change, which its Undo must not take back in place of Tidy up.
    const depth = history.current.past.length;
    const tidied = history.current.past.at(-1)?.value;
    toast('Steps tidied', { action: { label: 'Undo', onClick: () => history.current.past.length === depth && history.current.past.at(-1)?.value === tidied && travel(undone) } });
  }, [readOnly, def, types, change, refit, travel]);

  // The first view waits for React Flow to measure the nodes; fitting before that sees zero-sized nodes.
  const measured = useNodesInitialized();
  const fitted = React.useRef(false);
  React.useEffect(() => {
    if (measured && !fitted.current) {
      fitted.current = true;
      readableFit(flow, canvasRef.current, triggerId);
      // The canvas opens with focus, so its keys work at once; a field the page already focused keeps it.
      if (document.activeElement === document.body) canvasRef.current?.focus({ preventScroll: true });
    }
  }, [measured, flow, triggerId]);

  React.useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if ((e.metaKey || e.ctrlKey) && !e.altKey && e.key.toLowerCase() === 'z' && !readOnly && !typing(e)) {
        if (travel(e.shiftKey ? redone : undone)) e.preventDefault();
        return;
      }
      if (e.metaKey || e.ctrlKey || e.altKey) return;
      // The open sheet closes itself on Escape (it is the top layer); with no sheet open, Escape leaves fullscreen.
      if (e.key === 'Escape') {
        if (!sheetId && !typing(e)) setFullscreen(false);
        return;
      }
      if (typing(e)) return;
      // Letters act only while the canvas has focus (a click on it or Tab into it): typed elsewhere on the page they
      // added steps and zoomed the canvas.
      if (!canvasRef.current?.contains(document.activeElement)) return;
      const key = e.key.toLowerCase();
      if (key === 'f') setFullscreen((f) => !f);
      else if (key === '1') fit();
      else if (key === '0') void flow.zoomTo(1);
      else if (key === '+' || key === '=') void flow.zoomIn();
      else if (key === '-' || key === '_') void flow.zoomOut();
      else if (key === 's' && triggerId) selectNode(triggerId);
      else if (key === 'n' && !readOnly) setPaletteOpen(true);
      else if (key === 't' && !readOnly) void tidy();
      else if (key === 'enter' && selectedId) setSheetId(selectedId);
      else return;
      e.preventDefault();
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  });

  // The canvas saves itself, so Save now is in the More actions menu and not in the row.
  useShortcut({ id: 'save', label: 'Save', combo: SAVE_COMBO, run: () => save && !save.disabled && !save.saving && save.onSave() }, !readOnly && !!save);

  const problemsNote = validation ? (validation.checks.length ? undefined : 'No problems') : validateError ? 'Checks not read' : undefined;
  const actions = (
    <RecordActions
      status={
        <>
          <ProblemsChip validation={validation} checking={checking} failed={validateError} nodeName={nodeName} onSelectNode={(id) => { selectNode(id); setSheetId(id); }} />
          {saveState}
        </>
      }
      // Starting any run is a builder's or admin's step (runs/start); the server refuses the rest, so the button shows only to them.
      // It names no mode: the dialog chooses it, on Test for a person who may test.
      test={
        !readOnly && (
          <Button type="button" variant="outline" size="sm" className={save?.failed ? 'max-sm:hidden' : undefined} title="Start run" onClick={() => setRunOpen(true)} data-testid="definition-start-run">
            <Play /> <span className="max-xl:sr-only">Start run</span>
          </Button>
        )
      }
      primary={
        readOnly ? (
          <>
            <ViewOnlyBadge />
            {/* Someone who may only read a draft still sees that it waits on a publish, and why they cannot start it. */}
            {canPublish === false && lifecycle.stage === 'draft' && !lifecycle.review && <LockedReason area="workflows" action="publish" label="Publish" size="sm" compact />}
            <WorkflowMenu lifecycle={lifecycle} note={problemsNote} />
          </>
        ) : (
          <LifecycleActions problemsNote={problemsNote} lifecycle={lifecycle} changed={changed} saving={saving} save={save} onPublish={() => setPublishOpen(true)} onSetPaused={setPaused} pausing={pausing} canPublish={canPublish !== false} onStartRun={() => setRunOpen(true)} />
        )
      }
    />
  );

  const canvas = (
    <div
      ref={canvasRef}
      tabIndex={-1}
      onMouseDown={(e) => {
        // A click on the canvas gives it focus, so its keys work; a click on a control inside keeps the control's. React
        // also bubbles a mousedown from a portaled panel (the step picker) to this handler; focusing the canvas then
        // closes the panel before the click lands, so only a target inside the canvas's own DOM counts.
        const target = e.target as HTMLElement;
        if (canvasRef.current?.contains(target) && !target.closest('input, textarea, select, button, a, [contenteditable="true"]')) canvasRef.current.focus({ preventScroll: true });
      }}
      // In a page it runs over PageLayout's compact inset (px-4 lg:px-6) to the page's edges; the header's line is its top border.
      className={cn(
        'min-w-0 flex-1 overflow-hidden focus-visible:-outline-offset-2',
        fullscreen ? 'fixed inset-0 z-40 bg-background' : cn('relative min-h-[28rem] bg-muted/30', frame ? '-mx-4 border-t lg:-mx-6' : 'rounded-xl border')
      )}
      data-testid="definition-canvas"
      data-fullscreen={fullscreen ? 'true' : undefined}
    >
      <RoutedLines nodes={nodes}>
      <ReactFlow<DefinitionFlowNode, Edge>
        nodes={nodes}
        edges={edges}
        nodeTypes={definitionNodeTypes}
        edgeTypes={routedEdgeTypes}
        onNodesChange={onNodesChange}
        onEdgesChange={onEdgesChange}
        onNodeDragStart={onNodeDragStart}
        onNodeDrag={onNodeDrag}
        onNodeDragStop={onNodeDragStop}
        nodeDragThreshold={0}
        nodeClickDistance={SLIP}
        autoPanOnNodeDrag={moving}
        // A click selects, not the press: a press on one of several selected steps moves them all.
        selectNodesOnDrag={false}
        onConnect={onConnect}
        onBeforeDelete={onBeforeDelete}
        onDelete={onDelete}
        nodesDraggable={!readOnly}
        nodesConnectable={!readOnly}
        deleteKeyCode={readOnly ? null : undefined}
        // One click opens the step's settings; React Flow reports a drag as no click, so moving a step leaves it shut.
        // With Command (Control on Windows) React Flow adds the step to the selection or takes it out, and no panel opens.
        onNodeClick={(e, n) => {
          if (e.metaKey || e.ctrlKey) return setSelectedId((cur) => (n.selected ? (cur === n.id ? null : cur) : n.id));
          select(n.id);
          setSheetId(n.id);
        }}
        onSelectionStart={() => setSelectedId(null)}
        // A second click on a step opens it too; the canvas must not zoom in on it as well.
        zoomOnDoubleClick={false}
        onPaneClick={() => select(null)}
        defaultEdgeOptions={{ type: 'routed', style: { stroke: 'var(--muted-foreground)', strokeWidth: 1.5 } }}
        minZoom={MIN_ZOOM}
        maxZoom={1.5}
        proOptions={{ hideAttribution: true }}
      >
        <Background variant={BackgroundVariant.Dots} gap={20} size={1} color="var(--border)" />
        {!readOnly && (
          <Panel position="top-left">
            <StepList
              types={types}
              open={paletteOpen}
              onOpenChange={setPaletteOpen}
              startTab={def.nodes.length === 0 ? 'trigger' : 'all'}
              onAdd={(t) => {
                addNode(t);
                setPaletteOpen(false);
              }}
            />
          </Panel>
        )}
        <Panel position="top-right" className="flex items-center gap-2">
          <div className="flex items-center gap-2">
            <Popover>
              <PopoverTrigger asChild>
                <Button type="button" variant="outline" size="icon" className="bg-card max-sm:hidden" aria-label="Keyboard shortcuts" title="Keyboard shortcuts">
                  <Keyboard />
                </Button>
              </PopoverTrigger>
              <PopoverContent align="end" className="w-72">
                <p className="mb-1 text-sm font-medium">Keyboard shortcuts</p>
                <Rows>
                  {SHORTCUTS.map(([what, key]) => (
                    <Row
                      key={what}
                      title={what}
                      trailing={
                        <Badge variant="outline" className="font-mono">
                          {key}
                        </Badge>
                      }
                    />
                  ))}
                </Rows>
              </PopoverContent>
            </Popover>
            <CanvasControls isFullscreen={fullscreen} onToggleFullscreen={() => setFullscreen((f) => !f)} onFit={fit} onTidy={readOnly ? undefined : () => void tidy()} />
          </div>
        </Panel>
        {def.nodes.length > 0 && (
          <MiniMap
            pannable
            zoomable
            ariaLabel="Overview of the workflow"
            className="!rounded-lg !border !bg-card max-sm:!hidden"
            style={{ width: 200, height: 96 }}
            bgColor="var(--card)"
            maskColor="color-mix(in oklch, var(--muted) 60%, transparent)"
            nodeColor="var(--border)"
            nodeStrokeColor="var(--muted-foreground)"
            nodeStrokeWidth={2}
            nodeBorderRadius={8}
          />
        )}
      </ReactFlow>
      </RoutedLines>
    </div>
  );

  return (
    <>
      {frame ? (
        frame({ actions, canvas })
      ) : (
        <div className="flex min-h-0 min-w-0 flex-1 flex-col gap-4">
          <div className="flex flex-wrap items-center justify-end gap-2">{actions}</div>
          {canvas}
        </div>
      )}
      <StepSheet
        node={opened}
        type={opened ? typeOf(opened) : undefined}
        workflowId={def.id}
        steps={steps}
        checks={(validation?.checks ?? []).filter((c) => c.node === opened?.id)}
        order={runOrder}
        readOnly={readOnly}
        savedDigest={savedDigest}
        onClose={() => setSheetId(null)}
        // The step that opened the sheet may have re-rendered away, so the canvas takes focus and its keys (N, S, Enter)
        // keep working after Esc.
        onClosedFocus={() => canvasRef.current?.focus({ preventScroll: true })}
        onMove={selectNode}
        onChange={(patch) => opened && changeSettings((d) => patchNode(d, opened.id, patch, typeOf(opened)))}
        onDelete={() => opened && removeNodes(new Set([opened.id]))}
      />
      <StartDefinitionRunDialog open={runOpen} onOpenChange={setRunOpen} workflowId={def.id} workflowName={def.name || def.id} latestVersion={lifecycle.version} liveVersion={lifecycle.liveVersion} paused={lifecycle.paused} onStart={startRun} startForm={lifecycle.startForm} onStartForm={startByHand} />
      <PublishDefinitionDialog
        open={publishOpen}
        onOpenChange={setPublishOpen}
        workflowId={def.id}
        nodeName={nodeName}
        agentOf={(id) => {
          const agent = def.nodes.find((n) => n.id === id)?.parameters?.agent;
          return typeof agent === 'string' ? agent : null;
        }}
        onFix={(id) => {
          setPublishOpen(false);
          selectNode(id);
          setSheetId(id);
        }}
        onRequest={async (note) => {
          const r = await requestPublish(note);
          toast.success(r.status === 'approved' ? 'Published: the new version is live' : 'Sent for review');
        }}
      />
    </>
  );
}

/** The v2 definition editor: types, ports and checks all come from the server. */
export function DefinitionEditor(props: DefinitionEditorProps) {
  return (
    <ReactFlowProvider>
      <EditorInner {...props} />
    </ReactFlowProvider>
  );
}
