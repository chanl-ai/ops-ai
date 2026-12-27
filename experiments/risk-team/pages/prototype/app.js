// AI and project risk area of the Ops AI console: a clickable design concept. Screens render from the data below; each
// demo flow (window.demo.play(id)) drives a screen with a visible cursor so ../capture.mjs can record it. Data is invented.
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => [...r.querySelectorAll(s)];
const wait = (ms) => new Promise((r) => setTimeout(r, ms));

const P = {
  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',
  grid: '<rect x="3" y="3" width="7" height="7"/><rect x="14" y="3" width="7" height="7"/><rect x="3" y="14" width="7" height="7"/><rect x="14" y="14" width="7" height="7"/>',
  folder: '<path d="M3 7h6l2 2h10v10H3z"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  list: '<path d="M8 6h13M8 12h13M8 18h13M3 6h.01M3 12h.01M3 18h.01"/>',
  book: '<path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5z"/>',
  file: '<path d="M14 3H6v18h12V7z"/><path d="M14 3v4h4"/>',
  gauge: '<path d="M12 14l4-4"/><path d="M3.3 19a10 10 0 1 1 17.4 0"/>',
  bot: '<rect x="4" y="8" width="16" height="12" rx="2"/><path d="M12 4v4M9 14h.01M15 14h.01"/>',
  users: '<circle cx="9" cy="8" r="4"/><path d="M2 21a7 7 0 0 1 14 0M17 4a4 4 0 0 1 0 8M22 21a7 7 0 0 0-5-6.7"/>',
  gavel: '<path d="m14 13-7.5 7.5a2.1 2.1 0 0 1-3-3L11 10M16 16l6-6M8 8l6-6M9 7l8 8M21 11l-8-8"/>',
  layers: '<path d="m12 2 10 5-10 5L2 7z"/><path d="m2 17 10 5 10-5M2 12l10 5 10-5"/>',
  tag: '<path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L3 13V3h10l7.6 7.6a2 2 0 0 1 0 2.8z"/><circle cx="7.5" cy="7.5" r="1.5"/>',
  link: '<path d="M10 13a5 5 0 0 0 7.5.5l3-3a5 5 0 0 0-7-7l-1.7 1.7"/><path d="M14 11a5 5 0 0 0-7.5-.5l-3 3a5 5 0 0 0 7 7l1.7-1.7"/>',
  alert: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/>',
  refresh: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8M21 3v5h-5"/>',
  mail: '<rect x="3" y="5" width="18" height="14" rx="2"/><path d="m3 7 9 6 9-6"/>',
  sparkles: '<path d="M12 3l1.8 5.2L19 10l-5.2 1.8L12 17l-1.8-5.2L5 10l5.2-1.8zM19 17l.8 2.2L22 20l-2.2.8L19 23l-.8-2.2L16 20l2.2-.8z"/>',
  play: '<path d="m6 3 14 9-14 9z"/>',
  git: '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="12" r="3"/><path d="M6 9v6M9 6h3a6 6 0 0 1 6 6"/>',
  eye: '<path d="M2 12s4-7 10-7 10 7 10 7-4 7-10 7S2 12 2 12z"/><circle cx="12" cy="12" r="3"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
  bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9M10.3 21a1.9 1.9 0 0 0 3.4 0"/>',
  dice: '<rect x="3" y="3" width="18" height="18" rx="3"/><path d="M8 8h.01M16 16h.01M12 12h.01"/>',
};
const ic = (n, cls = '') => `<svg class="${cls}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${P[n]}</svg>`;
const badge = (k, t) => `<span class="badge ${k}">${t}</span>`;
const lvl = (l) => badge({ Critical: 'hi', High: 'hi', Medium: 'md', Low: 'lo' }[l] || 'grey', l);
Object.assign(P, {
  msg: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  flag: '<path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zM4 22v-7"/>',
  hub: '<circle cx="12" cy="12" r="3"/><path d="M12 2v4M12 18v4M2 12h4M18 12h4"/>',
  send: '<path d="m22 2-7 20-4-9-9-4z"/>',
  wand: '<path d="m15 4 5 5L9 20H4v-5z"/>',
});

// Scope: the switcher at the top picks All projects or one project; the sidebar and every scoped page follow it.
let SCOPE = 'helix';
const PROJ = 'Helix virtual assistant';
const NAVS = {
  all: ['All projects', [['portfolio', 'Projects', 'grid', 0, 2], ['register', 'Risk register', 'alert', 0, 2], ['review', 'Review queue', 'check', 7, 2], ['inventory', 'AI inventory', 'bot', 0, 3]]],
  helix: ['Helix', [['overview', 'Overview', 'gauge', 0, 1], ['register', 'Risks', 'alert', 0, 1], ['documents', 'Documents', 'list', 0, 1], ['workbench', 'Evidence', 'folder', 0, 1], ['chat', 'Ask the project', 'msg', 0, 1], ['team', 'Questions', 'users', 3, 1], ['releases', 'Releases', 'tag', 0, 2]]],
};
const STANDARDS = ['Standards', [['hub', 'Risk knowledge hub', 'hub', 0, 1], ['library', 'Answer library', 'book', 0, 2], ['policies', 'Policies and rule sets', 'gavel', 0, 3], ['templates', 'Assessment types', 'layers', 0, 3], ['evaluation', 'Evaluation', 'gauge', 0, 3]]];
const NAV_ALIAS = { scope: 'documents', draft: 'documents', export: 'documents', people: 'team', judge: 'register' };
const SCREEN_SCOPE = { portfolio: 'all', inventory: 'all', overview: 'helix', documents: 'helix', workbench: 'helix', chat: 'helix', team: 'helix', releases: 'helix', draft: 'helix', scope: 'helix', people: 'helix', judge: 'helix', export: 'helix' };
const ver = (v) => `<span class="ver v${v}">V${v}</span>`;

function shell(active, crumbs, body) {
  const on = NAV_ALIAS[active] || active;
  const nav = [NAVS[SCOPE], STANDARDS].map(([label, rows]) => `<div class="navlabel">${label}</div>` + rows.map(([id, t, i, n, v]) => `<div class="nav ${id === on ? 'on' : ''}" data-nav="${id}">${ic(i)}${t}${n ? `<span class="count">${n}</span>` : ''}${ver(v)}</div>`).join('')).join('');
  const scopeLbl = SCOPE === 'all' ? `${ic('grid')} All projects` : `${ic('folder')} ${PROJ}`;
  return `<div class="app"><aside class="side">
    <div class="ws"><div class="logo">${ic('shield')}</div><div><b>Harborline (demo)</b><span>Ops AI</span></div></div>
    <div class="area">${ic('shield')} Risk <span class="tag">New area</span></div>
    ${nav}
    <div class="verkey"><b>Release plan</b><span>${ver(1)} Helix pilot</span><span>${ver(2)} Every project</span><span>${ver(3)} Standards team</span></div>
    <div class="me"><div class="av">PS</div><div>Priya Sharma<span>Second line · risk</span></div></div>
  </aside><main class="main"><div class="top"><div class="scopewrap"><button class="scope" id="scope">${scopeLbl}<span class="chev">▾</span></button>${scopeMenu()}</div><div class="crumbs">${crumbs.slice(0, -1).join(' / ')}${crumbs.length > 1 ? ' / ' : ''}<b>${crumbs.at(-1)}</b></div><div class="grow"></div><span class="concept">DESIGN CONCEPT · ILLUSTRATIVE DATA</span><button class="btn ghost sm" id="vertoggle">Release plan</button><div class="search">Search or jump to…</div>${ic('bell')}</div>
  <div class="page">${body}</div></main></div><div id="cursor"><div class="ring"></div><svg viewBox="0 0 24 24"><path d="M4 2l16 9-7 2-3 7z" fill="#111" stroke="#fff" stroke-width="1.5" stroke-linejoin="round"/></svg></div>`;
}
const scopeMenu = () => `<div class="menu" id="scopemenu"><div class="input">Search projects…</div>
  <div class="mi ${SCOPE === 'all' ? 'on' : ''}" data-scope="all">${ic('grid')} All projects<span class="grow"></span><span class="tiny muted">64</span></div>
  <div class="tiny muted" style="padding:6px 8px 2px">Recent</div>
  ${[['helix', 'Helix virtual assistant', 'High'], ['', 'AML alert triage copilot', 'High'], ['', 'Card dispute summarizer', 'Medium'], ['', 'Mobile cheque deposit limit change', 'Medium']].map(([k, n, r]) => `<div class="mi ${k && SCOPE === k ? 'on' : ''}" data-scope="${k || 'helix'}">${ic('folder')} ${n}<span class="grow"></span>${lvl(r)}</div>`).join('')}</div>`;
const header = (icon, title, sub, acts = '') => `<div class="ph"><div class="ic">${ic(icon)}</div><div><h1>${title}</h1><p>${sub}</p></div><div class="acts">${acts}</div></div>`;
const btn = (t, i, k = '', id = '') => `<button class="btn ${k}" ${id ? `id="${id}"` : ''}>${i ? ic(i) : ''}${t}</button>`;
const st = (s) => ({ Cited: badge('lo', `<span class="dot"></span>Cited`), 'Needs confirming': badge('md', `<span class="dot"></span>Needs confirming`), Conflicting: badge('hi', `<span class="dot"></span>Conflicting`), Accepted: badge('solid', 'Accepted') }[s] || badge('grey', s));

const S = {};

// ── Risk ──────────────────────────────────────────────────────────────────────────────────────────────────────────
const PROJECTS = [
  ['Helix virtual assistant', 'Consumer digital', true, 'CRA, TPRA, PIA, MRA, AIA', '3 of 5 approved', 'In review', 'High'],
  ['Card dispute summarizer', 'Cards', true, 'CRA, PIA, MRA, AIA', '4 of 4 approved', 'Approved', 'Medium'],
  ['Online account opening redesign', 'Consumer digital', false, 'CRA, PIA', '2 of 2 approved', 'Approved', 'Low'],
  ['Mobile cheque deposit limit change', 'Payments', false, 'CRA', '0 of 1 approved', 'Evidence gaps', 'Medium'],
  ['AML alert triage copilot', 'Financial crimes', true, 'CRA, TPRA, PIA, MRA, AIA', '1 of 5 approved', 'Drafting', 'High'],
  ['Branch appointment scheduler', 'Retail banking', false, 'CRA, TPRA', '2 of 2 approved', '1 mitigation overdue', 'Low'],
  ['Commercial credit memo drafter', 'Commercial', true, 'CRA, MRA, AIA', '0 of 3 approved', 'Scoping', 'High'],
];
S.portfolio = () => shell('portfolio', ['Risk', 'Projects'], header('grid', 'Projects', 'Every project with a risk assessment. Projects that use AI get the model and AI assessments on top.', btn('Committee pack', 'download', 'outline') + btn('New project', 'plus')) + `
  <div class="kpis">
    <div class="card kpi"><div class="l">Projects in assessment</div><div class="v">64</div><div class="tiny muted">27 use AI</div></div>
    <div class="card kpi"><div class="l">Assessments in progress</div><div class="v">112</div><div class="tiny muted">38 in second-line review</div></div>
    <div class="card kpi"><div class="l">Median days to sign-off</div><div class="v">9</div><div class="tiny muted">31 last quarter</div></div>
    <div class="card kpi"><div class="l">Mitigations overdue</div><div class="v" style="color:var(--hi-fg)">5</div><div class="tiny muted">Across 3 projects</div></div>
  </div>
  <div class="row" style="align-items:flex-start;gap:14px">
  <div class="col grow">
  <div class="toolbar"><div class="input" style="min-width:190px">Search projects…</div><span class="facet" id="f-ai">${ic('plus')} Uses AI</span><span class="facet">${ic('plus')} Residual risk</span><span class="facet">${ic('plus')} Business line</span></div>
  <table class="t" id="ptable"><tr><th>Project</th><th>Assessments</th><th>Status</th><th>Residual</th></tr>
    ${PROJECTS.map(([n, b, ai, pack, a, s, r]) => `<tr data-ai="${ai}"><td><b style="font-weight:500">${n}</b> ${ai ? badge('info', 'AI') : ''}<span class="sub">${b} · ${pack}</span></td><td class="small">${a}</td><td>${/overdue|gaps/.test(s) ? badge('md', s) : s === 'Approved' ? badge('lo', s) : badge('grey', s)}</td><td>${lvl(r)}</td></tr>`).join('')}
  </table></div>
  <div class="card" style="width:236px;flex:none"><h3>Residual risk by project</h3>${heat()}<div class="tiny muted" style="margin-top:8px">Likelihood (rows) × impact (columns), after controls</div></div>
  </div>`);

