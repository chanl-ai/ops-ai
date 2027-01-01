import { type CallRow, callRows, named, rowsOf, sends, shownChoices, unshownRows } from '../../lib/call-rows.ts';
import { plural } from '../../lib/format.ts';
import { MASK_WORDS, shownMasked } from '../../lib/masked-values.ts';
import { asFormRead, needsCheck } from '../../lib/read-rows.ts';
import { dateCell, isIsoDate } from '../../lib/widgets/table-columns.ts';
import type { ActionField, DocumentRead, Review, TaskAction, TypedTask } from '@/lib/types/domain';
import type { KindNode } from '@/lib/types/widgets';

/**
 * A Human Task as the page draws it (design: the Human Task redesign, version 2):
 * one question, the evidence for it, what to decide on, and everything else under Details. Built from today's review
 * data here, and nowhere else, so the task types replace this one function. No engine words (gates, run ids, event
 * names, raw calls) reach `question`, `evidence`, `decide` or `consequence`; they live in `details`.
 */
export interface TaskView {
  question: string;
  /** Shown beside the decision (a document, an email): two panes from 1024px when present. */
  evidence: KindNode[];
  /** What the person decides on or corrects. */
  decide: KindNode[];
  /** Folded by default. */
  details: KindNode[];
  /** Engine detail (task type, step, policy, run, its event log): folded again inside Details. */
  technical?: KindNode[];
  /** The main action's effect, said once in the footer. */
  consequence: string;
  /** A review whose type has no regions yet draws today's body inside the page instead. */
  legacy: boolean;
  /** A typed task's actions, in its type's order; absent for a review the page decides with today's forms. */
  actions?: TaskAction[];
  /** The action the AI assist suggests, by name: marked on its button, never chosen for the person. */
  suggested?: string;
  /** A typed read check's values, for the key-field confirmations its Approve waits for. */
  read?: DocumentRead;
}

type Data = Record<string, unknown>;
type EmailNode = Extract<KindNode, { type: 'email' }>;
const text = (v: unknown) => (typeof v === 'string' ? v : '');
const pairsOf = (v: unknown) =>
  (Array.isArray(v) ? v : [])
    .filter((x): x is Data => !!x && typeof x === 'object')
    .map((x) => ({ label: text(x.label) || text(x.name), value: typeof x.value === 'number' ? x.value : text(x.value) || String(x.value ?? '') }))
    .filter((x) => x.label);
const factOf = (facts: { label: string; value: string | number }[], label: string) => String(facts.find((f) => f.label.toLowerCase() === label.toLowerCase())?.value ?? '');
const attachmentsOf = (v: unknown): EmailNode['attachments'] =>
  (Array.isArray(v) ? v : [])
    .filter((x): x is Data => !!x && typeof x === 'object')
    .map((x) => ({
      name: text(x.name) || text(x.fileName),
      fileId: text(x.fileId) || text(x.id) || undefined,
      type: text(x.type) || text(x.mime) || undefined,
      size: typeof x.size === 'number' ? x.size : undefined,
    }))
    .filter((a) => a.name);
const emailOf = (e: Omit<EmailNode, 'type'>): EmailNode => ({ type: 'email', ...e });
const REPLY = 'The reply';

/**
 * The built-in Decision says this of Reject when its step says nothing. Nobody has read where the step's Reject leads,
 * and a workflow may well go on after one, so the page says only what is sure.
 */
const REJECT_UNREAD = 'The workflow stops here.';
const sure = (a: TaskAction): TaskAction => (a.consequence === REJECT_UNREAD ? { ...a, consequence: 'This is rejected.' } : a);

/**
 * A typed task as the page's regions: the server bound each region from the task's params, so this only
 * chooses the kind that draws it. The question is the header's; a document or a received email is the evidence, and a
 * message joins it when there is one; why it waits, facts, the write and the form are what the person decides on;
 * history and the engine's own facts fold under Details.
 */
