# Invite people and run a team

Status: current.

You can add a person to a team, give them the role their job needs, change it later and remove them when they leave.
All of this happens in the console, and each change takes effect straight away. This page follows an operations admin at
a clinic group through each step.

## Keeping track of who has access

A scheduler joins on Monday and needs to read the team's work. By Friday, the same person is covering for a reviewer.
Three months later they have left, and nobody is sure whether their sign-in still works. When access is granted through
messages to whoever has the keys, nobody can say who holds which role today, and a risk review gets an estimate instead
of an answer.

Ops AI keeps that answer in one place. A team admin invites, changes and removes people on the **Access** page, and each
change applies the next time the person loads a page or makes a call.

## The plan

<!-- site: steps -->
1. **Create the team** (a workspace admin does this once) and name its first admin.
2. **Invite people** to the team with a role, and pass each person their link.
3. **The person opens the link** and joins the team with that role.
4. **Change a role** when the person's job changes.
5. **Remove the person** when they leave.

## Try it

You need to be an admin of the team, and a workspace admin for the first step. The people you invite must use an email
domain that **Settings › Govern › Security › Sign-in** allows.

| Step | Where | Expected |
|---|---|---|
| Create the team | **Govern › Access › Teams**, **Create team**. Name it and pick its **First admin**, who must already have an account in the workspace | The team appears in the list, and the first admin sees it in their team list on their next request. A second team with the same name is refused |
| Invite people | **Govern › Access**, **Invite**. Enter one or more email addresses and choose a role, such as Viewer | Ops AI says that no email is sent and shows one link per person, once. Each link works for 7 days |
| Join | Send each person their link. They open it in a private window, or a browser where nobody is signed in | The page names the team and the role, and the person joins the team with that role |
| Change a role | On **Govern › Access**, the person's row, **Change role**, then Reviewer, for example | The members list shows the new role, and it applies from the person's next page or call |
| Remove a person | On **Govern › Access**, the person's row, **Remove** | The person loses access to the team at once, and their API keys in it stop working. A removed person's next call is refused |

From the command line, a team admin can list and invite. `opsai people list` shows the members, and
`opsai people invite sched@clinic.example billing@clinic.example --role viewer --send` creates the invites and prints an invite token
for each person; the console turns the token into a link. `--send` does not send email. It confirms that you want the invites created. Without it, the command
prints what it would do and creates nothing.

Each step is tested end to end in [invite people and change their roles](../../usecases/people-and-access/invite-change-roles-and-remove.md),
[an admin runs only their own team's people](../../usecases/platform-service/role-admin.md) and [workspace admins
create, rename, archive and restore teams](../../usecases/platform-service/workspace-admins-manage-teams.md). The
roles themselves are on [Teams and access](../teams-and-access.md).

## What success looks like

The **Access** page lists each person with their role. A removed person disappears from the list, and anything they try next is refused as unauthorised (401). A team always keeps at least one admin, so Ops AI refuses to demote or remove the last one and tells you why. An admin
of one team who tries to invite someone into another team is refused as forbidden (403).

## What happens when nobody owns access

When nobody owns the **Access** page, invites go out by message and nobody records which role each person was given. A
leaver keeps their access until somebody remembers to remove it.

## Limits

- Inviting someone does not send an email. You pass each link on yourself, and it is shown only once, so a person who loses it
  needs a new invite. Links expire after 7 days, but that expiry has not been tested end to end yet.
- A team admin can't yet add a colleague who is already in the workspace without sending a link, and a workspace admin
  can't remove a person from the whole workspace in one step. Neither has been tested.
- Removing a person ends their access to one team. How long a sign-in lasts and which email domains may be invited are
  set under **Settings › Govern › Security › Sign-in**. The domain rule is tested end to end, and the sign-in length is not.
- This page doesn't cover people seeing where they are signed in, signing one device out or changing their password. It
  also doesn't cover a team admin choosing where team alerts and webhooks go. None of these is tested end to end yet.
- You can change a role, remove a person and accept an invite only in the console. The command line can list members
  and create invites, but neither the SDKs nor the command line can change a role, remove a person or accept an
  invite, so this page shows no code for them.
- A workspace's owner can't be removed until ownership passes to someone else. Until then, the request is refused with
  `owner_must_transfer`.

## Next

<!-- site: cards -->
- **[Teams and access](../teams-and-access.md)**: The roles and what each may do.
- **[Human tasks and approvals](../human-tasks.md)**: Who may decide.
