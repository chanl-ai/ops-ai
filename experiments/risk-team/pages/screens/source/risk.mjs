// Risk area of the Ops AI console, drawn on the mock kit so every part is a console component. Two scopes share one
// set of pages: All projects (the second line's portfolio) and one project (Helix). Data is invented.
// Build: node <codeloop-next>/packages/mock-kit/bin/mock.mjs build risk.mjs --theme <theme dir> --out <dir>; see the lab's docs page
import fs from 'node:fs';

// Bank name, area and logo come from brand.json so the same mock can be shown to another bank by editing one file.
const here = new URL('.', import.meta.url);
const BRAND = JSON.parse(fs.readFileSync(new URL('brand.json', here), 'utf8'));
const LOGO = `data:image/png;base64,${fs.readFileSync(new URL(BRAND.logo, here)).toString('base64')}`;
const TITLE = `${BRAND.org} | ${BRAND.area}`;

export default ({ k }) => {
  const { button, badge, icon, tabs, alert, titleCell, statusText, muted, hint, link, toolbar, facet, tableView, pageHeader, region, card, keyValue, sheet, viewTabs, commandMenu, select, avatar, inline, textarea, to } = k;

  // ---------- small layout helpers (Tailwind classes the console already ships) ----------
  const stack = (...p) => `<div class="flex flex-col gap-6 pt-6">${p.join('')}</div>`;
  const row = (...p) => `<div class="flex flex-wrap items-center gap-2">${p.join('')}</div>`;
  // text-sm, never text-xs: these screens are shrunk onto slides and 12px text stops being readable there.
  const small = (t) => `<div class="text-sm text-muted-foreground leading-relaxed">${t}</div>`;
  const grid = (...cards) => `<div class="grid grid-cols-2 gap-4 lg:grid-cols-4">${cards.join('')}</div>`;
  // Wraps below ~1000px: main takes the rest, side holds at 300-340px.
  const split = (main, side) => `<div class="flex flex-wrap items-start gap-6"><div class="flex min-w-0 flex-col gap-6" style="flex:1 1 620px">${main}</div><div class="flex flex-col gap-6" style="flex:1 1 320px;max-width:100%">${side}</div></div>`;
  const pcard = (title, inner) => card(title, `<div class="p-5">${inner}</div>`);
  const stat = (label, value, sub) => pcard(label, `<div class="text-3xl font-semibold tabular-nums">${value}</div>${sub ? small(sub) : ''}`);
  const ok = (t) => statusText('success', t, 'circle-check');
  const warn = (t) => statusText('warning', t, 'clock');
  const bad = (t) => statusText('danger', t, 'circle-alert');
  const level = (l) => ({ Critical: badge('destructive', l), High: badge('destructive', l), Medium: badge('warning', l), Low: badge('success', l) })[l] ?? badge('outline', l);
  const kind = (k2) => (k2 === 'Third party' ? badge('info', 'Third party') : badge('outline', 'Internal'));
  const ver = (v) => badge('secondary', `V${v}`);

  // ---------- sidebar: the console's sidebar, cut down to the Risk area ----------
  // The team switcher at the top becomes the project switcher (shadcn sidebar-07 TeamSwitcher); the rest of
  // the console's nav is dropped so the left rail holds only what the chosen scope needs.
  const ROWS = {
    all: [['/risk', 'Overview', 'chart-column'], ['/risk/projects', 'Projects', 'layout-grid'], ['/risk/register', 'Risk register', 'triangle-alert'], ['/risk/reviews', 'Review queue', 'list-checks'], ['/risk/inventory', 'AI inventory', 'bot']],
    helix: [['/risk/helix', 'Overview', 'gauge'], ['/risk/helix/risks', 'Risks', 'triangle-alert'], ['/risk/helix/documents', 'Documents', 'files'], ['/risk/helix/evidence', 'Evidence', 'folder-search'], ['/risk/helix/questions', 'Questions', 'messages-square'], ['/risk/helix/releases', 'Releases', 'tag']],
    standards: [['/risk/hub', 'Risk knowledge hub', 'library'], ['/risk/answers', 'Answer library', 'book-open'], ['/risk/policies', 'Policies and rule sets', 'gavel'], ['/risk/types', 'Assessment types', 'layers']],
  };
  const PROJECT_ITEMS = [
    { text: 'Helix virtual assistant', trailing: 'High' },
    { text: 'AML alert triage copilot', trailing: 'High' },
    { text: 'Card dispute summarizer', trailing: 'Medium' },
    { text: 'Mobile cheque deposit limit', trailing: 'Medium' },
  ];
  const switcherMenu = (scope) => `<div style="position:absolute;left:0;top:52px;z-index:50;width:300px">${commandMenu({
    placeholder: 'Find a project…',
    framed: true,
    groups: [
      { items: [{ text: 'All projects', trailing: '64', selected: scope === 'all' }] },
      { label: 'Recent', items: PROJECT_ITEMS.map((p, i) => ({ ...p, selected: scope !== 'all' && i === 0 })) },
    ],
    note: 'Projects you own or review. Search finds the rest.',
  })}</div>`;
  const riskSidebar = (scope, open) => (html) => {
    const rowStart = html.lastIndexOf('<li', html.indexOf('href="/cases"'));
    const tmpl = html.slice(rowStart, html.indexOf('</li>', rowStart) + 5);
    const rowFor = ([href, label, ic]) => tmpl.replace('href="/cases"', `href="${href}"`).replace(/<svg[\s\S]*?<\/svg>/, icon(ic)).replace('>Cases<', `>${label}<`);
    const gStart = html.indexOf('<div data-slot="collapsible" data-sidebar="group" class="relative flex w-full min-w-0 flex-col p-2" data-nav-group="Data Hub"');
    const groupT = html.slice(gStart, html.indexOf('<div data-slot="collapsible" data-sidebar="group"', gStart + 10));
    const ulOpen = groupT.indexOf('>', groupT.indexOf('<ul')) + 1;
    const group = (label, rows) => groupT.slice(0, ulOpen).replace('data-nav-group="Data Hub"', `data-nav-group="${label}"`).replace('>Data Hub<', `>${label}<`) + rows.map(rowFor).join('') + groupT.slice(groupT.lastIndexOf('</ul>'));
    const name = scope === 'all' ? 'All projects' : 'Helix';
    const sub = scope === 'all' ? '64 projects' : 'Virtual assistant · AI';
    let h = html.replace('aria-label="Team: Operations. Switch team"', `aria-label="Project: ${name}. Switch project"`).replace('>Operations<', `>${name}<`).replace('Local tenant · Ops AI', sub);
    const tile = h.indexOf('<div class="flex aspect-square size-8');
    const tileSvg = h.indexOf('<svg', tile);
    h = h.slice(0, tileSvg) + icon(scope === 'all' ? 'layout-grid' : 'folder') + h.slice(h.indexOf('</svg>', tileSvg) + 6);
    const brandRow = `<div class="flex items-center gap-2 px-2 pt-1 pb-3"><img src="${LOGO}" alt="${BRAND.org}" style="height:32px;width:auto"></div>`;
    const ulFirst = h.indexOf('<ul', h.indexOf('data-slot="sidebar-header"'));
    h = h.slice(0, ulFirst) + brandRow + h.slice(ulFirst);
    if (open) { const btnEnd = h.indexOf('</button>', h.indexOf(`>${name}<`)) + 9; h = h.slice(0, btnEnd) + switcherMenu(scope) + h.slice(btnEnd); }
    const firstUlEnd = h.indexOf('</ul>', h.indexOf(`>${name}<`)) + 5;
    const content = h.indexOf('<div data-slot="sidebar-content"');
    const headerEnd = h.lastIndexOf('</div>', content);
    h = h.slice(0, firstUlEnd) + h.slice(headerEnd);
    const c2 = h.indexOf('<div data-slot="sidebar-content"');
    const contentOpenEnd = h.indexOf('>', c2) + 1;
    const footer = h.indexOf('<div data-slot="sidebar-footer"');
    const contentClose = h.lastIndexOf('</div>', footer);
    return h.slice(0, contentOpenEnd) + group(scope === 'all' ? 'All projects' : 'This project', ROWS[scope]) + group('Standards', ROWS.standards) + h.slice(contentClose);
  };
  const shellFor = (scope, crumbs, active, open = false) => ({ tenant: undefined, search: 'Search or jump to…', crumbs: [TITLE, ...crumbs.slice(1)], active, sidebarEdit: riskSidebar(scope, open) });

  const errorState = (what) => ({ icon: 'circle-alert', title: `Couldn’t load ${what}`, body: 'The request failed. Nothing changed; try again in a moment.', action: button('outline', 'Try again') });


  const avatarName = (n) => inline(avatar({ text: n.split(' ').map((w) => w[0]).join('') }), `<span class="text-sm">${n}</span>`);
  const heat = region(
    'New: residual risk heat map (likelihood × impact). No chart in components/ covers a 5×5 matrix; built from the card and badge tokens, each cell links to the register filtered to it',
    pcard('Residual risk, all projects', `<div style="display:grid;grid-template-columns:16px repeat(5,1fr);gap:4px;font-size:14px">${[5, 4, 3, 2, 1].map((l) => `<span class="text-muted-foreground">${l}</span>` + [1, 2, 3, 4, 5].map((i) => { const s = l * i; const bg = s >= 15 ? 'var(--destructive)' : s >= 8 ? '#f5b544' : s >= 4 ? '#f7dfa3' : '#cfe8d6'; const n = { 25: 2, 20: 3, 16: 1, 15: 4, 12: 6, 10: 5, 9: 9, 8: 8, 6: 12, 4: 14, 3: 21, 2: 9 }[s] ?? ''; return `<span style="background:${bg};color:${s >= 15 ? '#fff' : 'inherit'};border-radius:6px;height:40px;display:grid;place-items:center;font-weight:600">${n}</span>`; }).join('')).join('')}<span></span>${[1, 2, 3, 4, 5].map((i) => `<span class="text-muted-foreground" style="text-align:center">${i}</span>`).join('')}</div>${small('Likelihood (rows) × impact (columns), after tested controls')}`),
  );
  // =====================================================================================================
  // 0. All projects › Overview: portfolio analytics, laid out like Chanl's analytics page
  //    (hero widgets, selectable summary cards, one full-width trend, then paired breakdowns)
  // =====================================================================================================
  const WEEKS = ['8 Sep', '15', '22', '29', '6 Oct', '13', '20', '27', '3 Nov', '10', '17', '24', '1 Dec'];
  const OPENED = [38, 42, 35, 51, 47, 44, 39, 38, 43, 41, 37, 33, 29];
  const CLOSED = [21, 25, 30, 28, 36, 40, 42, 39, 45, 48, 44, 47, 41];
  const OPEN_TOTAL = [430, 447, 452, 475, 486, 490, 487, 506, 507, 500, 493, 479, 467].map((v) => v - 55);
  const axisText = 'font-size="12" fill="var(--muted-foreground)" font-family="inherit"';
  const spark = (vals, w = 300, h = 72) => {
    const mx = Math.max(...vals), mn = Math.min(...vals);
    const pts = vals.map((v, i) => [(i / (vals.length - 1)) * w, h - 6 - ((v - mn) / (mx - mn || 1)) * (h - 12)]);
    const line = pts.map((q, i) => `${i ? 'L' : 'M'}${q[0].toFixed(1)},${q[1].toFixed(1)}`).join('');
    return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}" preserveAspectRatio="none"><path d="${line}L${w},${h}L0,${h}Z" fill="var(--chart-1)" fill-opacity=".18"/><path d="${line}" fill="none" stroke="var(--chart-1)" stroke-width="2.5"/></svg>`;
  };
  const donut = (parts, size = 132) => {
    const tot = parts.reduce((a, p) => a + p[1], 0); let acc = 0; const r = 50, c = 2 * Math.PI * r;
    const arcs = parts.map(([, v, col]) => { const len = (v / tot) * c; const el = `<circle r="${r}" cx="66" cy="66" fill="none" stroke="${col}" stroke-width="18" stroke-dasharray="${len} ${c - len}" stroke-dashoffset="${-acc}" transform="rotate(-90 66 66)"/>`; acc += len; return el; }).join('');
    return `<svg viewBox="0 0 132 132" width="${size}" height="${size}">${arcs}<text x="66" y="64" text-anchor="middle" font-size="24" font-weight="600" fill="currentColor">${tot}</text><text x="66" y="84" text-anchor="middle" ${axisText}>open risks</text></svg>`;
  };
  const legend = (items) => `<div class="flex flex-col gap-2">${items.map(([l, v, col]) => `<div class="flex items-center gap-2 text-sm"><span style="width:10px;height:10px;border-radius:3px;background:${col}"></span><span class="flex-1">${l}</span><span class="tabular-nums font-medium">${v}</span></div>`).join('')}</div>`;
  const trend = () => {
    const w = 1000, h = 260, pad = 36, bw = (w - pad) / WEEKS.length;
    const mx = 60;
    const y = (v) => h - 28 - (v / mx) * (h - 48);
    const grid = [0, 20, 40, 60].map((g) => `<line x1="${pad}" x2="${w}" y1="${y(g)}" y2="${y(g)}" stroke="var(--border)"/><text x="0" y="${y(g) + 4}" ${axisText}>${g}</text>`).join('');
    const bars = WEEKS.map((wk, i) => { const x = pad + i * bw; return `<rect x="${x + bw * 0.16}" y="${y(OPENED[i])}" width="${bw * 0.32}" height="${y(0) - y(OPENED[i])}" rx="3" fill="var(--chart-1)"/><rect x="${x + bw * 0.52}" y="${y(CLOSED[i])}" width="${bw * 0.32}" height="${y(0) - y(CLOSED[i])}" rx="3" fill="var(--chart-2)"/><text x="${x + bw / 2}" y="${h - 6}" text-anchor="middle" ${axisText}>${wk}</text>`; }).join('');
    return `<svg viewBox="0 0 ${w} ${h}" width="100%" height="${h}">${grid}${bars}</svg>`;
  };
  const hbars = (rows) => `<div class="flex flex-col gap-3">${rows.map(([l, hi, me, lo]) => { const t = hi + me + lo; return `<div class="flex flex-col gap-1"><div class="flex justify-between text-sm"><span>${l}</span><span class="tabular-nums text-muted-foreground">${t}</span></div><div style="display:flex;height:12px;border-radius:6px;overflow:hidden;background:var(--muted)"><span style="width:${(hi / 90) * 100}%;background:var(--destructive)"></span><span style="width:${(me / 90) * 100}%;background:#f5b544"></span><span style="width:${(lo / 90) * 100}%;background:var(--chart-2)"></span></div></div>`; }).join('')}</div>`;
  const kpi = (label, value, delta, tone, on) =>
    `<div class="rounded-lg border bg-card p-5" style="${on ? 'box-shadow:0 0 0 2px var(--primary) inset;' : ''}cursor:pointer"><div class="text-sm text-muted-foreground">${label}</div><div class="text-3xl font-semibold tabular-nums" style="margin-top:4px">${value}</div><div class="text-sm" style="margin-top:4px;color:${tone === 'good' ? 'var(--chart-2)' : tone === 'bad' ? 'var(--destructive)' : 'var(--muted-foreground)'}">${delta}</div></div>`;
  const LINES = [
    ['Consumer digital', 14, 118, 7, '11 days'],
    ['Financial crimes', 9, 84, 5, '14 days'],
    ['Cards', 11, 61, 2, '6 days'],
    ['Payments', 8, 57, 3, '9 days'],
    ['Commercial', 12, 52, 2, '12 days'],
    ['Retail banking', 10, 40, 0, '5 days'],
  ];
  const linesTable = {
    columns: ['Business line', 'Projects', 'Open risks', 'Above appetite', 'Median sign-off'],
    rows: LINES.map(([l, p2, r, a, d]) => [`<a ${to('projects', { state: null })}>${titleCell({ title: l })}</a>`, `<span class="tabular-nums">${p2}</span>`, `<span class="tabular-nums">${r}</span>`, a ? bad(String(a)) : muted('0'), muted(d)]),
    empty: { icon: 'chart-column', title: 'No projects in review yet', body: 'Charts fill in once the first project finishes its intake.', action: button('primary', 'New project', 'plus') },
    loading: [160, 60, 70, 80, 90],
  };
  const ATTENTION = [
    ['circle-alert', 'Mitigation overdue 12 days', 'Branch appointment scheduler · Accessibility C3', 'Sam Ortiz'],
    ['circle-alert', 'Above appetite, no plan', 'AML alert triage copilot · Alerts closed in bulk', 'Lena Park'],
    ['clock', 'Exception expires in 9 days', 'Helix · Vendor model change notice (TPRA Q3.2)', 'Kofi Mensah'],
    ['clock', 'Waiting on project team 14 days', 'Mobile cheque deposit limit · Fraud evidence', 'Omar Haddad'],
  ];
  const analytics = k.screen({
    id: 'analytics',
    title: 'Risk overview',
    ...shellFor('all', ['Risk', 'All projects', 'Overview'], '/risk'),
    states: [['default', 'Open risks selected'], ['loading', 'Loading'], ['empty', 'No projects yet'], ['error', 'Error']],
    body: (st) => {
      const head = region('PageLayout header (components/page-layout.tsx) with a date range picker in actions, as on Chanl’s Analytics page', pageHeader({ icon: 'chart-column', title: 'Overview', subtitle: 'Risk across every project the second line reviews.', badge: ver(2), actions: `<div class="flex items-center gap-2"><div style="width:180px">${select({ value: 'Last 13 weeks' })}</div>${button('outline', 'Committee pack', 'download')}</div>` }));
      if (st === 'loading') return stack(head, region('Skeleton rows while the analytics query runs (components/ui/skeleton.tsx)', `<div class="flex flex-col gap-4">${grid(...[1, 2, 3, 4].map(() => k.skeleton('100%', 120)))}${k.skeleton('100%', 300)}</div>`));
      if (st === 'empty') return stack(head, region('Empty state inside the business-line DataTable; no charts are drawn from zero data', tableView(linesTable, 'empty')));
      if (st === 'error') return stack(head, region('Alert (components/ui/alert.tsx): a failed query shows no numbers, never sample figures', alert({ icon: 'circle-alert', title: 'Risk analytics couldn’t be loaded', body: 'The numbers are unknown until the query succeeds. Nothing has changed in the register.' }) + `<div class="pt-3">${button('outline', 'Try again')}</div>`));
      return stack(
        head,
        region('Hero widgets, as AnalyticsHeroWidgets on Chanl: Card + ChartContainer (components/ui/chart.tsx) area and pie charts',
          `<div class="grid gap-4" style="grid-template-columns:repeat(auto-fit,minmax(280px,1fr))">${pcard('Open risks, 13 weeks', `<div class="flex items-baseline gap-2"><span class="text-3xl font-semibold tabular-nums">412</span><span class="text-sm" style="color:var(--chart-2)">↓ 18 since October</span></div>${spark(OPEN_TOTAL)}`)}${pcard('Residual risk mix', `<div class="flex items-center gap-5">${donut([['High', 58, 'var(--destructive)'], ['Medium', 171, '#f5b544'], ['Low', 183, 'var(--chart-2)']])}${legend([['High', 58, 'var(--destructive)'], ['Medium', 171, '#f5b544'], ['Low', 183, 'var(--chart-2)']])}</div>`)}${pcard('Where risks come from', `<div class="flex items-center gap-5">${donut([['Internal', 341, 'var(--chart-1)'], ['Third party', 71, 'var(--chart-4)']])}${legend([['Internal', 341, 'var(--chart-1)'], ['Third party', 71, 'var(--chart-4)']])}</div>`)}</div>`),
        region('Summary cards, as AnalyticsSummaryCards on Chanl: clicking one sets the metric the trend below plots',
          `<div class="grid gap-4" style="grid-template-columns:repeat(auto-fit,minmax(170px,1fr))">${kpi('Open risks', '412', '↓ 18 vs last quarter', 'good', true)}${kpi('Above appetite', '19', '↑ 2 vs last quarter', 'bad')}${kpi('Projects in review', '64', '27 use AI', 'flat')}${kpi('Days to sign-off', '9', 'median, was 31', 'good')}${kpi('Mitigations overdue', '5', 'across 3 projects', 'bad')}${kpi('Open questions', '38', '11 older than 7 days', 'flat')}</div>`),
        region('Trend chart, as TemporalChart on Chanl: ChartContainer bar chart of the selected metric by week, with a legend',
          pcard('Risks opened and closed each week', `<div class="flex gap-5 pb-2 text-sm">${['Opened', 'Closed'].map((l, i) => `<span class="flex items-center gap-2"><span style="width:10px;height:10px;border-radius:3px;background:var(--chart-${i + 1})"></span>${l}</span>`).join('')}<span class="text-muted-foreground">Closed passed opened in mid-October and has stayed above it.</span></div>${trend()}`)),
        split(
          region('Card holding a DataTable, as the agent leaderboard on Chanl: one row per business line; a row opens Projects filtered to it', pcard('By business line', tableView(linesTable, 'list'))),
          region('Card with stacked bars (ChartContainer horizontal bar chart): residual risk per L2 category', pcard('Residual risk by category', hbars([['Data and privacy', 21, 38, 24], ['Process and execution', 9, 44, 37], ['Third party', 14, 31, 26], ['Model', 8, 27, 22], ['Technology and cyber', 4, 19, 41], ['Conduct and fair treatment', 2, 12, 33]]) + `<div class="flex gap-4 pt-4 text-sm">${[['High', 'var(--destructive)'], ['Medium', '#f5b544'], ['Low', 'var(--chart-2)']].map(([l, col]) => `<span class="flex items-center gap-2"><span style="width:10px;height:10px;border-radius:3px;background:${col}"></span>${l}</span>`).join('')}</div>`)),
        ),
        split(
          region('Card with an action list, as ActionItemsWidget on Chanl: items that need a second-line decision this week', pcard('Needs attention', `<div class="flex flex-col gap-4">${ATTENTION.map(([ic, t, d, o]) => `<div class="flex items-start gap-3">${t.startsWith('Mitigation') || t.startsWith('Above') ? bad('') : warn('')}<div class="min-w-0 flex-1"><div class="text-sm font-medium">${t}</div>${small(d)}</div>${avatarName(o)}</div>`).join('')}</div>`)),
          heat,
        ),
      );
    },
  });

  // =====================================================================================================
  // 1. All projects › Projects
  // =====================================================================================================
  const PROJECTS = [
    ['Helix virtual assistant', 'Consumer digital', true, '14 of 26', 'In review', 'High', 'Internal 16 · third party 4'],
    ['AML alert triage copilot', 'Financial crimes', true, '6 of 24', 'Drafting', 'High', 'Internal 11 · third party 2'],
    ['Commercial credit memo drafter', 'Commercial', true, '2 of 22', 'Scoping', 'High', 'Internal 7 · third party 0'],
    ['Mobile cheque deposit limit change', 'Payments', false, '9 of 14', 'Evidence gaps', 'Medium', 'Internal 6 · third party 0'],
    ['Card dispute summarizer', 'Cards', true, '22 of 22', 'Approved', 'Medium', 'Internal 9 · third party 1'],
    ['Branch appointment scheduler', 'Retail banking', false, '15 of 16', 'Mitigation overdue', 'Low', 'Internal 4 · third party 2'],
    ['Online account opening redesign', 'Consumer digital', false, '17 of 17', 'Approved', 'Low', 'Internal 5 · third party 1'],
  ];
  const statusOf = (s) => (s === 'Approved' ? ok(s) : /overdue|gaps/.test(s) ? bad(s) : warn(s));
  const projectsTable = {
    columns: ['Project', 'Documents approved', 'Status', 'Risks', 'Residual'],
    rows: PROJECTS.map(([n, bl, ai, d, s, r, mix]) => [
      `<a ${to('overview', { state: null })} class="block min-w-0">${titleCell({ title: n, subtitle: bl, badges: ai ? [badge('info', 'AI')] : [] })}</a>`,
      d, statusOf(s), muted(mix), level(r),
    ]),
    empty: { icon: 'folder-plus', title: 'No projects yet', body: 'Add a project to start its documents. The intake decides which assessments it needs.', action: button('primary', 'New project', 'plus') },
    error: errorState('projects'),
    noMatch: { title: 'No projects match', body: 'No project name contains “helios”. Clear the search or a filter.', action: button('outline', 'Clear filters') },
    loading: [240, 90, 120, 160, 60],
  };
  const projects = k.screen({
    id: 'projects',
    title: 'All projects',
    ...shellFor('all', ['Risk', 'All projects'], '/risk/projects'),
    states: [['list', 'List'], ['loading', 'Loading'], ['empty', 'Empty'], ['error', 'Error'], ['nomatch', 'No match']],
    body: (st) =>
      stack(
        region('PageLayout header (components/page-layout.tsx)', pageHeader({ icon: 'layout-grid', title: 'Projects', subtitle: 'Every project the second line reviews, AI or not. Open one to see its risks and documents.', badge: ver(2), actions: row(button('outline', 'Committee pack', 'download'), button('primary', 'New project', 'plus')) })),
        (
          region('DataTable toolbar with search and faceted filters (components/shared/data-table)', toolbar({ search: 'Search projects…', query: st === 'nomatch' ? 'helios' : '', filters: [facet('Uses AI'), facet('Residual'), facet('Business line')], right: muted('Highest residual first') })) +
            region('DataTable (components/shared/data-table); a row opens the project and moves the switcher to it', tableView(projectsTable, ['loading', 'empty', 'error', 'nomatch'].includes(st) ? st : 'list'))
        ),
      ),
  });

  // =====================================================================================================
  // 2. Risks: the same register in both scopes
  // =====================================================================================================
  const REG = [
    ['Helix', 'Transcripts kept past the records schedule', 'No retention rule for chat transcripts at the vendor', 'Data and privacy', 'Internal', 'High', 'High', '0 of 2', 'Ana Ruiz', 'PIA Q4.2'],
    ['Helix', 'Vendor changes its model provider unannounced', 'Answers could change without our re-test', 'Third party', 'Third party', 'High', 'High', '0 of 1', 'Kofi Mensah', 'TPRA Q3.2'],
    ['Helix', 'Wrong reason given for a card decline', 'The intent model misreads the request; customers call back', 'Model', 'Internal', 'High', 'Medium', '2 of 3', 'Dana Whitfield', 'MRA Q4.1'],
    ['Helix', 'Prompt change reaches customers untested', 'Flow and prompt edits skip the release checks', 'Technology and cyber', 'Internal', 'Medium', 'Medium', '1 of 2', 'Ana Ruiz', 'Change risk'],
    ['Helix', 'Customers in hardship not offered a person', 'No signal for vulnerability in the flows', 'Conduct and fair treatment', 'Internal', 'Medium', 'Medium', '1 of 2', 'Dana Whitfield', 'Conduct review'],
    ['Helix', 'Vendor outage stops self-service', 'Calls rise when Sierra is down', 'Third party', 'Third party', 'High', 'Medium', '2 of 3', 'Kofi Mensah', 'TPRA Q2.1'],
    ['Helix', 'Handoff loses the conversation', 'Customers repeat their details to an agent', 'Process and execution', 'Internal', 'Medium', 'Low', '2 of 2', 'Dana Whitfield', 'CRA C20'],
    ['AML copilot', 'Alerts closed in bulk without review', 'Suggested closures accepted without an analyst reading them', 'Process and execution', 'Internal', 'High', 'High', '0 of 2', 'Lena Park', 'CRA C12'],
    ['Cheque deposit limit', 'More room for deposit fraud', 'Higher limit before holds apply', 'Fraud', 'Internal', 'High', 'Medium', '1 of 2', 'Omar Haddad', 'Fraud risk'],
    ['Branch scheduler', 'Booking page fails screen readers', 'Time slots cannot be picked by keyboard', 'Conduct and fair treatment', 'Internal', 'Medium', 'Medium', '0 of 1', 'Sam Ortiz', 'Accessibility'],
  ];
  const regTable = (scope, filter) => {
    const rows = REG.filter((r) => (scope === 'all' || r[0] === 'Helix') && (!filter || r[4] === filter));
    return {
      columns: [...(scope === 'all' ? ['Project'] : []), 'Risk', 'Category', 'Residual', 'Controls tested', 'Owner'],
      rows: rows.map(([p, n, d, c, kd, i, r, ct, o, src]) => [
        ...(scope === 'all' ? [`<a ${to('overview', { state: null })}>${link(p)}</a>`] : []),
        titleCell({ title: n, subtitle: d, badges: kd === 'Third party' ? [kind(kd)] : [] }),
        titleCell({ title: c, subtitle: src }), level(r), ct === '0 of 1' || ct === '0 of 2' ? bad(ct) : muted(ct), avatarName(o),
      ]),
      wrapCells: true,
      empty: { icon: 'shield-check', title: 'No open risks', body: 'Risks appear here as documents are drafted. Accepted and closed risks are under the Closed view.' },
      error: errorState('risks'),
      noMatch: { title: 'No risks match', body: 'No risk mentions “cookie”. Clear the search or a filter.', action: button('outline', 'Clear filters') },
      loading: [...(scope === 'all' ? [90] : []), 300, 150, 70, 80, 120],
    };
  };
  const riskBody = (scope) => (st) => {
    const filter = st === 'internal' ? 'Internal' : st === 'third' ? 'Third party' : null;
    const counts = scope === 'all' ? [412, 341, 71] : [20, 16, 4];
    const view = ['loading', 'empty', 'error', 'nomatch'].includes(st) ? st : 'list';
    return stack(
      region('PageLayout header (components/page-layout.tsx)', pageHeader({ icon: 'triangle-alert', title: scope === 'all' ? 'Risk register' : 'Risks', subtitle: scope === 'all' ? 'Every open risk in every project, internal and third party, from approved and in-review documents.' : 'Every risk found in Helix’s documents, internal and third party, in one list.', badge: ver(scope === 'all' ? 2 : 1), actions: button('outline', 'Export to Excel', 'download') })),
      region('ViewTabs (components/shared/view-tabs.tsx): preset views with counts', viewTabs({ items: [['All', counts[0]], ['Internal', counts[1]], ['Third party', counts[2]], ['Above appetite', scope === 'all' ? 19 : 2]], active: filter === 'Internal' ? 1 : filter ? 2 : 0, saved: scope === 'all' ? ['My projects'] : [] })),
      region('DataTable toolbar with search and faceted filters', toolbar({ search: 'Search risks…', query: st === 'nomatch' ? 'cookie' : '', filters: [facet('Category'), facet('Residual'), ...(scope === 'all' ? [facet('Business line')] : []), facet('Owner')], right: muted('Highest residual first') })),
      region('DataTable (components/shared/data-table); a row opens the risk with its evidence and mitigation tests', tableView(regTable(scope, filter), view)),
    );
  };
  const regStates = [['list', 'All'], ['internal', 'Internal'], ['third', 'Third party'], ['loading', 'Loading'], ['empty', 'Empty'], ['error', 'Error'], ['nomatch', 'No match']];
  const register = k.screen({ id: 'register', title: 'Risk register', ...shellFor('all', ['Risk', 'All projects', 'Risk register'], '/risk/register'), states: regStates, body: riskBody('all') });
  const risks = k.screen({ id: 'risks', title: 'Helix · Risks', ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Risks'], '/risk/helix/risks'), states: regStates, body: riskBody('helix') });

  // =====================================================================================================
  // 3. Helix › Overview
  // =====================================================================================================
  const projectHeader = (sub = 'Consumer digital · Owner: Dana Whitfield · Release v2.0 in review', actions) =>
    region('PageLayout header (components/page-layout.tsx) with the project’s AI badge', pageHeader({ icon: 'folder', title: 'Helix virtual assistant', subtitle: sub, badge: badge('info', 'AI'), actions: actions ?? row(button('outline', 'Committee pack', 'download'), button('primary', 'Ask the project', 'message-square')) }));
  const CATS = [
    ['Process and execution', 'Internal', 4, 'Medium', 'CRA, BIA'],
    ['Data and privacy', 'Internal', 3, 'High', 'PIA, DIA, records retention'],
    ['Model', 'Internal', 3, 'Medium', 'MRA, AIA'],
    ['Technology and cyber', 'Internal', 3, 'Medium', 'TRA, threat model'],
    ['Conduct and fair treatment', 'Internal', 2, 'Medium', 'Conduct review, AIA'],
    ['Fraud', 'Internal', 1, 'Low', 'Fraud risk assessment'],
    ['Third party', 'Third party', 4, 'High', 'TPRA, cloud risk'],
  ];
  const catsTable = {
    columns: ['Category', 'Kind', 'Risks', 'Highest residual'],
    rows: CATS.map(([c, kd, n, r, d]) => [`<a ${to('risks', { state: kd === 'Internal' ? 'internal' : 'third' })}>${titleCell({ title: c, subtitle: d })}</a>`, kind(kd), `<span class="tabular-nums">${n}</span>`, level(r)]),
    empty: { icon: 'shield-check', title: 'No risks yet', body: 'Risks appear as the documents are drafted.' },
    error: errorState('the risk profile'),
    loading: [200, 90, 40, 80],
  };
  const DOC_PROGRESS = [['Every project', '9 of 13'], ['Personal data', '1 of 4'], ['Vendor and cloud', '2 of 3'], ['AI and models', '2 of 6']];
  const FEED = [
    ['AR', 'Ana Ruiz', 'confirmed Sierra is the provider. CRA C23 updated.', '13 Nov · Teams'],
    ['PS', 'Priya Sharma', 'asked for an outage drill as a mitigation.', '21 Nov · Ops AI'],
    ['KM', 'Kofi Mensah', 'will send Sierra’s model provider list by Thursday.', '28 Nov · Teams'],
  ];
  const overviewBody = (st) =>
      stack(
        projectHeader(),
        region('StatCard grid (components/shared/stat-card.tsx)', grid(stat('Residual risk', bad('High'), '2 risks above appetite'), stat('Risks', '20', '16 internal · 4 third party'), stat('Documents approved', '14 of 26', '4 in review · 5 drafting'), stat('Open questions', '6', '3 waiting on the project team'))),
        split(
          region('Card holding a DataTable (components/shared/data-table): risks by L2 category; a row opens Risks filtered to it', pcard('Risk profile by category', `${small('L2 risk taxonomy 2026 · residual after tested controls')}<div class="pt-3">${tableView(catsTable, st === 'default' ? 'list' : st)}</div>`)),
          region('Card with KeyValue rows (components/shared/key-value.tsx): documents by trigger, linking to Documents', pcard('Documents', DOC_PROGRESS.map(([g, v]) => keyValue(`<a ${to('documents', { state: null })}>${link(g)}</a>`, `<span class="tabular-nums">${v}</span>`)).join(''))) +
            region('Card with an activity list (components/shared/activity-feed.tsx); a Teams reply carries its channel', pcard('Latest from the team', `<div class="flex flex-col gap-3">${FEED.map(([a, n, t, w]) => `<div class="flex gap-2">${avatar({ text: a })}<div class="min-w-0"><div class="text-sm"><b class="font-medium">${n}</b> ${t}</div>${small(w)}</div></div>`).join('')}</div>`)),
        ),
      );
  const overview = k.screen({
    id: 'overview',
    title: 'Helix · Overview',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Overview'], '/risk/helix'),
    states: [['default', 'Default'], ['loading', 'Loading'], ['empty', 'New project'], ['error', 'Error']],
    body: overviewBody,
  });

  // =====================================================================================================
  // 4. Helix › Documents: every assessment the project needs, by what triggers it
  // =====================================================================================================
  const DOCS = [
    ['Every project', 'CRA · Control risk assessment', 'Operational Risk', 31, 38, 'In review'],
    ['Every project', 'BIA · Business impact analysis', 'Business continuity', 22, 22, 'Approved'],
    ['Every project', 'TRA · Technology risk assessment', 'Technology risk', 24, 30, 'In review'],
    ['Every project', 'Threat model', 'Security architecture', 18, 18, 'Approved'],
    ['Every project', 'Security architecture review', 'Enterprise architecture', 26, 26, 'Approved'],
    ['Every project', 'Data classification', 'Data office', 12, 12, 'Approved'],
    ['Every project', 'Regulatory compliance assessment', 'Compliance', 20, 20, 'Approved'],
    ['Every project', 'Conduct and fair treatment review', 'Compliance', 11, 16, 'Drafting'],
    ['Every project', 'Accessibility assessment', 'Digital accessibility', 14, 14, 'Approved'],
    ['Every project', 'Fraud risk assessment', 'Fraud risk', 15, 15, 'Approved'],
    ['Every project', 'AML new technology assessment', 'AML compliance', 12, 12, 'Approved'],
    ['Every project', 'Change and release risk', 'IT change management', 10, 10, 'Approved'],
    ['Every project', 'PIR · Post-implementation review', 'Project team', 0, 9, 'After go-live'],
    ['Personal data', 'PIA · Privacy impact assessment', 'Privacy office', 26, 34, 'In review'],
    ['Personal data', 'DIA · Data impact assessment', 'Data office', 15, 24, 'Drafting'],
    ['Personal data', 'Records retention review', 'Records management', 5, 8, 'Evidence gap'],
    ['Personal data', 'Cross-border data transfer', 'Privacy office', 6, 6, 'Approved'],
    ['Vendor and cloud', 'TPRA · Third party risk assessment', 'Third party risk', 24, 31, 'In review'],
    ['Vendor and cloud', 'Cloud risk assessment', 'Technology risk', 19, 19, 'Approved'],
    ['Vendor and cloud', 'Legal and contract review', 'Legal', 11, 11, 'Approved'],
    ['AI and models', 'MRA · Model risk assessment', 'Model risk management', 14, 26, 'Drafting'],
    ['AI and models', 'AIA · AI impact assessment', 'AI risk', 9, 14, 'Drafting'],
    ['AI and models', 'Model validation', 'Model validation', 0, 20, 'Not started'],
    ['AI and models', 'Bias and fairness testing', 'AI risk', 6, 12, 'Drafting'],
    ['AI and models', 'Model monitoring plan', 'Model owner', 10, 10, 'Approved'],
    ['AI and models', 'GenAI acceptable use check', 'AI risk', 8, 8, 'Approved'],
  ];
  const docStatus = (s) => (s === 'Approved' ? ok(s) : s === 'Evidence gap' ? bad(s) : s === 'Not started' || s === 'After go-live' ? muted(s) : warn(s));
  const GROUPS = ['All', 'Every project', 'Personal data', 'Vendor and cloud', 'AI and models'];
  const docsTable = (g) => ({
    columns: ['Document', 'Owner', 'Answered', 'Status'],
    rows: DOCS.filter((d) => g === 'All' || d[0] === g).map(([grp, n, o, a, q, s]) => [
      n.startsWith('CRA') ? `<a ${to('overview', { state: null })} class="block min-w-0">${titleCell({ title: n, subtitle: grp })}</a>` : titleCell({ title: n, subtitle: grp }),
      muted(o), `<span class="tabular-nums">${a} of ${q}</span>`, docStatus(s),
    ]),
    empty: { icon: 'files', title: 'No documents yet', body: 'Answer the intake and Ops AI lists every assessment this project needs.', action: button('primary', 'Start intake', 'list-checks') },
    error: errorState('documents'),
    noMatch: { title: 'No documents match', body: 'No document name contains “SOX”. Clear the search.', action: button('outline', 'Clear search') },
    loading: [280, 150, 70, 90],
  });
  const documents = k.screen({
    id: 'documents',
    title: 'Helix · Documents',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Documents'], '/risk/helix/documents'),
    states: [['all', 'All'], ['ai', 'AI and models'], ['facts', 'Shared facts open'], ['loading', 'Loading'], ['empty', 'Empty'], ['error', 'Error'], ['nomatch', 'No match']],
    body: (st) => {
      const g = st === 'ai' ? 'AI and models' : 'All';
      const counts = GROUPS.map((x) => [x, x === 'All' ? DOCS.length : DOCS.filter((d) => d[0] === x).length]);
      const body = stack(
        projectHeader(undefined, row(button('outline', 'Add document', 'plus'), button('primary', 'Export all', 'download'))),
        region('Alert (components/ui/alert.tsx) with a link to the shared facts', alert({ icon: 'sparkles', title: '41 shared facts answer 412 of 498 questions across 26 documents', body: `Owner, data used, vendor, hosting, users, criticality and model use are confirmed once by the project team, then reused wherever a document asks. <a ${to('documents', { state: 'facts' })}>${link('See shared facts')}</a>` })),
        region('ViewTabs (components/shared/view-tabs.tsx): documents grouped by what triggers them', viewTabs({ items: counts, active: g === 'All' ? 0 : 4 })),
        region('DataTable toolbar', toolbar({ search: 'Search documents…', query: st === 'nomatch' ? 'SOX' : '', filters: [facet('Status'), facet('Owner')], right: muted('14 of 26 approved') })),
        region('DataTable (components/shared/data-table); the CRA row opens the three-pane drafting page', tableView(docsTable(g), ['loading', 'empty', 'error', 'nomatch'].includes(st) ? st : 'list')),
      );
      if (st !== 'facts') return body;
      return {
        body,
        sheet: true,
        overlay: sheet({
          title: 'Shared facts', badge: badge('secondary', '41'), subtitle: 'Confirmed once by the project team, reused in every document that asks.', width: 520,
          body: [['Accountable owner', 'Dana Whitfield, Consumer digital', 'Used in 26 documents'], ['Personal information', 'Yes: name, card status, chat transcripts', 'Used in 9 documents'], ['Third parties', 'Sierra (platform), its model providers', 'Used in 7 documents'], ['Hosting', 'Vendor cloud, Canada Central', 'Used in 6 documents'], ['Users', 'Retail customers, about 2.1 million a year', 'Used in 11 documents'], ['Critical operation', 'Card servicing', 'Used in 5 documents'], ['Uses a model', 'Yes, to answer and route', 'Used in 8 documents']].map(([l, v, u]) => keyValue(l, `<span class="text-sm">${v}</span>${small(`${u} · confirmed by Dana Whitfield`)}`)).join(''),
          footer: row(button('outline', 'Ask the owner to reconfirm'), button('primary', 'Done')),
        }),
      };
    },
  });

  // =====================================================================================================
  // 5. Helix › Questions: gaps sent to the project team, answered here or in Teams
  // =====================================================================================================
  const QS = [
    ['CRA C23', 'Is Sierra the provider?', 'Architecture design says no third party; the SOW names Sierra', 'Ana Ruiz', 'Teams', 'Answered'],
    ['TPRA Q3.2', 'Which model providers does Sierra use?', 'Needed for fourth-party risk', 'Kofi Mensah', 'Teams', 'Due Thu'],
    ['PIA Q4.2', 'How long does the vendor keep transcripts?', 'Nothing in the project answers this', 'Kofi Mensah', 'Ops AI', 'Open'],
    ['MRA Q4.1', 'Where are the decline-intent test results?', 'Test plan found, results not uploaded', 'Dana Whitfield', 'Ops AI', 'Open'],
    ['Conduct C4', 'How does Helix spot customers in hardship?', 'Second-line question to the product owner', 'Dana Whitfield', 'Teams', 'Open'],
  ];
  const qTable = {
    columns: ['Question', 'Asked of', 'Where', 'Status'],
    rows: QS.map(([ref, q, why, who, ch, s]) => [`<a ${to('questions', { state: 'thread' })} class="block min-w-0">${titleCell({ title: q, subtitle: `${ref} · ${why}` })}</a>`, avatarName(who), ch === 'Teams' ? badge('info', 'Microsoft Teams') : badge('outline', 'Ops AI'), s === 'Answered' ? ok(s) : s === 'Open' ? warn(s) : muted(s)]),
    empty: { icon: 'messages-square', title: 'No open questions', body: 'When a document has a gap or a conflict, Ops AI asks the person who owns the answer and lists it here.' },
    error: errorState('questions'),
    noMatch: { title: 'No questions match', body: 'No question mentions “SLA”. Clear the search.', action: button('outline', 'Clear search') },
    loading: [300, 120, 100, 70],
  };
  const msg = (who, ch, text, when) => `<div class="flex gap-2">${avatar({ text: who.split(' ').map((w) => w[0]).join('') })}<div class="min-w-0"><div class="text-sm"><b class="font-medium">${who}</b> ${ch ? badge('info', 'from Teams') : ''} <span class="text-xs text-muted-foreground">${when}</span></div><div class="text-sm">${text}</div></div></div>`;
  const questions = k.screen({
    id: 'questions',
    title: 'Helix · Questions',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Questions'], '/risk/helix/questions'),
    states: [['list', 'Open'], ['thread', 'Thread open'], ['loading', 'Loading'], ['empty', 'Empty'], ['error', 'Error'], ['nomatch', 'No match']],
    body: (st) => {
      const body = stack(
        projectHeader(undefined, button('primary', 'Ask the project team', 'plus')),
        region('Alert (components/ui/alert.tsx): the project’s Teams channel is connected', alert({ icon: 'messages-square', title: 'Connected to Microsoft Teams · #helix-risk', body: 'Questions post to the channel. A reply in Teams comes back here, is saved as evidence and updates the draft it answers.' })),
        region('ViewTabs (components/shared/view-tabs.tsx)', viewTabs({ items: [['Open', 4], ['Answered', 23], ['Asked by me', 6]], active: 0 })),
        region('DataTable toolbar', toolbar({ search: 'Search questions…', query: st === 'nomatch' ? 'SLA' : '', filters: [facet('Document'), facet('Asked of')] })),
        region('DataTable (components/shared/data-table); a row opens the thread in a sheet', tableView(qTable, ['loading', 'empty', 'error', 'nomatch'].includes(st) ? st : 'list')),
      );
      if (st !== 'thread') return body;
      return {
        body,
        sheet: true,
        overlay: sheet({
          title: 'Is Sierra the provider?', badge: ok('Answered'), subtitle: 'CRA C23 · Third party risk · asked of Ana Ruiz', width: 560,
          body: `<div class="flex flex-col gap-4">${msg('Ops AI', false, 'The architecture design v3 says no third party is involved. The Sierra statement of work names Sierra as the platform provider. Which is current?', '12 Nov 09:15')}${msg('Priya Sharma', false, 'Ana, this decides whether the CRA needs third-party controls.', '12 Nov 11:02')}${msg('Ana Ruiz', true, 'Sierra is the provider. The design doc is out of date; I’ll update it this week.', '13 Nov 10:20')}${alert({ icon: 'circle-check', title: 'Saved as evidence', body: 'CRA C23 draft updated and sent to Dana Whitfield to attest. Architecture design v3 flagged as out of date.' })}${textarea('', 2)}</div>`,
          footer: row(button('outline', 'Open CRA C23'), button('primary', 'Reply', 'send')),
        }),
      };
    },
  });

  // =====================================================================================================
  // 6. Helix › Evidence: where the project's knowledge comes from
  // =====================================================================================================
  const SOURCES = [
    ['Jira · USDVDOR', 'Epics, stories and acceptance tests', 612, 'Synced 10 min ago', 'Connected'],
    ['Confluence · Helix space', 'Designs, requirements, data flows', 241, 'Synced 1 h ago', 'Connected'],
    ['GitHub · helix-orchestrator', 'Config, retention settings, scan results', 96, 'Synced 3 h ago', 'Connected'],
    ['SharePoint · Helix project site', 'BIA, vendor contracts, sign-offs', 74, 'Synced yesterday', 'Connected'],
    ['Uploaded files', 'SOW, vendor security report', 24, 'Added 28 Nov', 'Connected'],
    ['Microsoft Teams · #helix-risk', 'Answers from the project team', 23, 'Live', 'Connected'],
  ];
  const srcTable = {
    columns: ['Source', 'Documents', 'Last sync', 'Status'],
    rows: SOURCES.map(([n, d, c, s, st2]) => [titleCell({ title: n, subtitle: d }), `<span class="tabular-nums">${c}</span>`, muted(s), ok(st2)]),
    empty: { icon: 'plug', title: 'No sources connected', body: 'Connect Jira, Confluence, GitHub or SharePoint, or upload files. Only this project’s spaces are read.', action: button('primary', 'Connect source', 'plus') },
    error: errorState('sources'),
    noMatch: { title: 'No sources match', body: 'No source named “Box”. Clear the search.', action: button('outline', 'Clear search') },
    loading: [240, 60, 100, 80],
  };
  const COVER = [['CRA', '71%'], ['TPRA', '64%'], ['PIA', '48%'], ['TRA', '58%'], ['MRA', '39%'], ['AIA', '55%']];
  const evidence = k.screen({
    id: 'evidence',
    title: 'Helix · Evidence',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Evidence'], '/risk/helix/evidence'),
    states: [['list', 'Sources'], ['loading', 'Loading'], ['empty', 'Empty'], ['error', 'Error'], ['nomatch', 'No match']],
    body: (st) =>
      stack(
        projectHeader(undefined, button('primary', 'Connect source', 'plus')),
        region('StatCard grid (components/shared/stat-card.tsx)', grid(stat('Documents indexed', '1,047', '877 usable as evidence'), stat('Passages cited', '1,904', 'Across 26 documents'), stat('Missing evidence', bad('2'), 'Each became a question'), stat('Out of date', warn('1'), 'Architecture design v3'))),
        split(
          region('DataTable toolbar', toolbar({ search: 'Search sources…', query: st === 'nomatch' ? 'Box' : '' })) + region('DataTable (components/shared/data-table) of connected sources, the same connectors Data Hub uses', tableView(srcTable, ['loading', 'empty', 'error', 'nomatch'].includes(st) ? st : 'list')),
          region('Card with KeyValue rows: share of each document’s questions backed by a citation', pcard('Evidence coverage', COVER.map(([d, v]) => keyValue(d, `<span class="tabular-nums">${v}</span>`)).join(''))),
        ),
      ),
  });

  // =====================================================================================================
  // Shared bits for the second half of the story
  // =====================================================================================================
  const TS = ['loading', 'empty', 'error', 'nomatch'];
  const tv = (spec, st, fallback = 'list') => tableView(spec, TS.includes(st) ? st : fallback);
  const cite = (t) => badge('outline', t);
  const pane = (title, inner, extra = '') => `<div class="rounded-lg border bg-card flex flex-col min-w-0" style="${extra}"><div class="px-4 py-3 border-b text-sm font-medium">${title}</div><div class="p-4 flex flex-col gap-3">${inner}</div></div>`;
  const tableStd = (what, icon2, emptyBody, loading) => ({
    empty: { icon: icon2, title: `No ${what} yet`, body: emptyBody },
    error: errorState(what),
    noMatch: { title: `No ${what} match`, body: 'Nothing matches the search. Clear it or a filter.', action: button('outline', 'Clear filters') },
    loading,
  });
  const STD_STATES = [['loading', 'Loading'], ['empty', 'Empty'], ['error', 'Error'], ['nomatch', 'No match']];

  // =====================================================================================================
  // 7. Helix › CRA drafting: questions, the draft with its sources, the evidence (state: rating)
  // =====================================================================================================
  const CRA_QS = [['C20', 'Handoff to an agent', 'Approved'], ['C21', 'Customer data access', 'Approved'], ['C22', 'Change control', 'In review'], ['C23', 'Third party risk', 'Drafting'], ['C24', 'Business continuity', 'Drafting'], ['C25', 'Complaints', 'Not started']];
  const DRAFT = [
    ['Risk of answers changing without our re-test', 'due to Sierra changing its model provider without notice', 'resulting in wrong answers to customers', ['SOW §7.2', 'Jira USDVDOR-388'], 'ok'],
    ['Risk of self-service stopping', 'due to a Sierra platform outage', 'resulting in a call spike at the contact centre', ['BIA p.4', 'Sierra SLA §3'], 'ok'],
    ['Risk of transcripts kept too long', 'due to no retention rule at the vendor', 'resulting in a records-schedule breach', ['Confluence: Data flows'], 'conflict'],
    ['Risk of the vendor reselling chat data', 'due to unclear data-use terms', 'resulting in a privacy breach', [], 'none'],
  ];
  const draftRisk = ([r, d, res, src, s], i) => `<div class="rounded-md border p-4 flex flex-col gap-2" style="${i === 0 ? 'box-shadow:0 0 0 2px var(--primary) inset' : ''}"><div class="text-sm"><b class="font-medium">${r}</b>, ${d}, ${res}.</div><div class="flex flex-wrap items-center gap-2">${src.length ? src.map(cite).join('') : bad('No supporting evidence')}${s === 'conflict' ? warn('Sources disagree') : ''}</div><div class="flex gap-2">${s === 'none' ? button('outline', 'Send as a question', 'send') : row(button('outline', 'Accept', 'check'), button('ghost', 'Rewrite'), button('ghost', 'Regenerate', 'refresh-cw'))}</div></div>`;
  const EVID = [['SOW §7.2', 'Sierra may change underlying model providers at its discretion with 30 days’ notice.', 'Uploaded · Sierra SOW'], ['Jira USDVDOR-388', 'Regression suite runs only on our releases, not on vendor changes.', 'Jira · 4 Oct'], ['BIA p.4', 'Self-service outage over 2 hours raises call volume about 40%.', 'SharePoint · BIA']];
  const RATE = [['Vendor change notice in contract', 'SOW §7.2 · 30 days', 'ok'], ['Regression run on vendor change', 'USDVDOR-388 · pipeline log', 'ok'], ['Outage drill with Sierra', 'No evidence found', 'none']];
  const draft = k.screen({
    id: 'draft',
    title: 'Helix · CRA drafting',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'CRA'], '/risk/helix/documents'),
    states: [['draft', 'Drafting C23'], ['rating', 'Rating'], ['loading', 'Loading'], ['empty', 'Empty'], ['error', 'Error'], ['nomatch', 'No match']],
    body: (st) => {
      const qTable = { columns: ['Question', ''], rows: CRA_QS.map(([id, q, s]) => [titleCell({ title: q, subtitle: id }), s === 'Approved' ? ok('') : s === 'Not started' ? muted('–') : warn('')]), ...tableStd('questions', 'list-checks', 'Questions appear once the assessment type is chosen.', [120, 70]) };
      const head = region('PageLayout header (components/page-layout.tsx) for one document', pageHeader({ icon: 'file-text', title: 'CRA · Control risk assessment', subtitle: 'Helix virtual assistant · 31 of 38 answered · drafted from 1,047 project documents', badge: warn('In review'), actions: row(button('outline', 'History', 'history'), button('primary', 'Send for review', 'send')) }));
      const left = region('Card with a compact DataTable (components/shared/data-table) of the document’s questions', pane('Questions', tv(qTable, st)));
      const mid = st === 'rating'
        ? region('Card: rating from the rubric, then each control checked against its objective; Badge and statusText for results', pane('C23 · Rating for the first risk', `<div class="text-sm">Risk of answers changing without our re-test</div><div class="grid gap-3" style="grid-template-columns:repeat(3,1fr)">${[['Likelihood', '3 · Possible'], ['Impact', '4 · Major'], ['Inherent', '12 · High']].map(([l, v]) => `<div class="rounded-md border p-3"><div class="text-sm text-muted-foreground">${l}</div><div class="text-lg font-semibold">${v}</div></div>`).join('')}</div>${small('Rubric: CRA scoring matrix 2026, row 3 × column 4.')}<div class="text-sm font-medium pt-2">Controls, tested against their objective</div>${RATE.map(([c, e, s]) => `<div class="flex items-center gap-3 rounded-md border p-3">${s === 'ok' ? ok('') : bad('')}<div class="flex-1 min-w-0"><div class="text-sm font-medium">${c}</div>${small(e)}</div>${s === 'ok' ? badge('success', 'Effective') : button('outline', 'Add as mitigation', 'plus')}</div>`).join('')}${alert({ icon: 'circle-check', title: 'Residual: Medium (8)', body: 'Two of three controls have evidence. The outage drill becomes a mitigation for Kofi Mensah, due 15 Jan.' })}`))
        : region('Card holding the draft risks, each in the house form with its citations; Badge (outline) per source', pane('C23 · Third party risk · draft', DRAFT.map(draftRisk).join('')));
      const right = region('Card with the cited passages (components/shared/key-value.tsx rows); clicking a citation scrolls here', pane('Evidence', EVID.map(([c, t, w]) => `<div class="flex flex-col gap-1">${cite(c)}<div class="text-sm">${t}</div>${small(w)}</div>`).join('')));
      return stack(head, `<div style="display:grid;grid-template-columns:230px minmax(0,1fr) 280px;gap:16px;align-items:start">${left}${mid}${right}</div>`);
    },
  });

  // =====================================================================================================
  // 8. All projects › Review queue: every row reviewed, riskiest and weakest-evidence first
  // =====================================================================================================
  const RQ = [
    ['Helix', 'Transcripts kept past the records schedule', 'PIA Q4.2', 'High', '1 source, conflicting', 'Priya Sharma', ''],
    ['AML copilot', 'Alerts closed in bulk without review', 'CRA C12', 'High', '2 sources', 'Priya Sharma', ''],
    ['Helix', 'Answers changing without our re-test', 'CRA C23', 'Medium', '3 sources', 'Priya Sharma', ''],
    ['Cheque deposit limit', 'More room for deposit fraud', 'Fraud Q2', 'Medium', '2 sources', 'Leo Brandt', ''],
    ['Helix', 'Handoff loses the conversation', 'CRA C20', 'Low', '4 sources', 'Leo Brandt', 'Random check'],
    ['Card dispute summarizer', 'Summary drops the dispute date', 'MRA Q2.3', 'Low', '5 sources', 'Leo Brandt', ''],
  ];
  const rqTable = { columns: ['Row', 'Residual', 'Evidence', 'Reviewer'], rows: RQ.map(([p, r, ref, lv, ev, who, tag]) => [titleCell({ title: r, subtitle: `${p} · ${ref}`, badges: tag ? [badge('info', tag)] : [] }), level(lv), /conflict/.test(ev) ? warn(ev) : muted(ev), avatarName(who)]), wrapCells: true, ...tableStd('rows to review', 'list-checks', 'Rows arrive here when an owner sends a document for review.', [300, 70, 120, 120]) };
  const reviews = k.screen({
    id: 'reviews',
    title: 'Review queue',
    ...shellFor('all', ['Risk', 'All projects', 'Review queue'], '/risk/reviews'),
    states: [['list', 'Queue'], ...STD_STATES],
    body: (st) => stack(
      region('PageLayout header', pageHeader({ icon: 'list-checks', title: 'Review queue', subtitle: 'Every drafted row is reviewed. Riskiest rows with the weakest evidence come first.', badge: ver(1), actions: button('primary', 'Start reviewing', 'play') })),
      region('StatCard grid', grid(stat('Waiting', '86', 'Across 9 documents'), stat('High residual', bad('7'), 'Reviewed first'), stat('Random checks', '1 in 10', 'Low-risk rows pulled up'), stat('Median time to review', '6 min', 'Per row this month'))),
      region('ViewTabs', viewTabs({ items: [['For me', 31], ['All', 86], ['Random checks', 8]], active: 0 })),
      region('DataTable toolbar', toolbar({ search: 'Search rows…', query: st === 'nomatch' ? 'cookie' : '', filters: [facet('Project'), facet('Document'), facet('Residual')], right: muted('Riskiest first') })),
      region('DataTable (components/shared/data-table); a row opens the drafting page at that question', tv(rqTable, st)),
    ),
  });

  // =====================================================================================================
  // 9. Helix › Releases: a new release reopens only the rows it touches
  // =====================================================================================================
  const REOPEN = [['TPRA Q3.2', 'Fourth parties: model providers', 'Model provider changed'], ['CRA C23', 'Third party risk', 'Model provider changed'], ['MRA Q4.1', 'Decline-intent accuracy', 'Model provider changed'], ['PIA Q2.4', 'Personal data used', 'Card history added'], ['DIA Q3.1', 'Data sources', 'Card history added']];
  const reTable = { columns: ['Row', 'Why it reopens'], rows: REOPEN.map(([ref, q, why]) => [titleCell({ title: q, subtitle: ref }), warn(why)]), ...tableStd('reopened rows', 'tag', 'Rows reopen here when a release changes what they depend on.', [260, 160]) };
  const releases = k.screen({
    id: 'releases',
    title: 'Helix · Releases',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Releases'], '/risk/helix/releases'),
    states: [['list', 'v2.0 changes'], ...STD_STATES],
    body: (st) => stack(
      projectHeader('Consumer digital · Owner: Dana Whitfield · Release v2.0 in review', button('primary', 'Confirm and reopen 5 rows', 'check')),
      region('Card with a timeline of releases (components/shared/activity-feed.tsx pattern); each approved release is a snapshot', pcard('Releases', `<div class="flex flex-col gap-3">${[['v2.0', 'In review', 'New model provider at Sierra; card history added to answers', warn('In review')], ['v1.1', 'Approved 2 Jul', 'Handoff wording; no risk change', ok('Approved')], ['v1.0', 'Approved 14 Mar', 'First release, full assessment pack', ok('Approved')]].map(([v, w, d, s]) => `<div class="flex items-start gap-3">${badge('secondary', v)}<div class="flex-1 min-w-0"><div class="text-sm font-medium">${d}</div>${small(w)}</div>${s}</div>`).join('')}</div>`)),
      split(
        region('Card holding a DataTable of the rows that depend on what changed', pcard('v2.0 reopens these rows', `${toolbar({ search: 'Search rows…', query: st === 'nomatch' ? 'cookie' : '' })}<div class="pt-3">${tv(reTable, st)}</div>`)),
        region('StatCard pair: what carries forward unchanged', `<div class="flex flex-col gap-4">${stat('Reopen', '5', 'The reviewer confirms the list first')}${stat('Carry forward', '96', 'Approved answers kept from v1.1')}${small('The full reassessment stays on its normal yearly cycle.')}</div>`),
      ),
    ),
  });

  // =====================================================================================================
  // 10. Helix › Overview with the committee pack open, and with Ask the project open
  // =====================================================================================================
  const pack = k.screen({
    id: 'pack',
    title: 'Helix · Committee pack',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Overview'], '/risk/helix'),
    states: [['open', 'Open'], ['loading', 'Loading'], ['empty', 'New project'], ['error', 'Error']],
    body: (st) => ({
      body: overviewBody(st === 'open' ? 'default' : st),
      sheet: true,
      overlay: sheet({
        title: 'Committee pack', badge: badge('secondary', 'Word'), subtitle: 'Built in the committee template, with sources and sign-offs in the appendix.', width: 540,
        body: `<div class="flex flex-col gap-4"><div style="width:100%">${select({ value: 'Operational Risk Committee template v4' })}</div>${[['Summary and residual risk', 'circle-check'], ['Risk register, 20 risks', 'circle-check'], ['Controls and test results', 'circle-check'], ['Open mitigations, 2', 'circle-check'], ['Sources for every row, 1,904 citations', 'circle-check'], ['Sign-offs and audit trail', 'circle-check']].map(([t]) => `<div class="flex items-center gap-2 text-sm">${ok('')}${t}</div>`).join('')}<div class="text-sm font-medium pt-2">Audit trail for CRA C23</div>${[['13 Nov', 'Ana Ruiz answered in Teams: Sierra is the provider'], ['14 Nov', 'Ops AI redrafted C23 with SOW §7.2'], ['18 Nov', 'Dana Whitfield attested the facts'], ['21 Nov', 'Priya Sharma recorded the second-line opinion']].map(([d, t]) => `<div class="flex gap-3 text-sm"><span class="text-muted-foreground tabular-nums" style="width:56px">${d}</span><span>${t}</span></div>`).join('')}</div>`,
        footer: row(button('outline', 'Preview'), button('primary', 'Download', 'download')),
      }),
    }),
  });
  const ask = k.screen({
    id: 'ask',
    title: 'Helix · Ask the project',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Overview'], '/risk/helix'),
    states: [['open', 'Open'], ['loading', 'Loading'], ['empty', 'New project'], ['error', 'Error']],
    body: (st) => ({
      body: overviewBody(st === 'open' ? 'default' : st),
      sheet: true,
      overlay: sheet({
        title: 'Ask the project', badge: badge('outline', 'Reads Helix only'), subtitle: 'Answers come from Helix’s documents. It never writes into an assessment.', width: 560,
        body: `<div class="flex flex-col gap-4">${msg('Priya Sharma', false, 'Who can change Helix’s prompts in production?', '10:02')}${msg('Ops AI', false, `Only the Helix release pipeline. Prompt edits need a merged change and the release checks before they ship. ${cite('Jira USDVDOR-412')} ${cite('Jira USDVDOR-388')} ${cite('Confluence: Release process')}`, '10:02')}${msg('Priya Sharma', false, 'How long does Sierra keep chat transcripts?', '10:04')}${alert({ icon: 'circle-alert', title: 'Not answered in Helix’s documents', body: 'Nothing in the 1,047 documents states a retention period at Sierra. Ask Kofi Mensah, the vendor manager?' })}${row(button('outline', 'Ask Kofi Mensah', 'send'))}${textarea('', 2)}</div>`,
        footer: row(button('primary', 'Send', 'send')),
      }),
    }),
  });

  // =====================================================================================================
  // 11. All projects › AI inventory: our models and the AI inside vendor products
  // =====================================================================================================
  const INV = [
    ['Salesforce Service Cloud', 'Einstein reply drafting', 'Vendor feature', 'Turned on 26 Nov', 'TPRA reopened'],
    ['Helix virtual assistant', 'Sierra agent platform', 'Our agent', 'In production', 'In review'],
    ['AML alert triage copilot', 'In-house model', 'Our model', 'Pilot', 'Drafting'],
    ['Microsoft 365', 'Copilot in Outlook', 'Vendor feature', 'On since March', 'Approved'],
    ['Card dispute summarizer', 'Azure OpenAI', 'Our agent', 'In production', 'Approved'],
    ['Zendesk', 'Ticket summaries', 'Vendor feature', 'Off', 'Not needed'],
  ];
  const invTable = { columns: ['System', 'Kind', 'State', 'Assessment'], rows: INV.map(([n, d, kd, s, a]) => [titleCell({ title: n, subtitle: d }), kd === 'Vendor feature' ? badge('info', kd) : badge('outline', kd), /Turned on/.test(s) ? warn(s) : muted(s), a === 'Approved' ? ok(a) : /reopened/.test(a) ? bad(a) : a === 'Not needed' ? muted(a) : warn(a)]), ...tableStd('AI systems', 'bot', 'Systems appear as projects declare models and vendors report AI features.', [240, 110, 120, 110]) };
  const inventory = k.screen({
    id: 'inventory',
    title: 'AI inventory',
    ...shellFor('all', ['Risk', 'All projects', 'AI inventory'], '/risk/inventory'),
    states: [['list', 'List'], ...STD_STATES],
    body: (st) => stack(
      region('PageLayout header', pageHeader({ icon: 'bot', title: 'AI inventory', subtitle: 'Our own agents and models, and the AI features inside vendor products.', badge: ver(1), actions: button('outline', 'Export', 'download') })),
      region('Alert (components/ui/alert.tsx): a vendor change reopens the approved assessment', alert({ icon: 'circle-alert', title: 'Salesforce turned on AI reply drafting', body: 'The approved TPRA didn’t cover it. 4 rows were reopened and sent to Kofi Mensah, the vendor manager.', variant: 'warning' })),
      region('DataTable toolbar', toolbar({ search: 'Search systems…', query: st === 'nomatch' ? 'cookie' : '', filters: [facet('Kind'), facet('Assessment')] })),
      region('DataTable (components/shared/data-table)', tv(invTable, st)),
    ),
  });

  // =====================================================================================================
  // 12. Standards › Risk knowledge hub: ask the policies, get the clause back
  // =====================================================================================================
  const HUB = [['Bank policies', 38, 'Authoritative'], ['L2 risk taxonomy 2026', 1, 'Authoritative'], ['OSFI E-23 and B-10', 2, 'Regulation'], ['Approved assessments', 412, 'Reference'], ['Committee minutes', 64, 'Reference']];
  const hubTable = { columns: ['Source', 'Items', 'Weight'], rows: HUB.map(([n, c, w]) => [titleCell({ title: n }), `<span class="tabular-nums">${c}</span>`, w === 'Authoritative' ? badge('success', w) : badge('outline', w)]), ...tableStd('sources', 'library', 'Add policies and the taxonomy to answer from them.', [200, 60, 110]) };
  const hub = k.screen({
    id: 'hub',
    title: 'Risk knowledge hub',
    ...shellFor('all', ['Risk', 'Standards', 'Risk knowledge hub'], '/risk/hub'),
    states: [['answer', 'Answer'], ...STD_STATES],
    body: (st) => stack(
      region('PageLayout header', pageHeader({ icon: 'library', title: 'Risk knowledge hub', subtitle: 'Ask our policies in plain words. Every line of the answer cites its clause.', badge: ver(1) })),
      split(
        region('Card with a question field and a cited answer; Badge (outline) per citation', pcard('Ask', `<div class="flex flex-col gap-4">${textarea('Does a vendor that adds generative AI need a new third-party assessment?', 2)}<div class="rounded-md border p-4 flex flex-col gap-3"><div class="text-sm">Yes. A material change to a vendor’s service, including adding AI that touches our data, triggers a reassessment of the TPRA. ${cite('Third-party policy v7 §4.3, p.12')}</div><div class="text-sm">The reassessment covers only the changed service, unless the vendor’s tier changes. ${cite('Third-party standard §2.1, p.5')}</div><div class="text-sm">If the AI makes or supports customer decisions, a model risk assessment is also needed. ${cite('Model risk policy §3.2, p.8')} ${cite('OSFI E-23 §2')}</div></div></div>`)),
        region('Card holding a DataTable of sources; policies and the taxonomy are authoritative', pcard('Sources', `${toolbar({ search: 'Search sources…', query: st === 'nomatch' ? 'cookie' : '' })}<div class="pt-3">${tv(hubTable, st)}</div>`)),
      ),
    ),
  });

  // =====================================================================================================
  // 13. Standards › Policies and rule sets: clauses, change review, exceptions, appetite
  // =====================================================================================================
  const POL = [['Third-party risk policy', 'v7 · changed 25 Nov', '42 clauses', '88%', 'Review change'], ['Model risk policy', 'v4', '31 clauses', '74%', ''], ['Privacy policy', 'v9', '27 clauses', '91%', ''], ['Records retention standard', 'v3', '18 clauses', '67%', ''], ['GenAI acceptable use', 'v2', '14 clauses', '93%', '']];
  const polTable = { columns: ['Policy', 'Clauses', 'Covered by rules', 'Status'], rows: POL.map(([n, v, c, cov, s]) => [titleCell({ title: n, subtitle: v }), muted(c), `<span class="tabular-nums">${cov}</span>`, s ? warn(s) : ok('Current')]), ...tableStd('policies', 'gavel', 'Upload a policy. Ops AI splits it into clauses and drafts rules for review.', [220, 90, 90, 110]) };
  const AFFECTED = [['Helix virtual assistant', 'TPRA Q1.4, Q1.5, Q3.2, Q6.1', 4], ['Card dispute summarizer', 'TPRA Q1.4, Q1.5, Q6.1', 3], ['Branch appointment scheduler', 'TPRA Q1.4, Q1.5, Q2.2, Q6.1', 4], ['Online account opening redesign', 'TPRA Q1.4, Q1.5, Q6.1', 3]];
  const affTable = { columns: ['Project', 'Rows written against the old text', 'Rows'], rows: AFFECTED.map(([p, r, n]) => [titleCell({ title: p }), muted(r), `<span class="tabular-nums">${n}</span>`]), ...tableStd('affected projects', 'gavel', 'No open rows use this clause.', [220, 260, 40]) };
  const policies = k.screen({
    id: 'policies',
    title: 'Policies and rule sets',
    ...shellFor('all', ['Risk', 'Standards', 'Policies and rule sets'], '/risk/policies'),
    states: [['list', 'Policies'], ['change', 'Change to review'], ['exceptions', 'Exceptions'], ['appetite', 'Risk appetite'], ...STD_STATES],
    body: (st) => {
      const tab = { change: 1, exceptions: 2, appetite: 3 }[st] ?? 0;
      const head = region('PageLayout header', pageHeader({ icon: 'gavel', title: 'Policies and rule sets', subtitle: 'Policy owners write the policy. Each clause links to the rules and questions it feeds.', badge: ver(1), actions: button('primary', 'Upload policy', 'upload') }));
      const tabsR = region('ViewTabs: policies, changes waiting for review, exceptions and the bank’s risk appetite', viewTabs({ items: [['Policies', 5], ['Changes to review', 1], ['Exceptions', 6], ['Risk appetite', 7]], active: tab }));
      if (tab === 1) return stack(head, tabsR,
        region('Card: what changed in the clause, old and new text side by side', pcard('Third-party risk policy v7 · §4.3 Reassessment', `<div class="grid gap-4" style="grid-template-columns:1fr 1fr"><div class="rounded-md border p-4"><div class="text-sm text-muted-foreground">v6</div><div class="text-sm">High-tier vendors are reassessed <s>every two years</s>.</div></div><div class="rounded-md border p-4" style="box-shadow:0 0 0 2px var(--primary) inset"><div class="text-sm text-muted-foreground">v7 · approved 25 Nov by the policy owner</div><div class="text-sm">High-tier vendors are reassessed <b>every year</b>, and after any material change.</div></div></div>`)),
        split(
          region('Card holding a DataTable of the open rows written against the old text', pcard('14 open rows in 4 projects use this clause', `${toolbar({ search: 'Search projects…', query: st === 'nomatch' ? 'cookie' : '' })}<div class="pt-3">${tv(affTable, st)}</div>`)),
          region('Card with the decision; owners are asked to review their rows', pcard('Apply the change', `<div class="flex flex-col gap-3">${small('Accepting updates the rule and asks each row owner to review. Deferring keeps the old rule until the date you set.')}${row(button('primary', 'Accept and notify owners', 'check'), button('outline', 'Defer'))}</div>`)),
        ));
      if (tab === 2) return stack(head, tabsR, region('DataTable of exceptions with approver and expiry', tv({ columns: ['Exception', 'Approved by', 'Expires'], rows: [['Helix · Vendor model change notice', 'TPRA Q3.2 · 30 days’ notice accepted instead of 90', 'Head of Third Party Risk', 'In 9 days'], ['AML copilot · Bulk closure', 'CRA C12 · sampled review in pilot', 'CRO delegate', '31 Jan'], ['Branch scheduler · Accessibility', 'Accessibility C3 · fix in v1.3', 'Digital accessibility lead', '15 Jan']].map(([t, s, a, e]) => [titleCell({ title: t, subtitle: s }), muted(a), /days/.test(e) ? warn(e) : muted(e)]), ...tableStd('exceptions', 'shield', 'No exceptions granted.', [260, 160, 90]) }, st)));
      if (tab === 3) return stack(head, tabsR, region('DataTable of appetite limits per L2 category, each tested against every project', tv({ columns: ['Category', 'Appetite', 'Projects above it'], rows: [['Data and privacy', 'No High residual', '2'], ['Third party', 'No High residual on a critical vendor', '1'], ['Model', 'Medium at most for customer-facing AI', '1'], ['Conduct and fair treatment', 'No High residual', '0'], ['Process and execution', 'High needs a dated plan', '1']].map(([c, a, n]) => [titleCell({ title: c }), muted(a), n === '0' ? ok('0') : bad(n)]), ...tableStd('appetite limits', 'gauge', 'Set an appetite per category to test projects against it.', [200, 260, 80]) }, st)));
      return stack(head, tabsR,
        region('Alert: a policy changed and its rows wait for review', alert({ icon: 'circle-alert', title: 'Third-party risk policy changed on 25 Nov', body: 'Reassessment moves from every two years to every year. 14 open rows in 4 projects were written against the old text.', variant: 'warning' })),
        region('DataTable toolbar', toolbar({ search: 'Search policies…', query: st === 'nomatch' ? 'cookie' : '', filters: [facet('Owner')] })),
        region('DataTable (components/shared/data-table); a row opens the policy split into clauses', tv(polTable, st)));
    },
  });

  // =====================================================================================================
  // 14. Standards › Answer library and Assessment types (with its evaluation tab)
  // =====================================================================================================
  const ANS = [['Risk of self-service stopping due to a platform outage', 'Third party · Consumer digital · Sierra', 'Used 6 times'], ['Vendor change notice in contract', 'Control · Third party · Sierra', 'Used 12 times'], ['Risk of transcripts kept too long', 'Data and privacy · any vendor', 'Used 4 times'], ['Regression run on vendor change', 'Control · Technology · Sierra', 'Used 9 times']];
  const ansTable = { columns: ['Approved answer', 'Used'], rows: ANS.map(([t, tags, u]) => [titleCell({ title: t, subtitle: tags }), muted(u)]), wrapCells: true, ...tableStd('answers', 'book-open', 'Approved risks and controls land here after sign-off.', [320, 90]) };
  const answers = k.screen({
    id: 'answers',
    title: 'Answer library',
    ...shellFor('all', ['Risk', 'Standards', 'Answer library'], '/risk/answers'),
    states: [['list', 'List'], ...STD_STATES],
    body: (st) => stack(
      region('PageLayout header', pageHeader({ icon: 'book-open', title: 'Answer library', subtitle: 'Risks and controls approved before, tagged by risk type, business line and vendor.', badge: ver(1) })),
      region('Alert: a new project on the same vendor platform inherits approved controls', alert({ icon: 'sparkles', title: 'Helix starts from 12 of 40 controls already approved for Sierra', body: 'An approved disruption risk becomes Helix’s starting draft. The owner still accepts or rewrites it.' })),
      region('DataTable toolbar', toolbar({ search: 'Search answers…', query: st === 'nomatch' ? 'cookie' : '', filters: [facet('Risk type'), facet('Vendor'), facet('Business line')] })),
      region('DataTable (components/shared/data-table)', tv(ansTable, st)),
    ),
  });
  const TYPES = [['CRA · Control risk assessment', 'Built from 14 past CRAs · 3 held out for testing', 'Approved'], ['TPRA · Third party risk assessment', 'Built from 11 past TPRAs · 3 held out', 'Approved'], ['PIA · Privacy impact assessment', 'Built from 9 past PIAs · 2 held out', 'Draft'], ['MRA · Model risk assessment', 'Waiting for past MRAs', 'Not started']];
  const typesTable = { columns: ['Assessment type', 'Status'], rows: TYPES.map(([t, d, s]) => [titleCell({ title: t, subtitle: d }), s === 'Approved' ? ok(s) : s === 'Draft' ? warn(s) : muted(s)]), ...tableStd('assessment types', 'layers', 'Build a type from past assessments of that kind.', [320, 90]) };
  const types = k.screen({
    id: 'types',
    title: 'Assessment types',
    ...shellFor('all', ['Risk', 'Standards', 'Assessment types'], '/risk/types'),
    states: [['list', 'Types'], ['eval', 'Evaluation'], ...STD_STATES],
    body: (st) => {
      const head = region('PageLayout header', pageHeader({ icon: 'layers', title: 'Assessment types', subtitle: 'Each type is built from our own past assessments and approved by Operational Risk and the second line.', badge: ver(1), actions: button('primary', 'New type from past assessments', 'plus') }));
      const tabsR = region('ViewTabs', viewTabs({ items: [['Types', 4], ['Evaluation', 40]], active: st === 'eval' ? 1 : 0 }));
      if (st === 'eval') return stack(head, tabsR,
        region('StatCard grid: results on the held-out test set', grid(stat('Test set', '40', 'Past assessments, held out'), stat('Material errors', '0.4', 'Per assessment · v12'), stat('Missed risks', '3', 'Across 40 assessments'), stat('Drafts accepted', '71%', 'Reported, no target'))),
        region('DataTable comparing the prompt change with the approved version on the same 40 assessments', tv({ columns: ['Measure', 'Approved v11', 'Change v12'], rows: [['Material errors per assessment', '0.6', '0.4'], ['Missed risks', '5', '3'], ['Wrong residual rating', '4', '4'], ['Uncited claims', '2', '0']].map(([m, a, b2]) => [titleCell({ title: m }), `<span class="tabular-nums">${a}</span>`, `<span class="tabular-nums font-medium">${b2}</span>`]), ...tableStd('results', 'flask-conical', 'Run the test set to see results.', [260, 80, 80]) }, st)),
        region('Small print: ratings agreed by two reviewers', small('Test assessments are kept out of templates and the answer library. Their ratings were agreed by two reviewers. Model Risk Management validates the tool before any output is used in a decision.')));
      return stack(head, tabsR,
        region('DataTable toolbar', toolbar({ search: 'Search types…', query: st === 'nomatch' ? 'cookie' : '' })),
        region('DataTable (components/shared/data-table)', tv(typesTable, st)));
    },
  });

  // The open project switcher. A separate screen because the menu lives in the sidebar, which is drawn once per screen.
  const switcherOpen = k.screen({
    id: 'switcher',
    title: 'Project switcher',
    ...shellFor('helix', ['Risk', 'Helix virtual assistant', 'Overview'], '/risk/helix', true),
    states: [['open', 'Open'], ['loading', 'Loading'], ['empty', 'New project'], ['error', 'Error']],
    body: (st) => overviewBody(st === 'open' ? 'default' : st),
  });

  return {
    title: 'Risk in Ops AI',
    screens: [analytics, projects, register, reviews, inventory, overview, switcherOpen, risks, documents, draft, questions, evidence, releases, pack, ask, hub, answers, policies, types],
  };
};