function typedView(r: Review, task: TypedTask, details: KindNode[]): TaskView {
  const regions = Object.fromEntries(task.regions.map((x) => [x.region, x.data])) as Record<string, Data | undefined>;
  const evidence: KindNode[] = [];
  const decide: KindNode[] = [];
  const facts = pairsOf(regions.facts?.facts);
  const doc = regions.document;
  const fileId = text(doc?.file) || r.read?.fileId || '';
  const regionBoxes = Array.isArray(doc?.boxes) ? (doc!.boxes as Extract<KindNode, { type: 'viewer' }>['boxes']) : [];
  if (fileId) evidence.push({ type: 'viewer', fileId, boxes: regionBoxes?.length || !r.read ? regionBoxes : boxesOf(r.read) });
  const received = doc?.received as Data | undefined;
  if (received)
    evidence.push(
      emailOf({
        label: 'Received',
        from: text(received.from),
        to: text(received.to) || factOf(facts, 'From'),
        subject: text(received.subject),
        date: text(received.date) || text(received.receivedAt) || text(received.at),
        body: text(received.body) || text(received.text) || text(received.summary),
        html: text(received.html) || undefined,
        attachments: attachmentsOf(received.attachments),
      }),
    );
  const message = text(regions.message?.text);
  // Replies that choices send are drawn under each choice (withCall), so the step's own text is not the one sent.
  const reply = named(r) ? undefined : r.reply;
  if (reply || (!named(r) && message && (evidence.length || received))) {
    (evidence.length ? evidence : decide).push(
      emailOf({
        label: REPLY,
        from: reply?.mailbox || factOf(facts, 'From'),
        to: reply?.to || factOf(facts, 'To') || text(received?.from),
        subject: reply?.subject || (text(received?.subject) ? `Re: ${text(received?.subject)}` : ''),
        body: reply?.body || message,
      }),
    );
  } else if (message) {
    (evidence.length ? evidence : decide).push({ type: 'document', name: 'Why it was asked', passage: message });
  }
  // The AI assist comes first when the team has it on, labelled as AI so nobody reads it as the record.
  const assist = regions.assist;
  if (assist?.pending)
    decide.push({ type: 'entity', title: 'AI assist', category: 'AI', subtitle: 'Writing a summary and a suggestion…', fields: [] });
  else if (assist) {
    const formFields = (Array.isArray(regions.form?.fields) ? regions.form!.fields : []) as Data[];
    const labelOf = (key: string) => text(formFields.find((f) => f.key === key)?.label) || key;
    const doubtful = Array.isArray(assist.doubtful) ? (assist.doubtful as string[]).map(labelOf) : [];
    const suggestion = assist.suggestion as Data | null | undefined;
    const actionLabel = suggestion ? task.actions.find((a) => a.name === text(suggestion.action))?.label : undefined;
    decide.push({
      type: 'entity',
      title: 'AI assist',
      category: 'AI',
      subtitle: text(assist.question) || undefined,
      fields: [
        { label: 'Summary', value: text(assist.summary) },
        { label: 'Worth checking', value: doubtful.join(', ') },
        { label: 'Suggests', value: actionLabel ? `${actionLabel}${text(suggestion?.reason) ? ` · ${text(suggestion?.reason)}` : ''}` : '' },
      ].filter((f) => f.value),
    });
  }
  const why = regions.why_source;
  const whyFields = [
    { label: 'Why it waits', value: text(why?.why) },
    { label: 'Where it came from', value: text(why?.source) },
  ].filter((x) => x.value);
  if (whyFields.length) decide.push({ type: 'entity', title: 'Why it is here', fields: whyFields });
  const question = text(regions.header?.title) || r.question || r.title || '';
  // A sender, recipient or subject the email beside the card already shows is not listed again.
  const mails = [...evidence, ...decide].filter((n): n is EmailNode => n.type === 'email');
  const inEmail = (f: { label: string; value: string | number }) => {
    const key = f.label.toLowerCase();
    return (key === 'from' || key === 'to' || key === 'subject') && mails.some((m) => m[key] === String(f.value));
  };
  const unsaid = facts.filter((f) => !inEmail(f));
  if (unsaid.length) decide.push({ type: 'entity', title: task.type.name, fields: unsaid });
  // The review's own read, when the server still sends it, carries what correcting and confirming need (records,
  // corrections, key fields); the form region's copy is the fallback.
  const read = r.read ?? (regions.form ? asFormRead(fileId, regions.form.fields) : undefined);
  if (read) decide.push({ type: 'field_check', read });
  // The cases the run and its child runs opened (the type's `cases` region, else the reply preview): one row per case,
  // by its subject, opening its case.
  const regionCases = Array.isArray(regions.cases?.cases) ? (regions.cases!.cases as Data[]).map((c) => ({ caseId: text(c.caseId) || null, subject: text(c.subject) || null })) : [];
  const cases = regionCases.length ? regionCases : (r.reply?.cases ?? []);
  if (cases.length)
    decide.push({ type: 'entity', title: 'Cases this covers', fields: cases.map((c) => ({ label: c.subject || 'Opening', value: c.caseId ? 'Open case' : 'Opening', href: c.caseId ? `/work/cases/${encodeURIComponent(c.caseId)}` : undefined })) });
  const history = (Array.isArray(regions.history?.events) ? regions.history!.events : []) as Data[];
  const historyNodes: KindNode[] = history.length
    ? [{ type: 'timeline', title: 'What happened before', events: history.map((e) => ({ at: text(e.at), title: text(e.title) || text(e.text) || text(e.label), detail: text(e.detail) || undefined })) }]
    : [];
  return {
    // A read is asked by what it holds ("Check 2 key fields read from TEST012.pdf"), the same words on its list row.
    question: (read && readQuestion(read)) || question,
    evidence,
    decide,
    details: [...historyNodes, ...details],
    consequence: '',
    legacy: false,
    actions: task.actions.map(sure),
    suggested: assist?.suggestion ? text((assist.suggestion as Data).action) || undefined : undefined,
    read,
  };
}