function heat(on = -1) {
  const map = ['mhhxx', 'mmhhx', 'lmmhh', 'llmmh', 'lllmm'];
  const counts = { 3: 2, 7: 1, 8: 3, 11: 4, 12: 6, 13: 2, 16: 9, 17: 5, 18: 3, 21: 12, 22: 8, 23: 4 };
  let h = '';
  map.forEach((r, i) => { h += `<div class="hx">${5 - i}</div>`; [...r].forEach((c, j) => { const k = i * 5 + j; h += `<div class="c ${c} ${k === on ? 'on' : ''}">${counts[k] || ''}</div>`; }); });
  h += '<div></div>' + [1, 2, 3, 4, 5].map((n) => `<div class="hx">${n}</div>`).join('');
  return `<div class="heat">${h}</div>`;
}

S.inventory = () => shell('inventory', ['Risk', 'AI inventory'], header('bot', 'AI inventory', 'Agents, models and vendor AI features in use, with the data each can reach', btn('Export', 'download', 'outline')) + `
  <div class="tabs"><span class="on">All systems · 87</span><span>Our agents · 41</span><span>Models · 14</span><span id="t-vendor">Vendor AI · 32</span></div>
  <div id="vbanner"></div>
  <table class="t" id="itable"><tr><th>System</th><th>Kind</th><th>Owner</th><th>Data it can reach</th><th>Assessment</th><th>Tier</th></tr>
    ${[
      ['Helix virtual assistant', 'Agent on a vendor platform', 'Consumer digital', 'Customer profile, card status', badge('grey', 'In review'), 'Tier 1', 'agent'],
      ['Card dispute summarizer', 'Ops AI agent', 'Cards', 'Transactions, dispute notes', badge('lo', 'Approved'), 'Tier 2', 'agent'],
      ['GPT-4.1 via AI gateway', 'Model', 'AI platform', 'Prompts from 23 agents', badge('lo', 'Validated'), 'Tier 1', 'model'],
      ['Salesforce Service Cloud', 'Vendor AI', 'Contact centre', 'Cases, emails, chat transcripts', badge('lo', 'Approved'), 'Tier 2', 'vendor'],
      ['Microsoft 365 Copilot', 'Vendor AI', 'Technology', 'Mail, Teams, SharePoint', badge('lo', 'Approved'), 'Tier 2', 'vendor'],
      ['Zoom AI Companion', 'Vendor AI', 'Technology', 'Meeting audio and transcripts', badge('md', 'Due for review'), 'Tier 3', 'vendor'],
      ['AML alert triage copilot', 'Ops AI agent', 'Financial crimes', 'Alerts, KYC records', badge('grey', 'Drafting'), 'Tier 1', 'agent'],
    ].map(([n, k, o, d, a, t, kind]) => `<tr data-kind="${kind}"><td><b style="font-weight:500">${n}</b></td><td class="muted">${k}</td><td>${o}</td><td class="small">${d}</td><td>${a}</td><td>${t === 'Tier 1' ? badge('hi', t) : t === 'Tier 2' ? badge('md', t) : badge('grey', t)}</td></tr>`).join('')}
  </table>
  <div class="tiny muted">Agents come from Ops AI's agent registry. Vendor AI features come from the third-party inventory and vendor notices.</div>`);

// ── Standards ─────────────────────────────────────────────────────────────────────────────────────────────────────
S.hub = () => shell('hub', ['Standards', 'Risk knowledge hub'], header('hub', 'Risk knowledge hub', 'Ask about our policies, standards and the L2 risk taxonomy. Every answer cites the clause it came from.') + `
  <div class="row small muted" style="gap:6px">Searching ${badge('', 'Policies · 46')}${badge('', 'Standards · 112')}${badge('', 'L2 risk taxonomy 2026')}${badge('', 'Procedures · 380')}</div>
  <div class="card chat grow" id="hubchat" style="min-height:0;overflow:hidden;gap:12px"></div>
  <div class="row"><div class="input grow" id="hubq">Ask about a policy requirement…</div>${btn('Ask', 'send', '', 'b-ask')}</div>`);
const HUB_A = `<div class="msg bot appear" style="max-width:100%"><div class="col small" style="gap:6px">
  <div>Five requirements apply to a new third-party arrangement such as Helix:</div>
  <div>• The risk owner completes a Third Party Risk Assessment before the contract is signed and again on any material change <b class="cit">[1]</b></div>
  <div>• Inherent risk is rated Very High, High, Medium or Low using the TPRA method, and critical third parties are reassessed every year <b class="cit">[1]</b> <b class="cit">[2]</b></div>
  <div>• The owner checks the vendor's controls, its subcontractors and the fourth parties it relies on, including model providers <b class="cit">[2]</b></div>
  <div>• A difference between the owner's view and the TPRM rating goes to the Third Party Oversight Committee <b class="cit">[1]</b></div>
  <div>• Reputational risk from the arrangement is reported to the segment's Reputational Risk Committee <b class="cit">[3]</b></div></div>
  <div class="col" style="gap:6px;margin-top:10px">
  ${[['1', 'Third Party Risk Management Policy 2026', 'Board policy › 3.1 Third Party Risk Management Program · p. 2'], ['2', 'Third Party Risk Management Framework 2026', '3.4.2 Third party risk identification and assessment · p. 14'], ['3', 'Reputational Risk Standard v4', '5.3 Escalation · p. 9']].map(([n, t, w]) => `<div class="cite" style="background:#fff">${badge('grey', n)}<div class="grow"><b style="font-weight:500">${t}</b> ${badge('lo', 'Authoritative')}<div class="tiny muted">${w}</div></div></div>`).join('')}</div></div>`;

S.policies = () => shell('policies', ['Standards', 'Policies and rule sets'], header('gavel', 'Policies and rule sets', 'Our written policies and the external rules each assessment is checked against', btn('Add rule set', 'plus', 'outline') + btn('Upload policy', 'plus')) + `
  <div class="row" style="align-items:flex-start;gap:14px">
  <div class="col" style="width:380px;flex:none">
    <table class="t"><tr><th>Policy</th><th>Version</th><th>Status</th></tr>
      <tr><td>Model Risk Management</td><td>v4</td><td>${badge('lo', 'Approved')}</td></tr>
      <tr id="pol-tprm"><td>Third Party Risk Management</td><td>2026 ${badge('info', 'Changed')}</td><td>${badge('lo', 'Approved')}</td></tr>
      <tr><td>Privacy</td><td>v7</td><td>${badge('lo', 'Approved')}</td></tr>
      <tr><td>GenAI Acceptable Use</td><td>v0.3</td><td>${badge('md', 'Owner drafting')}</td></tr>
      <tr><td>Records Retention</td><td>v5</td><td>${badge('lo', 'Approved')}</td></tr>
    </table>
    <div class="card"><h3>Rule sets in use</h3><div class="row wrap" style="gap:6px">${['L2 risk taxonomy 2026', 'SR 26-2', 'OSFI E-23', 'Interagency third-party guidance', 'NIST AI RMF', 'ISO/IEC 42001', 'EU AI Act'].map((r) => badge('', r)).join('')}</div></div>
  </div>
  <div class="col grow" id="poldetail"><div class="card muted small" style="padding:40px;text-align:center">Select a policy to see its clauses and the rubric lines they feed.</div></div>
  </div>`);
const policyDetail = () => `<div class="card appear"><div class="row"><h3 style="margin:0">Third Party Risk Management Policy · §3.1 Reassessment</h3><div class="grow"></div>${badge('info', '2025 → 2026')}</div>
  <p class="small diff" style="margin:10px 0 0">Critical and high-risk third parties are reassessed <ins>annually, and whenever the third party changes a model provider or subcontractor that processes our data</ins><del> every two years</del>.</p></div>
  <div class="card appear"><h3>Feeds these rubric lines</h3>
    <div class="col small" style="gap:6px"><div class="row">${ic('link', 'muted')} TPRA Q3.2 · Fourth-party dependencies <span class="grow"></span>${badge('grey', 'Rubric v3')}</div><div class="row">${ic('link', 'muted')} CRA C23 · Third party risk <span class="grow"></span>${badge('grey', 'Rubric v2')}</div><div class="row">${ic('link', 'muted')} MRA Q6.1 · Vendor model changes <span class="grow"></span>${badge('grey', 'Rubric v1')}</div></div></div>
  <div id="impact"></div>`;
const impact = () => `<div class="banner appear">${ic('alert')}<div class="grow"><b>3 rubric lines and 14 open assessment rows in 4 projects</b> were written against the 2025 text. Helix is one of them. Their owners have been asked to review.</div>${btn('See affected rows', '', 'outline sm')}</div>`;

S.templates = () => shell('templates', ['Standards', 'Assessment types', 'Control risk assessment'], header('layers', 'Control risk assessment (CRA)', 'Assessment type · Owned by Operational Risk · Draft v2', btn('Preview', 'eye', 'outline') + btn('Send for approval', '', '', 'b-approve')) + `
  <div class="card row" id="learn"><div class="grow"><b style="font-weight:600">Draft this type from our past assessments</b><div class="small muted">14 completed CRAs selected from 2024–2026 · 3 held out for evaluation and never used here</div></div>${btn('Draft from past assessments', 'sparkles', '', 'b-learn')}</div>
  <div class="tabs" id="ttabs"><span class="on">Questions · 38</span><span>Scales</span><span>Score bands</span><span>Register columns</span><span>Provenance</span></div>
  <div id="tbody"></div>`);
