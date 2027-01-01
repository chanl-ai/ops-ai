# Teams and access

Status: current. Rows marked planned are designed and not built.

When several teams share one workspace, you need to decide who sees which work and who may change it. This page shows
how to draw a data boundary around each team and give each person only the actions their job needs.

## Teams and roles

A card team and a lending team should not read each other's cases. A new joiner should be able to chat with an agent
before they are allowed to change one, and a claims team may want a reviewer to decide a settlement without being able
to edit the agent that proposed it.

Ops AI groups people into teams and gives each person one or more roles in each team they belong to. You use teams to
draw the data boundary, and roles to decide what each person may do inside it.

## Set up teams and roles

<!-- site: steps -->
1. **Make a team for each group that must be kept separate.** The team owns its agents, workflows, knowledge, files and
   cases.
2. **Invite people.** Every invited person starts as a Viewer, who can read the team's work and chat with its agents.
3. **Give each person the role their job needs.** Roles are given per team, and a role can carry an expiry date.
4. **Check the grid.** The **Roles** grid shows which actions each role may take. If a role needs more or less, your
   admin changes the cell.

## Try it from the command line

These commands show who you are, the roles in your team and what one of them may do. The last one invites a new
person as a Viewer.

```bash
opsai people me
opsai people roles
opsai people role builder
opsai people invite a.osei@example.com --role viewer
```

On its own, `invite` prints what it would do and creates nothing, so you can check it first. Add `--send` to create the
invites. Each invite comes back with a token that the console turns into a link, which you pass on yourself. The link is shown
once and is valid for 7 days. If it is lost or has expired, invite the person again on the **Access** page and choose
their role again: you get a fresh link with that role, and the old one stops working. In the console you find the same views under **Governance › Access**, which holds the members, the
teams, the **Roles** grid and **Tool access**.

## Team boundary

A team owns its agents, workflows, knowledge, files and cases, together with the work they produce.

```mermaid caption="The data boundary: your organisation holds teams, each team owns its work, and a person reaches it through a role in that team"
flowchart TD
  O[Your organisation] --> T[A team]
  P[A person] -->|Role in that team| T
  T --> W[Its work and records]
```

When several organisations share the same install, records of another organisation are never found from yours. Inside your organisation, someone outside a team cannot open that team's records, even
with a direct link. The server refuses the request and names the team that owns the record, so the person knows whom
to ask.

- A person holds roles per team and may hold different roles in different teams. Someone given the Admin role in every
  team becomes a workspace admin. A role can be given with an expiry date.
- What you may do in a team is the sum of your roles there. Each permission pairs an area (agents, workflows, cases,
  knowledge, ...) with an action (view, create, edit, publish, delete, run, decide, manage), and covers either every
  record in the team or only your own.
- The server checks access on every request. When an admin changes someone's roles, the change applies on that
  person's next request, so they do not need to sign out.

### Who opens a file

A file has two kinds of access, and a role may hold one without the other. The two cells are **files.view** and
**knowledge.view**, in the roles grid under **Governance › Access › Roles**.

| What a person does | What it needs |
|---|---|
| List, search or pick from the team's files, or see its watched folders | **files.view** in the team |
| Open or download any other file by its link, such as a chat attachment they sent | Being in the file's team. A Chat user opens their own attachment without being able to list files |
| Open, download or attach a file that belongs to a knowledge base, including as a chat attachment, a batch's CSV or a test email's attachment | **knowledge.view**, the same cell a knowledge search needs. Without it the action is refused |

A [Chat user](#default-roles) who is given a knowledge file's link from a citation is refused, as a search of that base
would refuse them. Every built-in role holds both cells or neither. A person sees a knowledge file's name in the file
list, and the file does not open for them, only when an admin changes a role in the roles grid so that it holds
**files.view** without **knowledge.view**.

Any member of the team can open a teammate's chat attachment from its link.

## What each person sees

The sidebar has four sections, **Work**, **Agent Builder**, **Data Gateway** and **Governance**, plus **AI Risk** where
the install turns on `risk_area`. Each person sees only the sections and pages their role allows. If you go to a
section's own address, such as `/work`, you land on the first page in that section your role lets you open. If your role
allows no page in a section, you see the not-found page there. Someone with the Chat user role, who may only chat,
lands on the chat home when they open **Work**.

## Default roles

| Role | What it may do |
|---|---|
| Admin | Everything in the team |
| Builder | Build and run agents, workflows, tools and knowledge, read connections, and add, change and remove their own team's secrets; not manage people or roles |
| Reviewer | Everything a Viewer may do, plus decide the team's reviews and Human Tasks |
| Viewer | Read the team's work, chat with its agents, upload files, read files into fields, and open and work cases. Every invite starts here |
| Chat user | Chat with the team's published agents and read only their own chats. Given on a first single sign-on |
| Security admin | Egress, any team's secrets, storage settings and security reviews of tool modules. Held by admins of the Security team |
| Owner | Transfers, closes and restores the workspace. One person holds it, and only a transfer moves it |

An admin can change the cells of the Builder, Reviewer, Viewer and Chat user roles in the grid. The Admin, Security
admin and Owner roles are fixed.

### Your own roles

When no default role fits a job, an admin makes one in **Governance › Access › Roles**, from scratch or as a copy of
another role, and gives it to people or groups in a team. A custom role cannot hold the permissions for secrets and
egress, or those of the Security team and the Owner, and a copy leaves them out. Some permissions can be given only
to a person, not to a group; the page names them when you try.

### Approving your own requests

From 1.2.0 only an Admin may approve their own request. To let another role's holders approve their own, tick
**Approve own requests** on that role in Govern › Access › Roles. Each tick and untick is in the audit log.

## Options

| Setting | Where | What it does | Default |
|---|---|---|---|
| A cell in the roles grid | Governance › Access › Roles | Allows or refuses one action of one role, for all records or your own | As in the table above |
| Team policies | Governance › Policies | Stricter rules a team switches on, such as step-up before decisions | Off |
| Approvals | Settings › Govern › Policies › Approvals | Which writes wait for a person ([Human tasks and approvals](human-tasks.md)) | Off |
| Sign-in | Settings | Single sign-on over OIDC or SAML, chosen by verified email domain, or password | Password |
| Pages that show sample data | The install's feature flags (`OPS_FLAGS`) | Usage and cost, Notifications, Webhooks, Gate policies, My security and the Wiki show sample data. While `sample_settings` is off, the sidebar, Find and the user menu leave these pages out, and their addresses return the not-found page | Off |

## Not built yet

- Every service keeps teams and organisations apart. The database itself enforces that separation only in part: it
  covers files, documents, agents and platform data today, and the rest is planned.
- Admins can do everything in their own team, but a few security actions still need someone from the Security team.

## Expected result

A newly invited person starts as a Viewer and can read the team's work and chat with its agents. Records of another
organisation on the same install are never found. When someone outside a team opens one of its records by direct link,
the server refuses and names the team that owns it. A change to a person's roles applies on their next request,
without signing out. When your risk review asks who may do what, the roles grid answers it on one page.

## Without teams and roles

Without teams, every person sees every team's work, and the rollout waits on a risk review that has no grounds to sign
off. Without roles, access is arranged person by person, so when someone leaves they keep whatever the last admin
forgot to remove.

## Next

<!-- site: cards -->
- **[Human tasks and approvals](human-tasks.md)**: Who decides, and when a person must.
- **[Security](../security/README.md)**: Sign-in, isolation and audit for a security review.
- **[Tools and apps](apps.md)**: Whose account a tool uses when it runs.