const pairs = (rows: [string, string | number | null | undefined][]) => rows.filter(([, v]) => v !== null && v !== undefined && v !== '').map(([label, value]) => ({ label, value: value as string | number }));

/**
 * Where the review came from and how it is governed. What a person reads (the workflow, who decides, the deadline) is
 * Details; what the engine knows it by (task type, step, policy, run, its event log) is folded again under it.
 */
function detailsOf(r: Review): { details: KindNode[]; technical: KindNode[] } {
  // Who decides is the deciding team the header names, so the page says it one way; the policy's role name is engine detail.
  const decider = r.decidingTeam ? (r.decidingTeam.name ?? r.decidingTeam.id) : r.policy?.reviewers;
  // "8h (workspace)" is where the deadline is set; said in words.
  const deadline = r.policy?.sla?.replace(/\s*\((workspace|team)\)$/, (_m, scope: string) => `, the ${scope === 'team' ? "team's" : 'workspace'} default`);
  const facts: Extract<KindNode, { type: 'entity' }>['fields'] = pairs([
    ['Workflow', r.workflowName],
    ['Decided by', decider],
    ['Deadline', deadline],
    ['If no one decides', r.policy?.onTimeout],
  ]);
  // A case by its name; without one sent, More still opens it.
  if (r.caseId && r.caseTitle) facts.push({ label: 'Case', value: r.caseTitle, href: `/work/cases/${encodeURIComponent(r.caseId)}` });
  const engine = pairs([
    // Which form a person decided on, and which version of it.
    ['Task type', r.task ? `${r.task.type.name} · v${r.task.type.version}` : undefined],
    ['Step', r.stepName ?? undefined],
    ['Policy', r.policy?.name],
    ['Run', r.runId ?? undefined],
  ]);
  const details: KindNode[] = facts.length ? [{ type: 'entity', title: 'Where it came from', fields: facts }] : [];
  const technical: KindNode[] = engine.length ? [{ type: 'entity', title: 'How the engine knows it', fields: engine }] : [];
  if (r.evidence?.length) technical.push({ type: 'timeline', title: 'What the run did', events: r.evidence.map((e) => ({ at: '', title: e.label, detail: e.detail })) });
  return { details, technical };
}

/** Where each read value sits on the page, marked when it needs a person's check. */
function boxesOf(read: DocumentRead): Extract<KindNode, { type: 'viewer' }>['boxes'] {
  return read.records.flatMap((rec) => Object.entries(rec.fields).flatMap(([key, f]) => (f.boxes ?? []).map((b) => ({ key, ...b, check: needsCheck(f) }))));
}

/** A read's question: its key fields when the document type marks any, else the values still in doubt, else all of them. */
function readQuestion(read: DocumentRead): string {
  const per = Math.max(1, read.records.length);
  const file = read.fileName ?? 'the file';
  const keys = read.schema.filter((f) => f.keyField).length * per;
  const doubtful = read.records.reduce((n, rec) => n + Object.values(rec.fields).filter(needsCheck).length, 0);
  return keys ? `Check ${plural(keys, 'key field')} read from ${file}` : doubtful ? `Check ${plural(doubtful, 'field')} read from ${file}` : `Confirm the ${plural(read.schema.length * per, 'field')} read from ${file}`;
}