const T = {
  scales: () => `<div class="row appear" style="gap:14px;align-items:flex-start">${['Likelihood', 'Impact'].map((d, x) => `<div class="card grow"><div class="row"><h3 style="margin:0">${d}</h3><div class="grow"></div>${badge('info', 'Learned from 14 CRAs')}</div><table class="t" style="margin-top:10px"><tr><th style="width:50px">Level</th><th>Our label</th><th>Seen in</th></tr>${(x ? ['Negligible', 'Minor', 'Moderate', 'Major', 'Severe'] : ['Rare', 'Unlikely', 'Possible', 'Likely', 'Almost certain']).map((l, i) => `<tr><td>${i + 1}</td><td>${l}</td><td class="muted small">${[14, 14, 13, 14, 12][i]} of 14</td></tr>`).join('')}</table></div>`).join('')}</div>`,
  bands: () => `<div class="row appear" style="gap:14px;align-items:flex-start"><div class="card grow"><h3>Score bands</h3><table class="t"><tr><th>Score (L × I)</th><th>Band</th><th>Action</th></tr><tr><td>1–4</td><td>${lvl('Low')}</td><td class="small">Accept, review yearly</td></tr><tr><td>5–9</td><td>${lvl('Medium')}</td><td class="small">Mitigation plan with owner</td></tr><tr><td>10–16</td><td>${lvl('High')}</td><td class="small">Second-line opinion required</td></tr><tr><td>20–25</td><td>${badge('hi', 'Critical')}</td><td class="small">Committee approval required</td></tr></table></div><div class="card" style="width:236px">${heat()}</div></div>`,
  columns: () => `<div class="card appear"><h3>Register columns</h3><table class="t"><tr><th>Column</th><th>Type</th><th>Source</th></tr>${[['L2 risk', 'Taxonomy item', 'L2 risk taxonomy 2026'], ['Risk statement', 'Risk of… due to… resulting in…', 'Agent draft, edited by owner'], ['Evidence', 'Citations', 'Project sources'], ['Inherent risk', 'L × I', 'Calculated'], ['Controls and mitigations', 'Links', 'Control library'], ['Residual risk', 'Band', 'Calculated after mitigation tests'], ['Owner', 'Person', 'Project team'], ['Status', 'Cited · Needs confirming · Conflicting · Accepted', 'Workflow']].map((r) => `<tr><td>${r[0]}</td><td class="muted">${r[1]}</td><td class="small">${r[2]}</td></tr>`).join('')}</table></div>`,
  policy: () => `<div class="banner appear">${ic('alert')}<div class="grow"><b>Scoring changed.</b> The Medium band now starts at 5. Update Operational Risk Standard §7.1 so the written standard matches?</div>${btn('Draft the standard change', '', 'outline sm')}</div>` + T.bands(),
};

S.library = () => shell('library', ['Standards', 'Answer library'], header('book', 'Answer library', 'Risk statements and controls approved in past assessments, tagged so the next project starts from them') + `
  <div class="toolbar"><div class="input" id="libq" style="min-width:340px"><span class="caret"></span></div><span class="facet">${ic('plus')} L2 risk <b id="fbl"></b></span><span class="facet">${ic('plus')} Business line</span><span class="facet">${ic('plus')} Vendor</span></div>
  <div class="row" style="align-items:flex-start;gap:14px">
  <div class="col grow" id="libres">${libCards(false)}</div>
  <div class="col" style="width:300px;flex:none">
    <div class="card"><h3>Inherited controls</h3><div class="small">From <b>Sierra platform TPRA</b>, approved Aug 2026</div><div class="meter" style="margin:10px 0 6px"><i style="width:30%"></i></div><div class="small">12 of 40 controls inherited</div><div class="tiny muted" style="margin-top:6px">SOC 2 report, data residency, access logging, incident notice…</div></div>
    <div class="card"><h3>Similar projects</h3><div class="col small" style="gap:6px"><div class="row">Card dispute summarizer<span class="grow"></span>${lvl('Medium')}</div><div class="row">Wealth meeting notes<span class="grow"></span>${lvl('Medium')}</div></div></div>
  </div></div>`);
const ANSWERS = [
  ['Third party · Service disruption', 'Risk of customers being unable to finish a request due to an outage at the vendor platform, resulting in failed self-service and higher call volumes. Control: automatic handoff to Customer Service with context, tested quarterly.', ['Third party', 'Consumer digital', 'Vendor platform'], 'Approved in 3 assessments · last used Oct 2026'],
  ['Third party · Concentration', 'Risk of amplified exposure due to reliance on one vendor for several customer channels, resulting in a wider outage. Control: exit plan and a second channel for every intent.', ['Third party', 'Cards', 'Vendor platform'], 'Approved in 2 assessments · last used Sep 2026'],
  ['Third party · Model change', 'Risk of degraded answers due to the vendor changing its model provider, resulting in incorrect guidance. Control: vendor notice clause and our re-test before release.', ['Third party', 'Wealth', 'Model provider'], 'Approved in 1 assessment · last used Jul 2026'],
];
const libCards = (on) => ANSWERS.map(([q, a, tags, meta], i) => `<div class="card ${on ? 'appear' : ''}" style="${i === 0 && on ? 'border:2px solid var(--primary);background:var(--accent)' : ''}${on ? `;animation-delay:${i * 150}ms` : ''}"><div class="row"><b style="font-weight:600;font-size:14px">${q}</b><div class="grow"></div>${i === 0 ? badge('solid', 'Best match') : ''}</div><p class="small" style="margin:6px 0">${a}</p><div class="row wrap" style="gap:6px">${tags.map((t) => badge('grey', t)).join('')}<span class="grow"></span><span class="tiny muted">${meta}</span></div>${i === 0 && on ? `<div class="row" style="margin-top:10px">${btn('Use in Helix CRA C23', '', 'sm', 'b-use')}${btn('Adapt', '', 'outline sm')}</div>` : ''}</div>`).join('');

S.evaluation = () => shell('evaluation', ['Standards', 'Evaluation'], header('gauge', 'Evaluation', 'Drafts and ratings checked against held-out past assessments after every model or prompt change', btn('Run evaluation', 'play', '', 'b-run')) + `
  <div class="banner" style="border-color:#b9d3f0;background:#eef5fd">${ic('shield')}<div class="grow"><b>Model inventory: AIR-0217 · Tier 2.</b> Independent validation by Model Risk Management: in progress, due 30 Jan. No output is used in a decision until it passes.</div></div>
  <div class="row small muted"><span>Golden set: 40 past assessments, held out from templates and the answer library · ratings agreed by two reviewers</span><div class="grow"></div><span id="runlbl">Last run: prompt v12 · 28 Nov</span></div>
  <div class="kpis" id="evk">${evKpis(false)}</div>
  <div class="card"><h3>Rating agreement by assessment type (95% interval)</h3><div class="col small" id="bytype" style="gap:8px">${[['CRA', 84, 16], ['TPRA', 81, 14], ['PIA', 79, 12], ['MRA', 71, 8]].map(([t, v, n]) => `<div class="row"><span style="width:50px">${t}</span><div class="meter grow"><i style="width:${v}%"></i></div><span style="width:120px;text-align:right">${v}% <span class="muted">± ${Math.round(100 / Math.sqrt(n * 3))}</span></span><span class="tiny muted" style="width:60px">n = ${n}</span></div>`).join('')}</div></div>`);
function evKpis(next) {
  const k = next ? [['Material errors per assessment', '0.4', 'Target ≤ 0.5', 'lo', 'Pass'], ['Citations that support the claim', '97%', 'Target 95%', 'lo', 'Pass'], ['Rating agreement with reviewers', '81%', 'Target 80%', 'lo', 'Pass'], ['Unsupported claims caught', '93%', 'Target 90%', 'lo', 'Pass']] : [['Material errors per assessment', '0.6', 'Target ≤ 0.5', 'hi', 'Below'], ['Citations that support the claim', '96%', 'Target 95%', 'lo', 'Pass'], ['Rating agreement with reviewers', '78%', 'Target 80%', 'hi', 'Below'], ['Unsupported claims caught', '91%', 'Target 90%', 'lo', 'Pass']];
  return k.map(([l, v, t, b, s]) => `<div class="card kpi ${next ? 'appear' : ''}"><div class="l">${l}</div><div class="v">${v}</div><div class="row tiny muted">${t}<span class="grow"></span>${badge(b, s)}</div></div>`).join('');
}

// ── Helix project ─────────────────────────────────────────────────────────────────────────────────────────────────
const TAB_NAV = { Evidence: 'workbench', Chat: 'chat', Scope: 'documents', People: 'team', Assessments: 'documents', Releases: 'releases', Overview: 'overview', Documents: 'documents', Team: 'team', Risks: 'register' };
const projShell = (tab, body, acts = '', active) => shell(TAB_NAV[tab] || active || 'documents', [PROJ, tab], header('folder', `${PROJ} ${badge('info', 'AI')}`, 'Consumer digital · Owner: Dana Whitfield · Release v2.0 in review', acts) + body);

const facetRow = (label, items, id) => `<div class="row small" style="gap:6px"><span class="muted" style="width:56px">${label}</span>${items.map((t, i) => `<span class="chip ${i === 0 ? 'on' : ''}" data-f="${id}-${i}">${t}</span>`).join('')}</div>`;
const DOCS = [
  ['USDVDOR-435 · Escalate requests that cannot be resolved digitally', 'Jira', 'Business requirements', 'Completed', 12],
  ['Helix architecture design v3', 'Confluence', 'Architecture design', 'Completed', 48],
  ['Sierra statement of work, Oct 2025', 'Uploaded', 'Third party', 'Completed', 61],
  ['Helix model monitoring plan (MDR)', 'Confluence', 'Model documentation', 'Completed', 34],
  ['Privacy data flow – card decline intent', 'Confluence', 'Privacy data', 'Guidance', 9],
  ['Security assessment – vendor API', 'Uploaded', 'Security', 'Blank', 0],
  ['helix-orchestrator · retention config and SAST scan', 'GitHub', 'Security', 'Completed', 22],
  ['Helix business impact analysis 2026', 'SharePoint', 'Requirements', 'Completed', 17],
];
S.workbench = () => projShell('Evidence', `
  <div class="row" style="align-items:flex-start;gap:14px;flex:1;min-height:0">
  <div class="col grow">
    <div class="card col" style="gap:8px" id="facets">
      <div class="row small"><b style="font-weight:600">877 of 1,047 documents indexed as evidence</b><span class="grow"></span><span id="addsrc">${btn('Connect source', 'plus', 'outline sm', 'b-connect')}</span></div>
      ${facetRow('Source', ['All', 'Jira · 612', 'Confluence · 241', 'GitHub · 96', 'SharePoint · 74', 'Uploaded · 24'], 'src')}
      ${facetRow('Family', ['All', 'Architecture', 'Requirements', 'Third party', 'Model', 'Privacy', 'Security'], 'fam')}
      ${facetRow('Kind', ['All', 'Completed', 'Guidance', 'Blank'], 'kind')}
    </div>
    <table class="t" id="docs"><tr><th>Document</th><th>Source</th><th>Family</th><th>Kind</th><th>Passages</th></tr>
      ${DOCS.map(([n, s, f, k, p]) => `<tr data-fam="${f}"><td class="small">${n}</td><td class="muted small">${s}</td><td>${badge('', f)}</td><td>${k === 'Blank' ? badge('md', k) : k === 'Guidance' ? badge('grey', k) : badge('lo', k)}</td><td class="small">${p}</td></tr>`).join('')}
    </table>
  </div>
  <div class="col" style="width:300px;flex:none">
    <div class="card"><h3>Evidence coverage</h3><div class="col small" id="cov">${[['CRA', 71], ['TPRA', 64], ['PIA', 48], ['TRA', 58], ['MRA', 39], ['AIA', 55]].map(([n, v]) => `<div><div class="row"><span>${n}</span><span class="grow"></span><span class="muted" data-v>${v}%</span></div><div class="meter ${v < 50 ? 'warn' : ''}"><i style="width:${v}%"></i></div></div>`).join('')}</div></div>
    <div class="card"><h3>Missing evidence</h3><div class="col small" style="gap:6px"><div>Completed security assessment for the vendor API</div><div>Sierra's fourth-party model provider list</div><div class="tiny muted">Each gap becomes a question for an owner</div></div></div>
  </div></div>`);

