# Invite people and run a team

Status: current.

You can bring a person into a team, give them the role their job needs, change it later and remove them, all from the
console, with each change taking effect at once. This page follows one clinic group's operations admin through all five.

## Access that nobody owns drifts

A scheduler joins on Monday and needs to read the team's work. By Friday the same person is covering for a reviewer.
Three months later they have left, and nobody is sure whether their sign-in still works. When access is handled by
messages to whoever has the keys, nobody can say who holds which role today, and the answer to a risk review is a guess.

Ops AI keeps the answer in one place. A team admin invites, changes and removes people on the **Access** page, and the
server applies each change on the person's next request.

## The plan

<!-- site: steps -->
1. **Create the team** (a workspace admin does this once) and name its first admin.
2. **Invite people** to the team with a role, and pass each person their link.
3. **The person opens the link** and joins the team with that role.
4. **Change a role** when the person's job changes.
5. **Remove the person** when they leave.

## Try it

You need to be an admin of the team, and a workspace admin for the first step. The people you invite must use an email
domain that **Settings › Sign-in** allows.

| Step | Where | Expected |
|---|---|---|
| Create the team | **Govern › Access › Teams**, **Create team**. Name it and pick its **First admin**, who must already have an account in the workspace | The team appears in the list, and the first admin sees it in their team list on their next request. A second team with the same name is refused |
| Invite people | **Govern › Access**, **Invite**. Enter one or more email addresses and choose a role, such as Viewer | Ops AI says that no email is sent and shows one link per person, once. Each link works for 7 days |
| Join | Send each person their link. They open it in a fresh browser | The page names the team and the role, and the person joins the team with that role |
| Change a role | The person's row, **Change role**, then Reviewer, for example | The members list shows the new role, and the person's next request carries it |
| Remove a person | The person's row, **Remove** | The person loses access to the team at once, and their API keys in it stop working. A removed person's next call is refused |

From the command line, a team admin can list and invite. `opsai people list` shows the members, and
`opsai people invite sched@clinic.example billing@clinic.example --role viewer --send` creates the invites and prints a link
for each. Without `--send` the command prints what it would do and creates nothing.

The steps follow [invite people and change their roles](../../usecases/people-and-access/invite-change-roles-and-remove.md),
[an admin runs only their own team's people](../../usecases/platform-service/role-admin.md) and [workspace admins
create, rename, archive and restore teams](../../usecases/platform-service/workspace-admins-manage-teams.md). The
roles themselves are on [Teams and access](../teams-and-access.md).

## What success looks like

The **Access** page lists each person with their role. A removed person is gone from the list, and their next call is
refused with a 401. A team always has an admin: demoting or removing the last admin is refused and the page tells you
why. An admin of one team who tries to invite someone into another team gets a 403.

## What skipping it costs

Without a person who owns the **Access** page, invites go out by message and nobody records which role was given. A
leaver's access stays open until somebody remembers to close it.

## Limits

- Ops AI sends no email when you invite someone. You pass the link on yourself, and it is shown once. A person who
  loses it needs a new invite. No use case covers an invite that goes out by email with a link that expires after
  7 days and is refused after that.
- No use case covers a team admin adding a colleague who already belongs to the workspace without a link, or a
  workspace admin taking a person out of the whole workspace in one step.
- Removing a person ends their access to one team. The sign-in length and the email domains that may be invited are set
  under **Settings › Sign-in**, and only the domain rule has a use case. The length has none.
- No use case covers a person listing where they are signed in, signing one device out or changing their password, or a
  team admin choosing where team alerts and webhooks go.
- Changing a role, removing a person and accepting an invite work in the console. The command line lists members and
  creates invites, but neither the SDKs nor the command line have a verb to change a role, remove a person or accept an
  invite from code. The use case marks those as open gaps, so this page shows no code for them.
- A workspace's owner cannot be removed until ownership moves to someone else. The request is refused with
  `owner_must_transfer`.