const words = (key: string) => {
  const s = key.replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[_-]+/g, ' ').trim().toLowerCase();
  return s.charAt(0).toUpperCase() + s.slice(1);
};
const shown = (v: unknown): string =>
  v === null || v === undefined ? '' : Array.isArray(v) ? v.map(shown).filter(Boolean).join(', ') : typeof v === 'object' ? Object.entries(v as Data).map(([k, x]) => `${words(k)}: ${shown(x)}`).join(' · ') : String(v);

/** What a value left empty reads as: the service's word on a call's rows, so a missing amount is noticed. */
const EMPTY = '(empty)';
/** The engine's address of a record (`case_1793aa6f8294`): nothing a person decides on. */
const RECORD_ADDRESS = /^[a-z]+_[0-9a-f]{12,}$/;
const isAddress = (v: unknown) => typeof v === 'string' && RECORD_ADDRESS.test(v);
/** A number that names something is read digit by digit, never grouped as an amount. */
const NAMES_A_THING = /\b(id|no|number|code|year|phone|account|reference)\b/i;

function cell(key: string, v: unknown): string {
  if (Array.isArray(v)) return v.map((x) => cell(key, x)).filter((x) => x !== EMPTY).join(', ') || EMPTY;
  if (typeof v === 'boolean') return v ? 'Yes' : 'No';
  if (typeof v === 'number') return NAMES_A_THING.test(words(key)) ? String(v) : v.toLocaleString('en-CA', { maximumFractionDigits: 20 });
  const said = v === null || v === undefined || typeof v === 'object' ? '' : String(v).trim();
  return isIsoDate(said) ? dateCell(said) : said || EMPTY;
}

/** A value as rows, one per field, a record inside it named "Member · Name" as the service names a call's inputs. */
function summaryRows(label: string, key: string, v: unknown): CallRow[] {
  const under = (name: string) => (label ? `${label} · ${name}` : name);
  if (Array.isArray(v) && v.some((x) => x && typeof x === 'object')) return v.flatMap((x, i) => summaryRows(under(String(i + 1)), key, x));
  if (v && typeof v === 'object' && !Array.isArray(v) && Object.keys(v).length) return Object.entries(v as Data).flatMap(([k, x]) => summaryRows(under(words(k)), k, x));
  const kept = Array.isArray(v) ? v.filter((x) => !isAddress(x)) : v;
  const onlyAddresses = isAddress(v) || (Array.isArray(v) && v.length > 0 && (kept as unknown[]).length === 0);
  const value = cell(key, kept);
  return onlyAddresses || (value === EMPTY && /\bid$/i.test(words(key))) ? [] : [{ label: label || 'Summary', value }];
}

/**
 * A summary that travels as JSON, as data; undefined when it is words. Masking writes its token where a number stood
 * (`"memberId": [account]`), which is no longer JSON, so such a token is read as text.
 */
function summaryData(summary: string): unknown {
  const tokens = Object.keys(MASK_WORDS).filter((t) => t.startsWith('[')).map((t) => t.slice(1, -1)).join('|');
  for (const text of [summary, summary.replace(new RegExp(`([:,[]\\s*)\\[(${tokens})\\](?=\\s*[,}\\]])`, 'g'), '$1"[$2]"')]) {
    try {
      const data: unknown = JSON.parse(text);
      return data && typeof data === 'object' ? shownMasked(data) : undefined;
    } catch {
      // Words, or the masked form the second try reads.
    }
  }
  return undefined;
}

/** A whole value that is a number, with or without its thousands marks. */
const NUMBER = /^-?(\d+|\d{1,3}(,\d{3})+)(\.\d+)?$/;
const plain = (v: string) => (NUMBER.test(v) ? v.replace(/,/g, '').replace(/(\.\d*?)0+$/, '$1').replace(/\.$/, '') : v);
/** What a summary row says, to leave it out when a fact says it: the service writes 8100 as 8,100.00. */
const said = (label: string, value: unknown) => `${label.trim().toLowerCase()}\n${plain(String(value ?? ''))}`;

const isDisagreement = (x: unknown) => !!x && typeof x === 'object' && !Array.isArray(x) && Array.isArray((x as Data).values);

/**
 * What a review step's author wrote for the reviewer to read (its summary, sent as `proposal`), less what `view`
 * already shows. A list of disagreements ({field, values: [{source, value}]}) is a card of its own, one row per field
 * with every source's value; the rest is one card of label and value.
 */