S.chat = () => projShell('Chat', `
  <div class="row small muted" style="gap:8px">${ic('shield')} Answers come only from this project's 877 indexed documents, with citations. Nothing is written back to the assessment.</div>
  <div class="card chat grow" id="pchat" style="min-height:0;overflow:hidden;gap:12px"></div>
  <div class="row"><div class="input grow" id="pq">Ask about this project…</div>${btn('Ask', 'send', '', 'b-pask')}</div>`, '', 'chat');
const CHAT_A1 = `<div class="msg bot appear" style="max-width:100%"><div class="small">When Helix cannot resolve a request digitally, it hands the customer to the right Customer Service queue, says why help is needed and passes the conversation so the customer does not repeat details <b class="cit">[1]</b>. If a back-end system is unavailable it says so and offers Customer Service instead of guessing <b class="cit">[3]</b>. Card declines go to the card servicing queue with the decline reason <b class="cit">[2]</b>. <b>No conflicting evidence found.</b></div>
  <div class="col" style="gap:6px;margin-top:10px">${[['1', 'USDVDOR-435 · Story 26 · Escalate requests that cannot be resolved digitally', 'Jira'], ['2', 'Debit card decline · intent prioritisation and delivery readiness', 'Confluence'], ['3', 'USDVDOR-436 · Story 28 · Handle system or integration failures', 'Jira']].map(([n, t, s]) => `<div class="cite" style="background:#fff">${badge('grey', n)}<div class="grow"><b style="font-weight:500">${t}</b><div class="tiny muted">${s}</div></div></div>`).join('')}</div></div>`;
const CHAT_A2 = `<div class="msg bot appear" style="max-width:100%"><div class="small"><b>Nothing in this project answers that.</b> The Sierra statement of work covers uptime and incident notice but not how long prompts and transcripts are kept. I have not guessed.</div><div class="row" style="margin-top:8px">${btn('Ask Kofi Mensah, vendor manager', 'mail', 'outline sm')}</div></div>`;

S.scope = () => projShell('Scope', `
  <div class="row" style="align-items:flex-start;gap:14px">
  <div class="col grow">
    <div class="card"><h3>Intake · answered once, reused by every assessment</h3>
    <div class="col" style="gap:8px" id="intake">${[
      ['Does the change affect a customer process or control?', 'q1'], ['Does it rely on a third party or its subcontractors?', 'q2'], ['Does it process customer personal information?', 'q3'], ['Does it use AI or a model to answer, decide or recommend?', 'q4'], ['Is any output sent to customers without a person checking it?', 'q5'],
    ].map(([q, id]) => `<div class="row" style="border:1px solid var(--border);border-radius:8px;padding:8px 12px"><span class="grow small">${q}</span><span class="toggle" id="${id}"><span>Yes</span><span>No</span></span></div>`).join('')}</div></div>
    <div class="tiny muted">Trigger rules are owned by the second line · Rule set v5 · approved 12 Oct</div>
  </div>
  <div class="card" style="width:330px;flex:none"><h3>Assessments required</h3><div class="col small" id="pack" style="gap:6px"><div class="muted">Answer the intake to see the pack.</div></div></div>
  </div>`, btn('Start drafting', 'sparkles', '', 'b-draft'));
const PACK = { q1: [['CRA', 'Control risk', 'Every project']], q2: [['TPRA', 'Third party risk', 'Every project']], q3: [['PIA', 'Privacy impact', 'Every project']], q4: [['MRA', 'Model risk (SR 26-2, E-23)', 'AI'], ['AIA', 'AI impact', 'AI']], q5: [['AIA+', 'Customer-facing AI controls', 'AI']] };

S.people = () => projShell('People', `
  <div class="row" style="align-items:flex-start;gap:14px">
  <div class="col grow">
    <table class="t"><tr><th>Person</th><th>Role</th><th>Open questions</th></tr>
      <tr><td>Dana Whitfield</td><td class="muted">Product owner · attests to facts</td><td>${badge('lo', 'None')}</td></tr>
      <tr><td>Ana Ruiz</td><td class="muted">Solution architect</td><td id="ana-q">${badge('md', '1 question')}</td></tr>
      <tr><td>Kofi Mensah</td><td class="muted">Vendor manager · Sierra</td><td id="kofi-q">${badge('md', '1 question')}</td></tr>
      <tr><td>Priya Sharma</td><td class="muted">Second line · risk</td><td>${badge('grey', 'Reviewer')}</td></tr>
    </table>
    <div class="card"><h3>Evidence gaps found by the agent</h3><div class="col small" style="gap:8px">
      <div class="row" id="gap1"><span class="grow">CRA C23 · The architecture design says no third party is involved; the SOW names Sierra. Which is current?</span>${btn('Ask an owner', '', 'outline sm', 'b-ask')}</div>
      <div class="row"><span class="grow">TPRA Q3.2 · Which model providers does Sierra use for Helix?</span>${badge('md', 'Asked Kofi · due Thu')}</div>
      <div class="row"><span class="grow">PIA Q4.2 · How long are chat transcripts kept by the vendor?</span>${btn('Ask an owner', '', 'outline sm')}</div>
    </div></div>
  </div>
  <div class="col" style="width:340px;flex:none" id="qpanel"></div>
  </div>`);

// CRA drafting: question list, draft, evidence.
const CRA_Q = [
  ['C17', 'Sanctions risk', 'Cited'], ['C18', 'Bribery and corruption', 'Needs confirming'], ['C20', 'Process and execution', 'Needs confirming'], ['C21', 'People risk', 'Cited'], ['C22', 'External event', 'Needs confirming'], ['C23', 'Third party risk', 'Conflicting'], ['C24', 'External fraud', 'Cited'],
];
const RISKS = [
  ['Underperformance', 'Risk of degraded service outcomes', 'due to underperformance by Sierra or its model providers', 'resulting in customer interactions that need fallback handling', [1, 3]],
  ['Concentration', 'Risk of amplified exposure', 'due to reliance on a single vendor to run Helix across channels', 'resulting in a wider outage if the vendor fails', [1]],
  ['Service disruption', 'Risk of customers being unable to finish a request', 'due to an outage at Sierra or a model provider', 'resulting in failed self-service and higher call volumes', [2, 3]],
  ['Data handling', 'Risk of customer information being kept longer than allowed', 'due to vendor retention terms that are not stated in the SOW', 'resulting in a breach of our records schedule', []],
];
S.draft = () => projShell('Assessments', `
  <div class="row"><div class="tabs"><span class="on">CRA · 38</span><span>TPRA · 31</span><span>PIA · 18</span><span>MRA · 26</span><span>AIA · 14</span></div><div class="grow"></div><span class="tabs" id="qtabs"><span class="on">To review · 24</span><span>Gaps · 6</span><span>Accepted · 8</span></span></div>
  <div class="row" style="align-items:stretch;gap:12px;flex:1;min-height:0">
    <div class="card col" style="width:230px;flex:none;padding:8px;gap:2px;overflow:hidden" id="qlist">${CRA_Q.map(([id, t, s]) => `<div class="qi ${id === 'C23' ? '' : ''}" data-q="${id}"><div class="tiny muted">${id}</div><div class="small" style="font-weight:500">${t}</div><div style="margin-top:4px">${st(s)}</div></div>`).join('')}</div>
    <div class="card col grow" style="min-width:0;overflow:hidden" id="draftpane"><div class="muted small" style="margin:auto">Select a question to see its draft.</div></div>
    <div class="card col" style="width:270px;flex:none;overflow:hidden;gap:8px" id="evpane"><h3 style="margin:0">Evidence</h3><div class="muted small">Sources appear with the draft.</div></div>
  </div>`, '', 'draft');
const draftBody = (flagged, accepted) => `<div class="row"><div><div class="tiny muted">CRA C23 · Operational risk › Third party</div><b style="font-size:15px">Describe the inherent third party risks, their cause and impact</b></div><div class="grow"></div>${accepted ? st('Accepted') : st('Conflicting')}</div>
  ${flagged ? `<div class="banner appear" style="padding:8px 12px;border-color:#f2b8b8;background:#fff3f3">${ic('flag')}<div class="grow small"><b>Conflict:</b> the architecture design says no third party is involved, while the Sierra SOW and the MDR monitoring plan name Sierra as the provider. The draft follows the SOW. Owner asked to confirm.</div></div>` : ''}
  <div class="col small" style="gap:8px">${RISKS.map(([k, a, b, c, cites], i) => `<div class="risk ${!cites.length && flagged ? 'unsup' : ''}"><div class="row"><b style="font-weight:600">${i + 1}. ${k}</b><span class="grow"></span>${cites.length ? cites.map((n) => badge('grey', n)).join(' ') : flagged ? badge('hi', `${ic('flag')} No supporting evidence`) : ''}</div><div><span class="rk">${a}</span> <span class="rk">${b}</span>, <span class="rk">${c}</span>.</div></div>`).join('')}</div>
  <div class="row" style="margin-top:auto">${btn('Accept', '', 'sm', 'b-accept')}${btn('Rewrite', 'wand', 'outline sm')}${btn('Regenerate', 'refresh', 'outline sm')}<div class="grow"></div><span class="tiny muted">Drafted by the evidence agent · prompt v12</span></div>`;
const evBody = () => `<h3 style="margin:0">Evidence</h3>
  ${[['1', 'Sierra statement of work, Oct 2025', '§4 Services: “Sierra provides and operates the conversational platform, including third-party model providers.”'], ['2', 'USDVDOR-436 · Story 28', '“If a vendor or integration fails, Helix tells the customer and offers Customer Service.”'], ['3', 'Helix model monitoring plan', '§2 “Vendor model updates are monitored monthly.”']].map(([n, t, q]) => `<div class="cite appear">${badge('grey', n)}<div><b style="font-weight:500" class="small">${t}</b><div class="quote" style="margin-top:4px">${q}</div></div></div>`).join('')}
  <div class="tiny muted" style="margin-top:4px;font-weight:600">READ AGAINST</div>
  <div class="col tiny" style="gap:4px"><div>L2 risk taxonomy 2026 · Third party · p. 1</div><div>TPRM Framework 2026 · 3.4.2</div></div>`;

