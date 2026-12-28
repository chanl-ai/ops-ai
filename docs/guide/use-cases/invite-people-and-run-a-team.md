# Invite your team

Status: current.

If you are a team admin who needs to know who holds which role today, this page shows you how to add a person to a team,
give them the role their job needs, change it later and remove them when they leave. This page follows an operations
admin at a clinic group through each step.

A team admin invites, changes and removes people on the **Access** page in the console. Each change takes effect straight
away: it applies the next time the person loads a page or makes a call.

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
| Create the team | **Governance › Access › Teams**, **Create team**. Name it and pick its **First admin**, who must already have an account in the workspace | The team appears in the list, and the first admin sees it in their team list on their next request. A second team with the same name is refused |
| Invite people | **Governance › Access**, **Invite**. Enter one or more email addresses and choose a role, such as Viewer | Ops AI shows one link per person, once. Each link works for 7 days |
| Make a fresh link | **Governance › Access**, **Invite**, with the email address of a person who has not joined yet | A new link with the role you choose now. The link they had stops working |
| Invite from chat | Ask the Ops Assistant to invite someone, and choose **Allow** on the card | The person is on the **Access** page as invited. Chat shows no link; make one there as above, and choose their role again |
| Join | Send each person their link. They open it in a private window, or a browser where nobody is signed in | The page names the team and the role, and the person joins the team with that role |
| Change a role | On **Governance › Access**, the person's row, **Change role**, then Reviewer, for example | The members list shows the new role, and it applies from the person's next page or call |
| Remove a person | On **Governance › Access**, the person's row, **Remove** | The person loses access to the team at once, and their API keys in it stop working. A removed person's next call is refused |

From the command line, a team admin can list and invite. `opsai people list` shows the members, and
`opsai people invite sched@clinic.example billing@clinic.example --role viewer --send` creates the invites and prints an invite token
for each person; the console turns the token into a link. `--send` confirms that you want the invites created. Without it, the command
prints what it would do and creates nothing.

Each step is tested end to end in [invite people and change their roles](../../usecases/people-and-access/invite-change-roles-and-remove.md),
[an admin runs only their own team's people](../../usecases/platform-service/role-admin.md) and [workspace admins
create, rename, archive and restore teams](../../usecases/platform-service/workspace-admins-manage-teams.md). The
roles themselves are on [Teams and access](../teams-and-access.md).

## Expected result

The **Access** page lists each person with their role. A removed person disappears from the list, and anything they try next is refused as unauthorised (401). A team always keeps at least one admin, so Ops AI refuses to demote or remove the last one and tells you why. An admin
of one team who tries to invite someone into another team is refused as forbidden (403).

## Without an access owner

When nobody owns the **Access** page, invites go out by message and nobody records which role each person was given. A
leaver keeps their access until somebody remembers to remove it.

## Limits

- You pass each link on yourself, and it is shown only once. Invite a person who lost it again on the **Access** page. Links expire after 7 days, but that expiry has not been tested end to end yet.
- A team admin can't yet add a colleague who is already in the workspace without sending a link, and a workspace admin
  can't remove a person from the whole workspace in one step. Neither has been tested.
- Removing a person ends their access to one team. How long a sign-in lasts and which email domains may be invited are
  set under **Settings › Govern › Security › Sign-in**. The domain rule is tested end to end, and the sign-in length is not.
- This page doesn't cover people seeing where they are signed in, signing one device out or changing their password. It
  also doesn't cover a team admin choosing where team alerts and webhooks go. None of these is tested end to end
  yet. The pages for them, **Notifications**, **Webhooks** and **My security**, show sample data for now, so they stay
  hidden unless your operator turns on the `sample_settings` feature flag.
- You can change a role, remove a person and accept an invite only in the console. The command line can list members
  and create invites, but neither the SDKs nor the command line can change a role, remove a person or accept an
  invite, so this page shows no code for them.
- A workspace's owner can't be removed until ownership passes to someone else. Until then, the request is refused with
  `owner_must_transfer`.

## Next

<!-- site: cards -->
- **[Teams and access](../teams-and-access.md)**: The roles and what each may do.
- **[Human tasks and approvals](../human-tasks.md)**: Who may decide.