function summaryNodes(r: Review, view: TaskView): KindNode[] {
  const summary = r.proposal?.trim();
  if (!summary) return [];
  const data = summaryData(summary);
  if (data === undefined) {
    // A plan an agent step proposed (compiler.plan_text): its title, then one numbered line per step.
    const [title, ...rest] = summary.split('\n').map((line) => line.trim()).filter(Boolean);
    if (rest.length) return [{ type: 'brief', title, sections: [{ title: rest.every((l) => /^\d+\. /.test(l)) ? 'Steps' : 'Summary', items: rest.map((text) => ({ text })) }] }];
    // The service words a waiting call, a read or a reply itself, and the page draws each of those already.
    const worded = r.origin?.kind !== 'workflow' || r.consequence || r.actionTool || r.read || r.reply;
    const said = JSON.stringify([view.question, view.evidence, view.decide]).includes(JSON.stringify(summary).slice(1, -1));
    if (worded || said) return [];
    const unreadable = /^(\{|\[\s*[[{"])/.test(summary);
    return [{ type: 'entity', title: 'Summary', fields: [{ label: 'To read', value: unreadable ? 'This summary cannot be shown.' : shownMasked(summary) }] }];
  }
  const entries = Object.entries(Array.isArray(data) ? { '': data } : (data as Data));
  const apart = entries.filter(([, v]) => Array.isArray(v) && v.length && v.every(isDisagreement)) as [string, Data[]][];
  const nodes: KindNode[] = [];
  for (const [key, list] of apart) {
    const fields = list
      .map((x) => ({ label: words(text(x.field) || 'value'), value: (x.values as Data[]).map((v) => `${text(v.source) ? `${words(text(v.source))}: ` : ''}${shown(v.value)}`).join(' · ') }))
      .filter((f) => f.value);
    if (fields.length) nodes.push({ type: 'entity', title: words(key) || 'Disagreements', fields });
  }
  const facts = view.decide.flatMap((n) => (n.type === 'entity' ? n.fields : []));
  const seen = new Set(facts.flatMap((f) => [said(f.label, f.value), said(f.label, cell(f.label, f.value))]));
  const rows = entries
    .filter((e) => !apart.includes(e as [string, Data[]]))
    .flatMap(([k, v]) => summaryRows(words(k), k, v))
    .filter((row) => !seen.has(said(row.label, row.value)));
  return rows.length ? [...nodes, { type: 'entity', title: 'Summary', fields: rows }] : nodes;
}

/** Today's review as the page's regions. */
export function taskView(r: Review): TaskView {
  const { details, technical } = detailsOf(r);
  const view = regionsOf(r, details);
  // A task with no regions of its own (legacy) draws the review's body, which already shows the proposal.
  return { ...view, decide: view.legacy ? view.decide : withCall(r, [...(isCallLine(r) ? [] : summaryNodes(r, view)), ...view.decide], view.evidence), technical };
}

/** Whether the proposal is the sentence of the call itself, whose values are rows: a reply's lines are not a plan's steps. */
const isCallLine = (r: Review) => !!r.actionFields?.length && r.actionFields.every((f) => r.proposal?.includes(f.value));

/** What a choice or the held call does and sends, drawn above the page's own buttons. */
const preview = (title: string, summary: string | null | undefined, fields: ActionField[] | undefined): KindNode => ({
  type: 'confirm',
  title,
  summary: summary ?? undefined,
  details: (fields ?? []).map((f) => ({ label: f.label || '(no name)', value: f.value })),
  confirm: { label: title, reply: '' },
  actionsOff: true,
});

/** What the reply's email shows of its call, as rows. A body with markup is drawn without some of it, so its row stays. */
const emailRows = (n: EmailNode) => [
  { label: 'Mailbox', value: n.from },
  { label: 'To', value: n.to },
  { label: 'Subject', value: n.subject },
  ...(n.body?.includes('<') ? [] : [{ label: 'Body', value: n.body }]),
];

/** The decision's nodes with every value the waiting call sends: the rows none of them, nor the reply's email, shows are added. */
function withCall(r: Review, nodes: KindNode[], evidence: KindNode[]): KindNode[] {
  const choices = shownChoices(r).filter(sends);
  // Each choice is shown whole under its name, so it is clear which one sends what; some tasks have drawn them already.
  const apart = named(r) && !nodes.some((n) => n.type === 'confirm') ? choices.map((o) => preview(o.label ?? o.name, o.consequence, o.fields)) : [];
  const decide = [...nodes, ...apart];
  const emails = [...evidence, ...decide].filter((n): n is EmailNode => n.type === 'email' && n.label === REPLY);
  const shown = [...emails.flatMap(emailRows), ...decide.flatMap((n) => (n.type === 'entity' ? n.fields : n.type === 'confirm' ? (n.details ?? []) : []))];
  const held = callRows(r);
  const rows = unshownRows([...held, ...unshownRows(rowsOf(choices.length === 1 ? choices[0].fields : []), held)], shown);
  // Rows that one choice alone sends say which choice it is.
  const only = choices.length === 1 ? ` · ${choices[0].label ?? choices[0].name}` : '';
  return rows.length ? [...decide, preview(`What it changes${only}`, undefined, rows)] : decide;
}

function regionsOf(r: Review, details: KindNode[]): TaskView {
  if (r.task) return typedView(r, r.task, details);
  if (r.read) {
    return {
      question: readQuestion(r.read),
      evidence: r.read.fileId ? [{ type: 'viewer', fileId: r.read.fileId, name: r.read.fileName ?? 'the file', boxes: boxesOf(r.read) }] : [],
      decide: [{ type: 'field_check', read: r.read }],
      details,
      consequence: named(r) ? '' : 'Approve: the workflow continues with these values. Reject: these values are not used.',
      legacy: false,
    };
  }
  // A case by its subject; the id is engine detail and stays under Details.
  const caseRows = (r.reply?.cases ?? []).map((c, i) => ({ label: `Case ${i + 1}`, value: c.caseId ? (c.subject ?? 'Opened') : 'Opening' }));
  const cases: KindNode[] = caseRows.length ? [{ type: 'entity', title: 'Cases this covers', fields: caseRows }] : [];
  if (r.reply && !named(r)) {
    return {
      question: `Send this reply to ${r.reply.to}?`,
      evidence: [
        emailOf({
          label: REPLY,
          from: r.reply.mailbox ?? '',
          to: r.reply.to,
          subject: r.reply.subject,
          body: r.reply.body,
        }),
      ],
      decide: cases,
      details,
      consequence: `Approve: the reply goes to ${r.reply.to} from ${r.reply.mailbox ?? 'the workspace sender'}. Reject: nothing is sent.`,
      legacy: false,
    };
  }
  if (r.egressHost) {
    const { host, app, requestedBy } = r.egressHost;
    return {
      question: r.title,
      evidence: [],
      decide: [{ type: 'entity', title: 'The request', fields: [{ label: 'Host', value: host }, { label: 'App', value: app }, { label: 'Asked by', value: requestedBy }] }],
      details,
      consequence: `Approve: ${host} is added to the allowed hosts and ${app} can call it. Refuse: ${requestedBy} sees your reason.`,
      legacy: false,
    };
  }
  const special = r.toolModule || r.publish || r.modelValidation || r.skillPublish || r.agentPublish || r.templateSubmission;
  if (special) return { question: r.title, evidence: [], decide: [], details, consequence: '', legacy: true };
  // A held action: the document it is about and the agent's reason first; then what each choice does and sends, as
  // the server words it. The question is the server's too, so no tool name or raw value reaches the page.
  const reason = r.reasoning?.filter(Boolean) ?? [];
  const evidence: KindNode[] = [];
  if (r.sourceFile) evidence.push({ type: 'viewer', fileId: r.sourceFile });
  // The agent's reasons as a list in the product font: a document node is drawn as a quoted passage.
  if (reason.length) evidence.push({ type: 'brief', title: 'Why it was asked', sections: [{ title: 'Reasons', items: reason.map((text) => ({ text })) }] });
  return {
    question: r.question ?? r.title,
    evidence,
    // Who it is about is already in the page's description line; the decide pane is what each choice does.
    decide: r.options?.length ? [...shownChoices(r).map((o) => preview(o.label ?? o.name, o.consequence, o.fields)), ...cases] : [preview('If you approve', r.actionLabel ? `${r.actionLabel}. ${r.consequence ?? ''}`.trim() : r.consequence, r.actionFields)],
    details,
    // The server's consequence is a sentence of its own, often already ending in a full stop.
    consequence: named(r) ? '' : `Approve: ${(r.consequence ?? 'the step runs with the values shown').replace(/\.+$/, '')}. Reject: it does not run.`,
    legacy: false,
  };
}