S.judge = () => projShell('Assessments', `
  <div class="row" style="align-items:flex-start;gap:14px;flex:1;min-height:0">
  <div class="card col grow" style="gap:10px"><div class="tiny muted">CRA C23 · Risk 3 · Service disruption</div>
    <div class="small"><span class="rk">Risk of customers being unable to finish a request</span> <span class="rk">due to an outage at Sierra or a model provider</span>, <span class="rk">resulting in failed self-service and higher call volumes</span>.</div>
    <div class="small"><b style="font-weight:600">Our rubric · operational impact · v2</b></div>
    <div class="rubric small" id="rub"><div>Minor · under 1 hour, no customer harm</div><div>Moderate · hours, workaround available</div><div data-k="major"><b>Major · a day or more, customers cannot self-serve</b></div><div>Severe · regulatory breach or lasting harm</div></div>
    <div id="calc"></div>
  </div>
  <div class="card col" style="width:400px;flex:none;gap:10px"><h3 style="margin:0">Mitigation tests</h3><div class="tiny muted">Each control's expected objective, checked against the project's evidence</div><div class="col small" id="mt" style="gap:8px"></div></div>
  </div>`);
const MT = [
  ['Automatic handoff to Customer Service', 'Customer reaches an agent with context in under 2 minutes', 'Story 26 acceptance tests · passed 12 Nov', 'Met'],
  ['Vendor incident notice in the SOW', 'Sierra notifies us within 1 hour', 'SOW §9.2 · 1 hour notice', 'Met'],
  ['Outage drill with Sierra', 'Failover exercised twice a year', 'No evidence found', 'Not evidenced'],
];

const QUEUE = [
  ['Helix · CRA C23', 'Third party risk', 'High', 'Conflicting', ''],
  ['Helix · TPRA Q3.2', 'Fourth-party model providers', 'High', 'Needs confirming', ''],
  ['Helix · MRA Q2.2', 'Model change control', 'High', 'Cited', ''],
  ['Helix · CRA C17', 'Sanctions risk', 'Low', 'Cited', 'spot'],
  ['Helix · PIA Q4.2', 'Vendor transcript retention', 'Medium', 'Needs confirming', ''],
  ['AML copilot · CRA C20', 'Process and execution', 'Medium', 'Cited', ''],
  ['Card disputes · AIA Q1.3', 'Customer outcome testing', 'Medium', 'Cited', ''],
];
S.review = () => shell('review', ['Risk', 'Review queue'], header('check', 'Review queue', 'Every row is reviewed. The order puts the highest inherent risk and the weakest evidence first.', btn('Order: risk, then evidence', '', 'outline')) + `
  <div class="row"><div class="tabs"><span class="on">All projects · 92</span><span>Helix · 38</span><span>AML copilot · 54</span></div><div class="grow"></div><div style="width:200px"><div class="row tiny muted"><span>Reviewed</span><span class="grow"></span><span id="done">14 of 38</span></div><div class="meter"><i id="donebar" style="width:37%"></i></div></div></div>
  <table class="t" id="queue"><tr><th>Row</th><th>Inherent risk</th><th>Evidence</th><th>Note</th><th style="width:210px"></th></tr>
    ${QUEUE.map(([q, t, r, e, n], i) => `<tr data-i="${i}"><td><b style="font-weight:500">${q}</b><span class="sub">${t}</span></td><td>${lvl(r)}</td><td>${st(e)}</td><td>${n === 'spot' ? badge('info', `${ic('dice')} Random check`) : ''}</td><td class="acts"></td></tr>`).join('')}
  </table>
  <div class="row small muted">${ic('dice')} 1 in 10 low-risk rows is moved up at random, so well-cited drafts are still checked first-hand.<div class="grow"></div>Sign-off: Operational Risk → second line → approval authority</div>
  <div class="toast" id="toast"></div>`);

S.releases = () => projShell('Releases', `
  <div class="row" style="align-items:flex-start;gap:14px">
  <div class="card" style="width:340px;flex:none"><h3>Release history</h3><div class="timeline">
    <div class="tl"><div class="grow"><b style="font-weight:500">v1.0 · Day 1 launch</b><div class="tiny muted">Approved 4 Sep · 5 assessments</div></div>${badge('lo', 'Approved')}</div>
    <div class="tl"><div class="grow"><b style="font-weight:500">v1.1 · New intents</b><div class="tiny muted">Approved 9 Oct · 2 rows re-reviewed</div></div>${badge('lo', 'Approved')}</div>
    <div class="tl" id="v2"><div class="grow"><b style="font-weight:500">v2.0 · Model provider and data change</b><div class="tiny muted">Opened 20 Nov</div></div>${badge('grey', 'In review')}</div>
  </div></div>
  <div class="col grow" id="reldetail"><div class="card muted small" style="padding:40px;text-align:center">Select a release to compare it with the last approved one.</div></div>
  </div>`);
const relDetail = () => `<div class="card appear"><h3>What changed since v1.1</h3><div class="col small" style="gap:6px">
  <div class="row">${ic('bot', 'muted')} Sierra moved Helix to a new model provider <span class="grow"></span><span class="tiny muted">Vendor notice 14 Nov</span></div>
  <div class="row">${ic('file', 'muted')} New data: card transaction history in answers <span class="grow"></span><span class="tiny muted">USDVDOR-512</span></div></div></div>
  <div class="card appear" id="reopen"><h3>Rows that depend on those changes</h3><table class="t"><tr><th>Row</th><th>Depends on</th><th></th></tr>
  ${[['MRA Q2.1 Model provenance', 'Model'], ['MRA Q4.1 Bias testing', 'Model, data'], ['TPRA Q3.2 Fourth-party providers', 'Model'], ['PIA Q2.4 Data sources', 'Data'], ['CRA C23 Third party risk', 'Model']].map(([r, d]) => `<tr><td>${r}</td><td class="muted">${d}</td><td class="rs">${badge('md', 'Reopen')}</td></tr>`).join('')}
  </table><div class="row small" style="margin-top:10px"><span class="muted grow">96 rows carry forward. Reviewer confirms the list; full reassessment due Sep 2027.</span>${btn('Confirm reopen list', '', 'sm', 'b-confirm')}</div></div>`;

S.export = () => projShell('Assessments', `
  <div class="row" style="align-items:flex-start;gap:14px">
  <div class="doc" style="width:400px;flex:none">
    <div class="band"></div><b>Control Risk Assessment</b><span class="tiny muted">Helix virtual assistant · release v2.0 · our committee template</span>
    <div class="line"></div><div class="line"></div><div class="line" style="width:70%"></div><div class="line"></div><div class="line" style="width:85%"></div><div class="line"></div><div class="line" style="width:60%"></div>
    <b class="small" style="margin-top:6px">Sign-off</b><div class="tiny">Attested: Dana Whitfield, product owner · 18 Nov<br>Second-line opinion: Priya Sharma · 21 Nov<br>Approved: Operational Risk Committee · 26 Nov</div>
    <span class="tiny muted">Appendix A · 64 citations · Appendix B · audit trail</span>
  </div>
  <div class="card grow"><h3>Audit trail · CRA C23</h3><div class="col small" style="gap:8px">
    ${[['Drafted by the evidence agent', 'Model pinned · prompt v12 · 12 Nov 09:14'], ['Conflict flagged: architecture design vs SOW', 'Asked Ana Ruiz · 12 Nov 09:15'], ['Owner confirmed Sierra is the provider', 'Ana Ruiz · 13 Nov 10:20'], ['Statements attested by Dana Whitfield', 'Product owner · 18 Nov 16:02'], ['Opinion recorded by Priya Sharma', 'Residual Medium; outage drill added as a mitigation · 21 Nov'], ['Approved by Operational Risk Committee', 'Minute 2026-11-26/4']].map(([a, b]) => `<div class="row" style="align-items:flex-start">${ic('check', 'muted')}<div><b style="font-weight:500">${a}</b><div class="tiny muted">${b}</div></div></div>`).join('')}
    <div class="tiny muted">Records kept 7 years under Records Retention v5.</div></div></div>
  </div>
  <div class="scrim" id="exdlg"><div class="dialog"><h2>Export CRA v2.0</h2>
    <div class="choice" data-c="xlsx"><span class="radio"></span><div class="grow"><b style="font-weight:500">Risk register · Excel</b><div class="tiny muted">Every risk with rating, controls, sources, owner and status</div></div></div>
    <div class="choice" data-c="docx"><span class="radio"></span><div class="grow"><b style="font-weight:500">Assessment · Word, our committee template</b><div class="tiny muted">With citations and sign-off in appendices</div></div></div>
    <div class="choice" data-c="pdf"><span class="radio"></span><div class="grow"><b style="font-weight:500">Assessment · PDF for the record</b><div class="tiny muted">Read-only copy kept with the approval</div></div></div>
    <div class="row"><div class="grow"></div>${btn('Cancel', '', 'outline')}${btn('Export', 'download', '', 'b-doexp')}</div></div></div>
  <div class="toast" id="toast"></div>`, btn('Export', 'download', '', 'b-export'));

// ── One project: overview, risks, documents, team ─────────────────────────────────────────────────────────────────
const CATS = [
  ['Process and execution', 'Internal', 4, 'Medium', 'CRA, BIA'],
  ['Data and privacy', 'Internal', 3, 'High', 'PIA, DIA, retention'],
  ['Model', 'Internal', 3, 'Medium', 'MRA, AIA'],
  ['Technology and cyber', 'Internal', 3, 'Medium', 'TRA, threat model'],
  ['Conduct and fair treatment', 'Internal', 2, 'Medium', 'Conduct review, AIA'],
  ['Fraud', 'Internal', 1, 'Low', 'Fraud risk'],
  ['Third party', 'Third party', 4, 'High', 'TPRA, cloud'],
];
S.overview = () => projShell('Overview', `
  <div class="kpis">
    <div class="card kpi"><div class="l">Residual risk</div><div class="v" style="color:var(--hi-fg)">High</div><div class="tiny muted">2 risks above appetite</div></div>
    <div class="card kpi"><div class="l">Risks</div><div class="v">20</div><div class="tiny muted">16 internal · 4 third party</div></div>
    <div class="card kpi"><div class="l">Documents approved</div><div class="v">14 <span class="muted" style="font-size:16px">of 26</span></div><div class="tiny muted">4 in review · 5 drafting</div></div>
    <div class="card kpi"><div class="l">Open questions</div><div class="v">6</div><div class="tiny muted">3 waiting on the project team</div></div>
  </div>
  <div class="row" style="align-items:flex-start;gap:14px">
  <div class="card grow"><div class="row"><h3 style="margin:0">Risk profile by category</h3><div class="grow"></div><span class="tiny muted">L2 risk taxonomy 2026 · residual after tested controls</span></div>
    <div class="split" style="margin:12px 0"><i class="in" style="width:80%">Internal · 16</i><i class="tp" style="width:20%">Third party · 4</i></div>
    <table class="t" id="cats"><tr><th>Category</th><th>Kind</th><th>Risks</th><th>Highest residual</th><th>Found in</th></tr>
    ${CATS.map(([c, k, n, r, d]) => `<tr data-cat="${c}" data-go="register"><td><b style="font-weight:500">${c}</b></td><td>${k === 'Internal' ? badge('', 'Internal') : badge('info', 'Third party')}</td><td>${n}</td><td>${lvl(r)}</td><td class="small muted">${d}</td></tr>`).join('')}</table></div>
  <div class="col" style="width:330px;flex:none">
    <div class="card"><h3>Documents</h3><div class="col small" style="gap:8px">${[['Every project', 9, 13], ['Personal data', 1, 4], ['Vendor and cloud', 2, 3], ['AI and models', 2, 6]].map(([g, a, b]) => `<div><div class="row"><span>${g}</span><span class="grow"></span><span class="muted">${a} of ${b}</span></div><div class="meter"><i style="width:${(a / b) * 100}%"></i></div></div>`).join('')}</div></div>
    <div class="card"><h3>Latest from the team</h3><div class="col small" style="gap:10px">
      <div class="row" style="align-items:flex-start">${badge('teams', 'Teams')}<div><b style="font-weight:500">Ana Ruiz</b> confirmed Sierra is the provider. CRA C23 updated.<div class="tiny muted">13 Nov · #helix-risk</div></div></div>
      <div class="row" style="align-items:flex-start">${badge('grey', 'Ops AI')}<div><b style="font-weight:500">Priya Sharma</b> asked for an outage drill as a mitigation.<div class="tiny muted">21 Nov</div></div></div>
      <div class="row" style="align-items:flex-start">${badge('teams', 'Teams')}<div><b style="font-weight:500">Kofi Mensah</b>: Sierra will send its model provider list by Thursday.<div class="tiny muted">28 Nov · #helix-risk</div></div></div>
    </div></div>
  </div></div>`, btn('Committee pack', 'download', 'outline') + btn('Ask the project', 'msg'));

const REG = [
  ['Helix', 'Transcripts kept too long', 'Customer chat transcripts have no retention rule at the vendor, so data may be kept past our records schedule', 'Data and privacy', 'Internal', 'High', 'High', '0 of 2', 'Ana Ruiz', 'PIA Q4.2'],
  ['Helix', 'Fourth-party model change', 'Sierra can change its model provider without telling us, so answers may change without a re-test', 'Third party', 'Third party', 'High', 'High', '0 of 1', 'Kofi Mensah', 'TPRA Q3.2'],
  ['Helix', 'Wrong decline reason', 'The intent model can misread a card decline request, so customers get a wrong reason and call back', 'Model', 'Internal', 'High', 'Medium', '2 of 3', 'Dana Whitfield', 'MRA Q4.1'],
  ['Helix', 'Prompt change without re-test', 'Prompt and flow changes can reach customers without the release checks', 'Technology and cyber', 'Internal', 'Medium', 'Medium', '1 of 2', 'Ana Ruiz', 'Change risk'],
  ['Helix', 'Vulnerable customers missed', 'Helix may not recognise a customer in hardship, so they are not offered a person', 'Conduct and fair treatment', 'Internal', 'Medium', 'Medium', '1 of 2', 'Dana Whitfield', 'Conduct review'],
  ['Helix', 'Vendor outage', 'An outage at Sierra stops customers finishing requests and raises call volumes', 'Third party', 'Third party', 'High', 'Medium', '2 of 3', 'Kofi Mensah', 'TPRA Q2.1'],
  ['Helix', 'Handoff loses context', 'The handoff can drop the conversation, so customers repeat their details', 'Process and execution', 'Internal', 'Medium', 'Low', '2 of 2', 'Dana Whitfield', 'CRA C20'],
  ['AML copilot', 'Alerts closed without review', 'Suggested closures may be accepted in bulk without an analyst reading them', 'Process and execution', 'Internal', 'High', 'High', '0 of 2', 'Lena Park', 'CRA C12'],
  ['Cheque deposit limit', 'Fraud on the higher limit', 'A higher mobile limit gives more room for deposit fraud before holds apply', 'Fraud', 'Internal', 'High', 'Medium', '1 of 2', 'Omar Haddad', 'Fraud risk'],
  ['Card disputes', 'Summary leaves out a key fact', 'The summary can drop a date or amount the agent relies on to decide', 'Model', 'Internal', 'Medium', 'Low', '3 of 3', 'Mei Chen', 'MRA Q3.3'],
  ['Branch scheduler', 'Booking page not accessible', 'Screen reader users cannot pick a time slot', 'Conduct and fair treatment', 'Internal', 'Medium', 'Medium', '0 of 1', 'Sam Ortiz', 'Accessibility'],
];
S.register = () => {
  const all = SCOPE === 'all';
  const rows = all ? REG : REG.filter((r) => r[0] === 'Helix');
  const t = `<table class="t" id="rtable"><tr>${all ? '<th>Project</th>' : ''}<th>Risk</th><th>Category</th><th>Inherent</th><th>Residual</th><th>Controls tested</th><th>Owner</th></tr>
    ${rows.map(([p, n, d, c, k, i, r, ct, o, src]) => `<tr data-kind="${k}" data-cat="${c}">${all ? `<td class="small"><b style="font-weight:500">${p}</b></td>` : ''}<td><b style="font-weight:500">${n}</b> ${k === 'Third party' ? badge('info', 'Third party') : ''}<span class="sub">${d}</span></td><td class="small">${c}<span class="sub">${src}</span></td><td>${lvl(i)}</td><td>${lvl(r)}</td><td class="small">${ct}</td><td class="small">${o}</td></tr>`).join('')}</table>`;
  const tools = `<div class="toolbar"><div class="input" style="min-width:190px">Search risks…</div><span class="chip on" data-k="all">All · ${all ? 412 : 20}</span><span class="chip" data-k="Internal">Internal · ${all ? 341 : 16}</span><span class="chip" data-k="Third party">Third party · ${all ? 71 : 4}</span><span class="facet">${ic('plus')} Category</span><span class="facet">${ic('plus')} Residual</span>${all ? `<span class="facet">${ic('plus')} Business line</span>` : ''}<span class="grow"></span><span class="tiny muted">Highest residual first</span></div>`;
  const head = header('alert', all ? 'Risk register' : 'Risks', all ? 'Every open risk in every project, internal and third party, from the approved and in-review documents' : 'Every risk found in Helix\'s documents, internal and third party, in one list', btn('Export to Excel', 'download', 'outline'));
  const body = all ? `<div class="row" style="align-items:flex-start;gap:14px"><div class="col grow">${tools}${t}</div><div class="card" style="width:236px;flex:none"><h3>Residual risk, all projects</h3>${heat()}<div class="tiny muted" style="margin-top:8px">Click a cell to filter the list</div></div></div>` : tools + t;
  return all ? shell('register', ['All projects', 'Risk register'], head + body) : shell('register', [PROJ, 'Risks'], head + body);
};

const DOCGROUPS = [
  ['Every project', 'Asked for every change, AI or not', [
    ['CRA', 'Control risk assessment', 'Operational Risk', 38, 31, 'In review'], ['BIA', 'Business impact analysis', 'Business continuity', 22, 22, 'Approved'], ['TRA', 'Technology risk assessment', 'Technology risk', 30, 24, 'In review'], ['', 'Threat model', 'Security architecture', 18, 18, 'Approved'], ['', 'Security architecture review', 'Enterprise architecture', 26, 26, 'Approved'], ['', 'Data classification', 'Data office', 12, 12, 'Approved'], ['', 'Regulatory compliance assessment', 'Compliance', 20, 20, 'Approved'], ['', 'Conduct and fair treatment review', 'Compliance', 16, 11, 'Drafting'], ['', 'Accessibility assessment', 'Digital accessibility', 14, 14, 'Approved'], ['', 'Fraud risk assessment', 'Fraud risk', 15, 15, 'Approved'], ['', 'AML new technology assessment', 'AML compliance', 12, 12, 'Approved'], ['', 'Change and release risk', 'IT change management', 10, 10, 'Approved'], ['PIR', 'Post-implementation review', 'Project team', 9, 0, 'After go-live']]],
  ['Uses personal data', 'Customer or employee information', [
    ['PIA', 'Privacy impact assessment', 'Privacy office', 34, 26, 'In review'], ['DIA', 'Data impact assessment', 'Data office', 24, 15, 'Drafting'], ['', 'Records retention review', 'Records management', 8, 5, 'Gap'], ['', 'Cross-border data transfer', 'Privacy office', 6, 6, 'Approved']]],
  ['Uses a vendor or cloud', 'Sierra runs the assistant', [
    ['TPRA', 'Third party risk assessment', 'Third party risk', 31, 24, 'In review'], ['', 'Cloud risk assessment', 'Technology risk', 19, 19, 'Approved'], ['', 'Legal and contract review', 'Legal', 11, 11, 'Approved']]],
  ['Uses AI or a model', 'Answers customers with a model', [
    ['MRA', 'Model risk assessment', 'Model risk management', 26, 14, 'Drafting'], ['AIA', 'AI impact assessment', 'AI risk', 14, 9, 'Drafting'], ['', 'Model validation', 'Model validation', 20, 0, 'Not started'], ['', 'Bias and fairness testing', 'AI risk', 12, 6, 'Drafting'], ['', 'Model monitoring plan', 'Model owner', 10, 10, 'Approved'], ['', 'GenAI acceptable use check', 'AI risk', 8, 8, 'Approved']]],
];
const docStatus = (s) => ({ Approved: badge('lo', s), 'In review': badge('grey', s), Drafting: badge('info', s), Gap: badge('md', 'Evidence gap'), 'Not started': badge('grey', s), 'After go-live': badge('grey', s) }[s]);
S.documents = () => projShell('Documents', `
  <div class="card row" style="gap:16px"><div class="grow"><b style="font-weight:600">41 shared facts answer 412 of 498 questions across 26 documents</b><div class="small muted">Owner, data used, vendor, hosting, users, criticality, model use. Each fact is confirmed once by the project team, then reused everywhere it is asked.</div></div>${btn('See shared facts', '', 'outline sm')}</div>
  <div class="docgrid" id="docgrid">${DOCGROUPS.map(([g, why, docs]) => `<div class="card dg"><div class="row"><h3 style="margin:0">${g}</h3><span class="grow"></span><span class="tiny muted">${docs.filter((d) => d[5] === 'Approved').length} of ${docs.length} approved</span></div><div class="tiny muted" style="margin:2px 0 8px">${why}</div>
    ${docs.map(([a, n, o, q, f, s]) => `<div class="drow" ${a === 'CRA' ? 'id="d-cra" data-go="draft"' : ''}><div class="grow"><span class="small" style="font-weight:500">${a ? `${a} · ` : ''}${n}</span><span class="tiny muted"> · ${o}</span></div><span class="tiny muted" style="width:52px;text-align:right">${q ? `${f}/${q}` : ''}</span>${docStatus(s)}</div>`).join('')}</div>`).join('')}</div>`, btn('Add document', 'plus', 'outline') + btn('Export all', 'download'));

const THREADS = [
  ['t1', 'CRA C23 · Is Sierra the provider?', 'Architecture design says no third party; the SOW names Sierra', 'Ana Ruiz', 'Teams', 'Answered'],
  ['t2', 'TPRA Q3.2 · Which model providers does Sierra use?', 'Needed for fourth-party risk', 'Kofi Mensah', 'Teams', 'Due Thu'],
  ['t3', 'PIA Q4.2 · How long does the vendor keep transcripts?', 'Nothing in the project answers this', 'Kofi Mensah', 'Ops AI', 'Open'],
  ['t4', 'MRA Q4.1 · Results of the decline-intent test', 'Test plan found, results not uploaded', 'Dana Whitfield', 'Ops AI', 'Open'],
  ['t5', 'Conduct C4 · How does Helix spot hardship?', 'Second-line question to the product owner', 'Dana Whitfield', 'Teams', 'Open'],
];
S.team = () => projShell('Team', `
  <div class="row" style="align-items:stretch;gap:14px;flex:1;min-height:0">
  <div class="col" style="width:440px;flex:none">
    <div class="row small"><span class="chip on">Open · 4</span><span class="chip">Answered · 23</span><span class="grow"></span><span class="tiny muted">${badge('teams', 'Teams')} #helix-risk connected</span></div>
    <div class="card col" style="padding:6px;gap:2px" id="threads">${THREADS.map(([id, q, why, who, ch, s]) => `<div class="qi ${id === 't1' ? 'sel' : ''}" data-t="${id}"><div class="row"><span class="small" style="font-weight:500">${q}</span></div><div class="tiny muted">${why}</div><div class="row tiny" style="margin-top:4px;gap:6px">${badge(ch === 'Teams' ? 'teams' : 'grey', ch)}<span class="muted">${who}</span><span class="grow"></span>${s === 'Answered' ? badge('lo', s) : s === 'Open' ? badge('md', s) : badge('grey', s)}</div></div>`).join('')}</div>
    <div class="card"><h3>People</h3><div class="col small" style="gap:4px">${[['Dana Whitfield', 'Product owner · project team'], ['Ana Ruiz', 'Solution architect · project team'], ['Kofi Mensah', 'Vendor manager'], ['Priya Sharma', 'Second line · reviewer'], ['Lena Park', 'Privacy office']].map(([n, r]) => `<div class="row"><b style="font-weight:500">${n}</b><span class="grow"></span><span class="tiny muted">${r}</span></div>`).join('')}</div></div>
  </div>
  <div class="card col grow" style="gap:12px;min-width:0;align-items:stretch"><div class="row"><b>CRA C23 · Is Sierra the provider?</b><span class="grow"></span>${badge('lo', 'Answered')}</div>
    <div class="msg bot small"><b>Ops AI</b> · The architecture design v3 says no third party is involved. The Sierra statement of work names Sierra as the platform provider. Which is current? <span class="tiny muted">12 Nov 09:15</span></div>
    <div class="msg small" style="border:1px solid var(--border)"><b>Priya Sharma</b> · Ana, this decides whether the CRA needs third-party controls. <span class="tiny muted">12 Nov 11:02</span></div>
    <div class="msg small" style="background:var(--accent);margin-left:auto;max-width:80%"><b>Ana Ruiz</b> ${badge('teams', 'from Teams')} · Sierra is the provider. The design doc is out of date, I'll update it this week. <span class="tiny muted">13 Nov 10:20</span></div>
    <div class="banner" style="border-color:#b9dcc4;background:#f1f8f3">${ic('check')}<div class="grow small">Answer saved as evidence. CRA C23 draft updated and marked for the owner to attest. Architecture design flagged as out of date.</div></div>
    <div class="row" style="margin-top:auto"><div class="input grow">Reply here or in Microsoft Teams…</div>${btn('Send', 'send')}</div>
  </div></div>`, btn('Ask the project team', 'plus'));

// ── Demo engine ──
const cursor = () => $('#cursor');
let cx = 600, cy = 420;
async function move(sel, dx = 0.5, dy = 0.5) {
  const el = typeof sel === 'string' ? $(sel) : sel;
  if (!el) throw new Error(`no element ${sel}`);
  const r = el.getBoundingClientRect();
  cursor().style.display = 'block'; cx = r.left + r.width * dx; cy = r.top + r.height * dy;
  cursor().style.transform = `translate(${cx}px, ${cy}px)`;
  await wait(650);
}
async function click(sel, dx, dy) {
  await move(sel, dx, dy);
  const c = cursor(); c.classList.remove('click'); void c.offsetWidth; c.classList.add('click');
  const el = typeof sel === 'string' ? $(sel) : sel;
  if (el.classList.contains('btn')) { el.classList.add('pressed'); setTimeout(() => el.classList.remove('pressed'), 300); }
  await wait(350);
}
async function type(sel, text) {
  const el = $(sel);
  for (let i = 1; i <= text.length; i++) { el.innerHTML = `${text.slice(0, i)}<span class="caret"></span>`; await wait(45); }
}
const toast = async (t) => { const el = $('#toast'); el.innerHTML = `${ic('check')} ${t}`; el.classList.add('show'); await wait(1600); };
// A screen id comes from the address or a data attribute: only S's own screens are called, looked up in a Map so an
// inherited property such as constructor is never reached.
const SCREENS = new Map(Object.entries(S).filter(([, f]) => typeof f === 'function'));
const screen = (id) => SCREENS.get(id) || null;
function render(id) { const f = screen(id) || S.overview; if (SCREEN_SCOPE[id]) SCOPE = SCREEN_SCOPE[id]; document.body.innerHTML = f(); cursor().style.transform = `translate(${cx}px, ${cy}px)`; }
const tab = (wrap, i) => { $$(`${wrap} span`).forEach((s, j) => s.classList.toggle('on', i === j)); };

const FLOWS = {
  async portfolio() {
    render('portfolio'); await wait(900);
    await click('#f-ai'); $('#f-ai').innerHTML = `${ic('plus')} Uses AI <b>Yes</b>`;
    $$('#ptable tr[data-ai]').forEach((r) => r.classList.toggle('hidden', r.dataset.ai !== 'true')); await wait(1500);
    await click('#f-ai'); $('#f-ai').innerHTML = `${ic('plus')} Uses AI`; $$('#ptable tr[data-ai]').forEach((r) => r.classList.remove('hidden'));
    await click('#ptable tr[data-ai]', 0.15); $('#ptable tr[data-ai]').classList.add('sel'); await wait(1400);
  },
  async inventory() {
    render('inventory'); await wait(900);
    await click('#t-vendor'); tab('.tabs', 3); $$('#itable tr[data-kind]').forEach((r) => r.classList.toggle('hidden', r.dataset.kind !== 'vendor')); await wait(700);
    $('#vbanner').innerHTML = `<div class="banner appear">${ic('alert')}<div class="grow"><b>Salesforce Service Cloud turned on AI reply drafting</b> (vendor notice, 27 Nov). It now writes customer emails. The approved TPRA did not cover this.</div>${btn('Reopen TPRA', '', 'sm', 'b-reopen')}</div>`;
    await wait(1800); await click('#b-reopen');
    $('#vbanner').innerHTML = `<div class="banner appear" style="border-color:#b9dcc4;background:#f1f8f3">${ic('check')}<div class="grow"><b>TPRA reopened</b> for Salesforce Service Cloud · 4 rows assigned to Kofi Mensah, due 6 Dec</div></div>`;
    const r = $$('#itable tr[data-kind="vendor"]')[0]; r.children[4].innerHTML = badge('md', 'Reassessing'); r.classList.add('flash'); await wait(1800);
  },
  async hub() {
    render('hub'); await wait(800);
    await click('#hubq', 0.3); await type('#hubq', 'What are the key requirements for assessing third party risk? One line each.');
    await click('#b-ask'); $('#hubchat').innerHTML = `<div class="msg me small appear">What are the key requirements for assessing third party risk? One line each.</div>`; $('#hubq').innerHTML = 'Ask about a policy requirement…';
    await wait(700); $('#hubchat').insertAdjacentHTML('beforeend', HUB_A); await wait(3200);
  },
  async policies() {
    render('policies'); await wait(900);
    await click('#pol-tprm', 0.3); $('#pol-tprm').classList.add('sel'); $('#poldetail').innerHTML = policyDetail(); await wait(2400);
    $('#impact').innerHTML = impact(); await wait(2400);
  },
  async templates() {
    render('templates'); await wait(900);
    await click('#b-learn');
    $('#learn').innerHTML = `<div class="grow"><b style="font-weight:600">Reading 14 past CRAs…</b><div class="meter" style="margin-top:8px"><i id="lm"></i></div></div>`;
    await wait(100); $('#lm').style.width = '100%'; await wait(1300);
    $('#learn').innerHTML = `<div class="grow"><b style="font-weight:600">Draft ready: 38 questions, 2 scales, 4 bands, 8 register columns</b><div class="small muted">Every item links to the past assessments it came from. Nothing is used until Operational Risk and the second line approve it.</div></div>${badge('info', 'Draft')}`;
    await click('#ttabs span:nth-child(2)'); tab('#ttabs', 1); $('#tbody').innerHTML = T.scales(); await wait(1900);
    await click('#ttabs span:nth-child(3)'); tab('#ttabs', 2); $('#tbody').innerHTML = T.bands(); await wait(1500);
    await click('#ttabs span:nth-child(4)'); tab('#ttabs', 3); $('#tbody').innerHTML = T.columns(); await wait(1700);
    await move('#b-approve'); await wait(500);
  },
  async workbench() {
    render('workbench'); await wait(900);
    await click('[data-f="fam-3"]'); $$('[data-f^="fam-"]').forEach((c) => c.classList.toggle('on', c.dataset.f === 'fam-3'));
    $$('#docs tr[data-fam]').forEach((r) => r.classList.toggle('hidden', r.dataset.fam !== 'Third party')); await wait(1300);
    await click('[data-f="fam-0"]'); $$('[data-f^="fam-"]').forEach((c) => c.classList.toggle('on', c.dataset.f === 'fam-0')); $$('#docs tr').forEach((r) => r.classList.remove('hidden'));
    await click('#b-connect'); $('#addsrc').innerHTML = badge('solid', 'Uploaded: Sierra SOC 2 report.pdf');
    $('#docs tr:nth-child(1)').insertAdjacentHTML('afterend', `<tr class="appear flash"><td class="small">Sierra SOC 2 Type II report, 2026</td><td class="muted small">Uploaded</td><td>${badge('', 'Third party')}</td><td>${badge('lo', 'Completed')}</td><td class="small">88</td></tr>`);
    const nv = [74, 79, 48, 41, 55];
    $$('#cov > div').forEach((d, i) => { d.querySelector('i').style.width = `${nv[i]}%`; d.querySelector('[data-v]').textContent = `${nv[i]}%`; d.querySelector('.meter').classList.toggle('warn', nv[i] < 50); });
    await wait(2400);
  },
  async chat() {
    render('chat'); await wait(800);
    await click('#pq', 0.3); await type('#pq', "What happens when Helix cannot resolve a customer's request? Cite evidence and flag conflicts.");
    await click('#b-pask'); $('#pchat').innerHTML = `<div class="msg me small appear">What happens when Helix cannot resolve a customer's request? Cite evidence and flag conflicts.</div>`; $('#pq').innerHTML = 'Ask about this project…';
    await wait(600); $('#pchat').insertAdjacentHTML('beforeend', CHAT_A1); await wait(2600);
    $('#pchat').innerHTML = `<div class="msg me small appear">How long does Sierra keep chat transcripts?</div>`; await wait(600);
    $('#pchat').insertAdjacentHTML('beforeend', CHAT_A2); await wait(2400);
  },
  async scope() {
    render('scope'); await wait(800);
    for (const q of ['q1', 'q2', 'q3', 'q4', 'q5']) {
      const a = q === 'q5' ? 1 : 0;
      await click(`#${q} span:nth-child(${a + 1})`); $(`#${q} span:nth-child(${a + 1})`).classList.add('on');
      if (a === 0 && PACK[q]) { if ($('#pack .muted')) $('#pack').innerHTML = ''; for (const [k, n, w] of PACK[q]) $('#pack').insertAdjacentHTML('beforeend', `<div class="row appear" style="border:1px solid var(--border);border-radius:8px;padding:6px 10px"><b style="width:44px">${k}</b><span class="grow">${n}</span>${w === 'AI' ? badge('info', 'AI') : badge('grey', 'All projects')}</div>`); }
    }
    $('#pack').insertAdjacentHTML('beforeend', `<div class="tiny muted appear" style="margin-top:4px">5 assessments · 127 questions · 29 answered from the intake</div>`);
    await wait(1000); await click('#b-draft'); await wait(900);
  },
  async people() {
    render('people'); await wait(900);
    await click('#b-ask');
    $('#qpanel').innerHTML = `<div class="card appear"><h3>Question for Ana Ruiz</h3><div class="small"><b style="font-weight:500">CRA C23</b> · The architecture design says no third party is involved; the SOW names Sierra. Which is current?</div><div class="row small muted" style="margin-top:8px">Due Fri 22 Nov · reminder on Thu · by email</div></div>`;
    $('#gap1').lastElementChild.outerHTML = badge('md', 'Asked Ana · due Fri'); $('#ana-q').innerHTML = badge('md', '2 questions');
    await wait(1900);
    $('#qpanel').insertAdjacentHTML('beforeend', `<div class="card appear"><div class="row small"><b style="font-weight:600">Reply from Ana Ruiz</b><span class="grow"></span><span class="tiny muted">by email · 2 h later</span></div><div class="msg me small" style="max-width:100%;margin-top:8px">The SOW is current. The design doc predates the Sierra contract; I'll update it.</div><div class="row wrap" style="gap:6px;margin-top:8px">${badge('lo', 'Cited on CRA C23')}${badge('grey', 'Awaiting owner attestation')}</div></div>`);
    $('#gap1').lastElementChild.outerHTML = badge('lo', 'Answered');
    await wait(2400);
  },
  async draft() {
    render('draft'); await wait(900);
    const q = $('[data-q="C23"]'); await click(q, 0.4); $$('.qi').forEach((x) => x.classList.toggle('sel', x === q));
    $('#draftpane').innerHTML = draftBody(false, false); $('#evpane').innerHTML = evBody(); await wait(1600);
    $('#draftpane').innerHTML = draftBody(true, false); await wait(2600);
    await move($$('.risk')[3], 0.5, 0.3); await wait(1200);
    await click('#b-accept');
    $('#draftpane').innerHTML = draftBody(true, true).replace('<div class="risk unsup">', '<div class="risk unsup" style="opacity:.5">').replace(/<span class="badge hi">.{0,200}?No supporting evidence<\/span>/, badge('md', 'Left out · asked Kofi Mensah'));
    q.querySelector('div:last-child').innerHTML = st('Accepted'); await wait(1600);
  },
  async judge() {
    render('judge'); await wait(900);
    $('#rub [data-k="major"]').classList.add('on');
    $('#rub [data-k="major"]').insertAdjacentHTML('beforeend', '<div class="tiny appear" style="margin-top:3px">Judge’s reason: Story 28 shows customers cannot self-serve during a vendor outage; the SOW allows up to 8 hours to restore.</div>'); await wait(1800);
    $('#calc').innerHTML = `<div class="card appear" style="padding:10px 12px"><div class="calc"><span class="k">Likelihood</span><span>3 · Possible</span><span class="k">Impact</span><span>4 · Major</span><span class="k"><b style="color:var(--foreground)">Inherent risk</b></span><span><b>12 · High</b></span><span class="k" id="ctl">Controls tested</span><span id="ctlv">…</span><span class="k"><b style="color:var(--foreground)">Residual risk</b></span><span id="res">…</span></div></div>`; await wait(1200);
    for (const [c, o, e, r] of MT) { $('#mt').insertAdjacentHTML('beforeend', `<div class="mtest appear"><div class="row"><b style="font-weight:500">${c}</b><span class="grow"></span>${r === 'Met' ? badge('lo', r) : badge('hi', r)}</div><div class="tiny"><span class="muted">Expected:</span> ${o}</div><div class="tiny"><span class="muted">Evidence:</span> ${e}</div></div>`); await wait(700); }
    $('#ctlv').innerHTML = '2 of 3 met'; $('#res').innerHTML = lvl('Medium'); await wait(1000);
    $('#mt').insertAdjacentHTML('beforeend', `<div class="row small appear">${ic('plus', 'muted')}<span class="grow">Outage drill added as a mitigation, owner Kofi Mensah</span></div>`); await wait(2000);
  },
  async review() {
    render('review'); await wait(1000);
    await click('#queue tr[data-i="0"]', 0.2); $('#queue tr[data-i="0"]').classList.add('sel');
    $('#queue tr[data-i="0"] .acts').innerHTML = `${btn('Agree', '', 'sm', 'b-acc')} ${btn('Challenge', '', 'outline sm')} ${btn('Return', '', 'outline sm')}`; await wait(900);
    await click('#b-acc');
    $('#queue tr[data-i="0"] .acts').innerHTML = `<span class="small">${badge('lo', 'Opinion recorded')}</span>`; $('#done').textContent = '15 of 38'; $('#donebar').style.width = '39%';
    await toast('Opinion recorded with reason · next: approval authority'); await wait(300);
    await click('#queue tr[data-i="3"]', 0.2); $('#queue tr[data-i="3"]').classList.add('sel'); $('#queue tr[data-i="0"]').classList.remove('sel'); await wait(1600);
  },
  async library() {
    render('library'); await wait(800);
    await click('#libq', 0.3); await type('#libq', 'vendor outage customer self-service');
    $('#fbl').textContent = 'Third party'; $('#libres').innerHTML = libCards(true); await wait(1800);
    await click('#b-use'); $('#libres .card').insertAdjacentHTML('beforeend', `<div class="row small appear" style="margin-top:8px">${ic('check')} Added to Helix CRA C23 as a starting draft, linked to the 3 approvals it came from</div>`); await wait(2000);
  },
  async releases() {
    render('releases'); await wait(900);
    await click('#v2', 0.3); $('#v2').classList.add('sel'); $('#reldetail').innerHTML = relDetail(); await wait(2600);
    await click('#b-confirm'); $$('#reopen .rs').forEach((c) => (c.innerHTML = badge('solid', 'Reopened'))); await wait(1800);
  },
  async export() {
    render('export'); await wait(1200);
    await click('#b-export'); $('#exdlg').classList.add('open'); await wait(700);
    await click('.choice[data-c="docx"]', 0.3); $('.choice[data-c="docx"]').classList.add('on'); await wait(600);
    await click('#b-doexp'); $('#exdlg').classList.remove('open'); await toast('Helix CRA v2.0.docx saved to Files, with 64 citations and the audit trail'); await wait(800);
  },
  async evaluation() {
    render('evaluation'); await wait(1200);
    await click('#b-run'); $('#runlbl').textContent = 'Running: prompt v13 on 40 assessments…'; await wait(1800);
    $('#runlbl').textContent = 'Last run: prompt v13 · just now'; $('#evk').innerHTML = evKpis(true);
    const nv = [87, 83, 80, 74]; $$('#bytype i').forEach((i, j) => (i.style.width = `${nv[j]}%`)); await wait(2400);
  },
  async 't-scales'() { render('templates'); $('#learn').remove(); tab('#ttabs', 1); $('#tbody').innerHTML = T.scales(); cursor().style.display = 'none'; },
  async 't-bands'() { render('templates'); $('#learn').remove(); tab('#ttabs', 2); $('#tbody').innerHTML = T.bands(); cursor().style.display = 'none'; },
  async 't-columns'() { render('templates'); $('#learn').remove(); tab('#ttabs', 3); $('#tbody').innerHTML = T.columns(); cursor().style.display = 'none'; },
  async 't-policy'() { render('templates'); $('#learn').remove(); tab('#ttabs', 2); $('#tbody').innerHTML = T.policy(); cursor().style.display = 'none'; },
};

window.demo = { play: (id) => (Object.prototype.hasOwnProperty.call(FLOWS, id) ? FLOWS[id]() : undefined), flows: Object.keys(FLOWS), render };
const start = location.hash.slice(1);
render(screen(start) ? start : 'overview'); cursor().style.display = 'none';
document.body.classList.add('showver');
document.addEventListener('click', (e) => {
  const t = e.target;
  if (t.closest('#vertoggle')) { document.body.classList.toggle('showver'); return; }
  if (t.closest('#scope')) { $('#scopemenu').classList.toggle('open'); return; }
  const sc = t.closest('[data-scope]');
  if (sc) { const cur = location.hash.slice(1) || 'portfolio'; SCOPE = sc.dataset.scope; const keep = ['register', 'review', 'hub', 'library', 'policies', 'templates', 'evaluation'].includes(cur) ? cur : SCOPE === 'all' ? 'portfolio' : 'overview'; go(keep); return; }
  const chip = t.closest('#rtable') ? null : t.closest('.chip[data-k]');
  if (chip) { $$('.chip[data-k]').forEach((c) => c.classList.toggle('on', c === chip)); $$('#rtable tr[data-kind]').forEach((r) => r.classList.toggle('hidden', chip.dataset.k !== 'all' && r.dataset.kind !== chip.dataset.k)); return; }
  const th = t.closest('[data-t]'); if (th) { $$('[data-t]').forEach((x) => x.classList.toggle('sel', x === th)); return; }
  const g = t.closest('[data-go]'); if (g && screen(g.dataset.go)) { go(g.dataset.go); return; }
  const pr = t.closest('#ptable tr[data-ai]'); if (pr && pr.textContent.includes('Helix')) { go('overview'); return; }
  const n = t.closest('[data-nav]'); if (n && screen(n.dataset.nav)) go(n.dataset.nav);
});
function go(id) { const f = screen(id); if (!f) return; if (SCREEN_SCOPE[id]) SCOPE = SCREEN_SCOPE[id]; history.replaceState(null, '', `#${id}`); document.body.innerHTML = f(); cursor().style.display = 'none'; }
